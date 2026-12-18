#!/usr/bin/env python3
"""Forced command for the status push key (installed as /usr/local/bin/home-status-write).

The health checker pipes public.json into this program over SSH. It checks the file against a strict allowlist,
rewrites it from the checked values (so nothing else can ride along), and replaces public.json atomically.
It can write one file and nothing else. A rejected push leaves the previous file in place.

    Exit 0  written          Exit 2  rejected (the reason goes to stderr)

Only cards that status-map.json (written by the site build) marks published are kept; any other id is dropped, so a
service that is not on the family page never appears in the public file. If the map cannot be read the push is
rejected and the old file stays.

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

VERSION = "2026-12-18_1445"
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


def published_ids(map_file):
    """The card ids the site build marked published. Fails closed: no readable map means nothing is written."""
    try:
        cards = json.loads(Path(map_file).read_text(encoding="utf-8"))["services"]
        return {sid for sid, card in cards.items() if card.get("published") is True}
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        raise Rejected("status map is unreadable")


def write_atomic(doc, out_dir):
    out_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".public.", suffix=".tmp", dir=out_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(doc, handle, ensure_ascii=True, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, out_dir / "public.json")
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
    raw = (stdin or sys.stdin.buffer).read(MAX_BYTES + 1)
    try:
        run(raw)
    except Rejected as error:
        print(f"rejected: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
