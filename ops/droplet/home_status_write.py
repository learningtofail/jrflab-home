#!/usr/bin/env python3
"""Forced command for the status push key (installed as /usr/local/bin/home-status-write).

The health checker pipes public.json into this program over SSH. It checks the file against a strict allowlist,
rewrites it from the checked values (so nothing else can ride along), and replaces public.json atomically.
It can write one file and nothing else. A rejected push leaves the previous file in place.

    Exit 0  written          Exit 2  rejected (the reason goes to stderr)

Only cards that status-map.json (written by the site build) marks published are kept; any other id is dropped, so a
service that is not on the family page never appears in the public file. If the map cannot be read the push is
rejected and the old file stays.

The same key can also push the media download summary: `ssh host arr` (the original command, read from
SSH_ORIGINAL_COMMAND) makes this program check and write arr.json instead. Any other original command is
treated as the normal status push, so the existing checker keeps working unchanged.

Optional: if the file named by HOME_STATUS_PING holds a URL, it is fetched once after a good write (a Kuma push
monitor for freshness). The URL is a secret and is never printed. A failed ping never fails the write.
"""
import datetime as dt
import json
import os
import re
import sys
import tempfile
import urllib.request
from pathlib import Path

VERSION = "2026-12-19_1100"
MAX_BYTES = 64 * 1024
MAX_SERVICES = 60
STATES = ("working", "problems", "down", "unknown")
CAUSES = ("", "Restarting", "Maintenance")
ID = re.compile(r"[a-z0-9-]{1,40}")
FUTURE_SLACK = dt.timedelta(minutes=5)
OUT_DIR = Path(os.environ.get("HOME_STATUS_DIR", "/srv/home/status"))
PING_FILE = Path(os.environ.get("HOME_STATUS_PING", "/etc/home-status/ping-url"))
MAP_FILE = Path(os.environ.get("HOME_STATUS_MAP", "/srv/home/site/status-map.json"))


class Rejected(ValueError):
    pass


def check(raw, now):
    """Return the cleaned document for a pushed file, or raise Rejected."""
    if len(raw) > MAX_BYTES:
        raise Rejected("file is too large")
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise Rejected("not JSON")
    if not isinstance(data, dict) or set(data) != {"version", "generated", "maintenance", "services"}:
        raise Rejected("top-level keys must be exactly version, generated, maintenance, services")
    if data["version"] != 1 or isinstance(data["version"], bool):
        raise Rejected("version must be 1")
    if not isinstance(data["maintenance"], bool):
        raise Rejected("maintenance must be true or false")
    if not isinstance(data["generated"], str):
        raise Rejected("generated must be a string")
    try:
        when = dt.datetime.fromisoformat(data["generated"].replace("Z", "+00:00"))
    except ValueError:
        raise Rejected("generated is not an ISO time")
    if when.tzinfo is None:
        raise Rejected("generated needs a time zone")
    when = when.astimezone(dt.timezone.utc)
    if when - now > FUTURE_SLACK:
        raise Rejected("generated is in the future")
    services = data["services"]
    if not isinstance(services, list) or len(services) > MAX_SERVICES:
        raise Rejected("services must be a list of at most %d" % MAX_SERVICES)
    seen, clean = set(), []
    for entry in services:
        if not isinstance(entry, dict) or not {"id", "state"} <= set(entry) or not set(entry) <= {"id", "state", "cause"}:
            raise Rejected("each service needs id and state, and may add cause")
        sid, state, cause = entry["id"], entry["state"], entry.get("cause", "")
        if not isinstance(sid, str) or not ID.fullmatch(sid) or sid in seen:
            raise Rejected("service id is invalid or repeated")
        if state not in STATES:
            raise Rejected("unknown state")
        if cause not in CAUSES:
            raise Rejected("cause is not on the fixed list")
        seen.add(sid)
        clean.append({"id": sid, "state": state, "cause": cause})
    return {"version": 1, "generated": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "maintenance": data["maintenance"], "services": clean}


ARR_IDS = ("sonarr", "radarr", "lidarr")
ARR_COUNTS = ("queued", "downloading", "monitored", "total", "missing", "warnings")
ARR_STATES = ("downloading", "queued", "paused", "stalled", "importing", "failed", "other")
ARR_MAX_QUEUE = 25
ARR_MAX_BYTES = 128 * 1024
CONTROL = re.compile(r"[\x00-\x1f\x7f<>]")
ETA = re.compile(r"[0-9a-z :+.-]{0,24}")


def clean_text(value, limit):
    if not isinstance(value, str):
        raise Rejected("text field must be a string")
    return CONTROL.sub("", value).strip()[:limit]


def check_arr(raw, now):
    """Return the cleaned media summary, or raise Rejected. Rebuilt from checked values only."""
    if len(raw) > ARR_MAX_BYTES:
        raise Rejected("file is too large")
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise Rejected("not JSON")
    if not isinstance(data, dict) or set(data) != {"version", "generated", "apps"}:
        raise Rejected("top-level keys must be exactly version, generated, apps")
    if data["version"] != 1 or isinstance(data["version"], bool):
        raise Rejected("version must be 1")
    try:
        when = dt.datetime.fromisoformat(str(data["generated"]).replace("Z", "+00:00"))
    except ValueError:
        raise Rejected("generated is not an ISO time")
    if when.tzinfo is None:
        raise Rejected("generated needs a time zone")
    when = when.astimezone(dt.timezone.utc)
    if when - now > FUTURE_SLACK:
        raise Rejected("generated is in the future")
    apps = data["apps"]
    if not isinstance(apps, list) or len(apps) > len(ARR_IDS):
        raise Rejected("apps must be a short list")
    seen, clean = set(), []
    for app in apps:
        if not isinstance(app, dict) or set(app) != {"id", "ok", "counts", "queue"}:
            raise Rejected("each app needs id, ok, counts and queue")
        if app["id"] not in ARR_IDS or app["id"] in seen:
            raise Rejected("app id is unknown or repeated")
        if not isinstance(app["ok"], bool):
            raise Rejected("ok must be true or false")
        counts = app["counts"]
        if not isinstance(counts, dict) or set(counts) != set(ARR_COUNTS):
            raise Rejected("counts must be exactly the fixed list")
        for value in counts.values():
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10_000_000:
                raise Rejected("a count is out of range")
        queue = app["queue"]
        if not isinstance(queue, list) or len(queue) > ARR_MAX_QUEUE:
            raise Rejected("queue is too long")
        rows = []
        for row in queue:
            if not isinstance(row, dict) or set(row) != {"title", "state", "progress", "eta"}:
                raise Rejected("each queue row needs title, state, progress and eta")
            progress = row["progress"]
            if isinstance(progress, bool) or not isinstance(progress, int) or not 0 <= progress <= 100:
                raise Rejected("progress must be 0 to 100")
            if row["state"] not in ARR_STATES:
                raise Rejected("queue state is not on the fixed list")
            eta = clean_text(row["eta"], 24)
            if not ETA.fullmatch(eta.lower()):
                raise Rejected("eta has odd characters")
            rows.append({"title": clean_text(row["title"], 120), "state": row["state"], "progress": progress, "eta": eta})
        seen.add(app["id"])
        clean.append({"id": app["id"], "ok": app["ok"], "counts": {k: counts[k] for k in ARR_COUNTS}, "queue": rows})
    return {"version": 1, "generated": when.strftime("%Y-%m-%dT%H:%M:%SZ"), "apps": clean}


def run_arr(raw, out_dir=OUT_DIR, now=None):
    doc = check_arr(raw, now or dt.datetime.now(dt.timezone.utc))
    write_atomic(doc, out_dir, "arr.json")
    return doc


def published_ids(map_file):
    """The card ids the site build marked published. Fails closed: no readable map means nothing is written."""
    try:
        cards = json.loads(Path(map_file).read_text(encoding="utf-8"))["services"]
        return {sid for sid, card in cards.items() if card.get("published") is True}
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        raise Rejected("status map is unreadable")


def write_atomic(doc, out_dir, name="public.json"):
    out_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{name.split('.')[0]}.", suffix=".tmp", dir=out_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, ensure_ascii=True, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, out_dir / name)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def ping(path):
    try:
        url = path.read_text(encoding="utf-8").strip()
        if url.startswith("https://"):
            urllib.request.urlopen(url, timeout=5).close()
    except Exception:
        pass  # a missing or failing monitor must not block status


def run(raw, out_dir=OUT_DIR, now=None, ping_file=PING_FILE, pinger=ping, map_file=MAP_FILE):
    doc = check(raw, now or dt.datetime.now(dt.timezone.utc))
    allowed = published_ids(map_file)
    doc["services"] = [entry for entry in doc["services"] if entry["id"] in allowed]
    write_atomic(doc, out_dir)
    pinger(ping_file)
    return doc


def main(argv=None, stdin=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--version"]:
        print(f"home-status-write {VERSION}")
        return 0
    arr = os.environ.get("SSH_ORIGINAL_COMMAND", "").strip() == "arr"
    raw = (stdin or sys.stdin.buffer).read((ARR_MAX_BYTES if arr else MAX_BYTES) + 1)
    try:
        run_arr(raw) if arr else run(raw)
    except Rejected as error:
        print(f"rejected: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
