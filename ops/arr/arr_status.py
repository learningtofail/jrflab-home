#!/usr/bin/env python3
"""Summarise Sonarr, Radarr and Lidarr for the family home page. Runs on a host that can reach them (not the droplet).

Reads its settings from environment variables, normally loaded from a root-only file by the systemd unit:

    ARR_SONARR_URL / ARR_SONARR_KEY      e.g. the app's base address and its API key
    ARR_RADARR_URL / ARR_RADARR_KEY
    ARR_LIDARR_URL / ARR_LIDARR_KEY
    ARR_PUSH_CMD                         the ssh command that delivers the summary, ending in "arr"

An app with no URL or key is skipped. Keys and addresses never go in the repo, in chat or in the output. The output holds
counts and queue titles only, in the exact shape ops/droplet/home_status_write.py accepts. With no ARR_PUSH_CMD (or with
--print) the JSON goes to standard output instead, which is how to test it.

    python3 arr_status.py --print
"""
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

APPS = {
    # id: (API prefix, queue query, how to name a queue row)
    "sonarr": ("/api/v3", "includeSeries=true&includeEpisode=true"),
    "radarr": ("/api/v3", "includeMovie=true"),
    "lidarr": ("/api/v1", "includeArtist=true&includeAlbum=true"),
}
QUEUE_SHOWN = 25
TIMEOUT = 10


def get(base, key, path, query=""):
    url = base.rstrip("/") + path + ("?" + query if query else "")
    request = urllib.request.Request(url, headers={"X-Api-Key": key, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return json.loads(response.read(8 * 1024 * 1024))


def row_title(app, record):
    if app == "sonarr":
        series = (record.get("series") or {}).get("title") or record.get("title") or "Unknown"
        episode = record.get("episode") or {}
        if "seasonNumber" in episode and "episodeNumber" in episode:
            return f"{series} S{episode['seasonNumber']:02d}E{episode['episodeNumber']:02d}"
        return series
    if app == "radarr":
        return (record.get("movie") or {}).get("title") or record.get("title") or "Unknown"
    artist = (record.get("artist") or {}).get("artistName") or ""
    album = (record.get("album") or {}).get("title") or record.get("title") or ""
    return f"{artist} - {album}".strip(" -") or "Unknown"


def row_state(record):
    status = str(record.get("status", "")).lower()
    tracked = str(record.get("trackedDownloadState", "")).lower()
    if str(record.get("trackedDownloadStatus", "")).lower() == "error" or tracked in ("downloadfailed", "failedpending") or status == "failed":
        return "failed"
    if tracked in ("importpending", "importing", "imported"):
        return "importing"
    if status == "paused":
        return "paused"
    if status in ("warning", "stalled"):
        return "stalled"
    if status == "downloading":
        return "downloading"
    if status in ("queued", "delay"):
        return "queued"
    return "other"


def row_progress(record):
    size, left = record.get("size") or 0, record.get("sizeleft") or 0
    if size <= 0:
        return 0
    return max(0, min(100, int(round(100 * (size - left) / size))))


def row_eta(record):
    """The app gives hh:mm:ss or d.hh:mm:ss; show it as a short phrase. Empty when unknown."""
    text = str(record.get("timeleft") or "")
    match = re.fullmatch(r"(?:(\d+)\.)?(\d{1,2}):(\d{2}):(\d{2})", text)
    if not match:
        return ""
    days, hours, minutes = int(match.group(1) or 0), int(match.group(2)), int(match.group(3))
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{max(minutes, 1)}m"


def summarise(app, base, key):
    prefix, include = APPS[app]
    empty = {"queued": 0, "downloading": 0, "monitored": 0, "total": 0, "missing": 0, "warnings": 0}
    try:
        queue = get(base, key, prefix + "/queue", f"page=1&pageSize=100&{include}")
        records = queue.get("records") or []
        counts = dict(empty, queued=int(queue.get("totalRecords", len(records))),
                      downloading=sum(1 for r in records if row_state(r) == "downloading"))
        library = get(base, key, prefix + {"sonarr": "/series", "radarr": "/movie", "lidarr": "/artist"}[app])
        counts["total"] = len(library)
        counts["monitored"] = sum(1 for item in library if item.get("monitored"))
        missing = get(base, key, prefix + "/wanted/missing", "page=1&pageSize=1&monitored=true")
        counts["missing"] = int(missing.get("totalRecords", 0))
        counts["warnings"] = len([h for h in get(base, key, prefix + "/health") if h.get("type") in ("warning", "error")])
        rows = [{"title": row_title(app, r), "state": row_state(r), "progress": row_progress(r), "eta": row_eta(r)}
                for r in records[:QUEUE_SHOWN]]
        return {"id": app, "ok": True, "counts": counts, "queue": rows}
    except (OSError, ValueError, AttributeError, TypeError, KeyError, urllib.error.URLError):
        return {"id": app, "ok": False, "counts": empty, "queue": []}


def build(env=None, now=None):
    env = os.environ if env is None else env
    apps = []
    for app in APPS:
        base, key = env.get(f"ARR_{app.upper()}_URL", ""), env.get(f"ARR_{app.upper()}_KEY", "")
        if base and key:
            apps.append(summarise(app, base, key))
    stamp = (now or dt.datetime.now(dt.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"version": 1, "generated": stamp, "apps": apps}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    doc = json.dumps(build(), separators=(",", ":"))
    command = os.environ.get("ARR_PUSH_CMD", "")
    if "--print" in argv or not command:
        print(doc)
        return 0
    result = subprocess.run(shlex.split(command), input=doc.encode(), capture_output=True, timeout=60)
    if result.returncode:
        print("push failed: " + result.stderr.decode(errors="replace")[:300], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
