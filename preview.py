"""Preview the home page locally with sample status and feed data.

Builds every service (published or not) into dist-preview/, never dist/, writes
sample /status/public.json and /status/feed.json dated now, and serves the page
at http://127.0.0.1:8780/ with the same Content-Security-Policy as the live site.
The sample data is made up: no network calls, nothing from the home server.

    python preview.py              build, write samples, serve (Ctrl+C stops)
    python preview.py --no-serve   build and write samples only
    python preview.py --port 8781  use another port
"""
import argparse
import datetime as dt
import functools
import http.server
import json
import shutil
import sys
from pathlib import Path

import build

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "dist-preview"
PORT = 8780
CSP = "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"

STATES = {"kavita": "problems", "immich": "unknown", "karakeep": "down"}  # the rest are "working"


def iso(moment):
    return moment.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def next_date(today, month, day):
    date = dt.date(today.year, month, day)
    return date if date >= today else dt.date(today.year + 1, month, day)


def sample_status(catalogue, now):
    ids = [s["id"] for s in catalogue["services"]]
    return {"version": 1, "generated": iso(now - dt.timedelta(minutes=1)),
            "services": [{"id": i, "state": STATES.get(i, "working")} for i in ids]}


def sample_feed(now):
    today = now.date()
    day = lambda n: (today + dt.timedelta(days=n)).isoformat()
    ago = lambda minutes: iso(now - dt.timedelta(minutes=minutes))
    soon = lambda hours: iso(now + dt.timedelta(hours=hours))

    def weather(place, temp, condition, feels, wind, days):
        return {"place": place, "current": {"temp": temp, "condition": condition, "feels": feels, "wind_kmh": wind},
                "sunrise": "07:46", "sunset": "16:43", "air": {"aqi": 32, "label": "Good"},
                "days": [{"date": day(i), "condition": c, "high": hi, "low": lo, "rain_chance": r}
                         for i, (c, hi, lo, r) in enumerate(days)]}

    holidays = sorted([(next_date(today, 12, 25), "Christmas Day", []), (next_date(today, 12, 26), "Boxing Day", ["Mississauga"]),
                       (next_date(today, 1, 1), "New Year's Day", []), (next_date(today, 7, 1), "Canada Day", [])])
    sections = {
        "weather.mississauga": weather("Mississauga", 1, "Partly cloudy", -3, 9, [
            ("Partly cloudy", 3, -2, 10), ("Snow", 0, -3, 61), ("Mostly clear", 4, 0, 3), ("Rain", 4, 1, 70), ("Thunderstorm", 6, 1, 40)]),
        "weather.montreal": weather("Montréal", -4, "Light snow", -9, 14, [
            ("Light snow", -1, -6, 80), ("Clear", -3, -9, 0), ("Overcast", -2, -8, 10), ("Fog", 0, -4, 5), ("Freezing rain", 1, -3, 45)]),
        "news": {"sections": [
            {"title": "Local", "items": [
                {"title": "Snow-clearing crews out overnight across the city", "link": "https://example.com/1", "source": "City desk", "published": ago(25), "lang": "en"},
                {"title": "Library extends weekend hours for the holidays", "link": "https://example.com/2", "source": "City desk", "published": ago(130), "lang": "en"},
                {"title": "Transit adds late buses on New Year's Eve", "link": "https://example.com/3", "source": "City desk", "published": ago(300), "lang": "en"}]},
            {"title": "Montréal", "items": [
                {"title": "Les patinoires extérieures ouvrent ce week-end", "link": "https://example.com/4", "source": "Bureau local", "published": ago(60), "lang": "fr"},
                {"title": "Le métro prolonge ses heures pendant les Fêtes", "link": "https://example.com/5", "source": "Bureau local", "published": ago(240), "lang": "fr"}]},
            {"title": "Science and space", "items": [
                {"title": "A new map of the Moon's south pole", "link": "https://example.com/6", "source": "Science desk", "published": ago(180), "lang": "en"}]}]},
        "holidays": {"items": [{"date": d.isoformat(), "name": n, "where": w} for d, n, w in holidays]},
        "moon": {"phase": "Waxing gibbous", "illumination": 65, "next_full": day(6), "next_new": day(21)},
        "launches": {"items": [{"name": "Crew resupply mission", "net": soon(20), "status": "Go for Launch"},
                               {"name": "Weather satellite launch", "net": soon(70), "status": "To Be Confirmed"}]},
        "events.mississauga": {"place": "Mississauga", "items": [
            {"name": "Holiday skate in Celebration Square", "date": day(2), "venue": "Celebration Square", "link": "https://example.com/7"},
            {"name": "Family concert: winter songs", "date": day(5), "venue": "Living Arts Centre", "link": "https://example.com/8"},
            {"name": "Science centre late night", "date": day(9), "venue": "", "link": "https://example.com/9"}]},
        "apod": {"title": "A winter sky over the lake", "link": "https://example.com/10", "text": "Sample text: the Milky Way rises over a frozen shoreline.", "credit": "Sample"},
        "meal": {"name": "Shepherd's pie", "link": "https://example.com/11", "category": "Beef", "area": "British"},
        "pets": {"fact": "Sample fact: a fox can hear a watch ticking 40 metres away."},
        "iss": {"latitude": 43.6, "longitude": -79.6},
    }
    return {"version": 1, "sections": {name: {"fetched": ago(2), "max_age_minutes": 120, "data": data} for name, data in sections.items()}}


def make(out=OUT, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    if out.exists():
        shutil.rmtree(out)
    errors = build.build(ROOT / "content", out, show_all=True)
    if errors:
        return errors
    status = out / "home" / "status"
    status.mkdir(parents=True)
    catalogue = build.load(ROOT / "content" / "catalogue.yaml")
    (status / "public.json").write_text(json.dumps(sample_status(catalogue, now), ensure_ascii=False, indent=1), encoding="utf-8")
    (status / "feed.json").write_text(json.dumps(sample_feed(now), ensure_ascii=False, indent=1), encoding="utf-8")
    return []


class ThreadingServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = False  # fail loudly if the port is taken instead of sharing it
    if hasattr(__import__("socket"), "SO_EXCLUSIVEADDRUSE"):
        def server_bind(self):
            import socket
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                      ".js": "text/javascript", ".json": "application/json; charset=utf-8", ".svg": "image/svg+xml"}

    def end_headers(self):
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=PORT, help=f"port to serve on (default {PORT})")
    parser.add_argument("--no-serve", action="store_true", help="build and write the sample data, then stop")
    args = parser.parse_args()
    errors = make()
    for error in errors:
        print(f"ERROR {error}", file=sys.stderr)
    if errors:
        return 1
    print(f"built {OUT} with sample status and feed data")
    if args.no_serve:
        return 0
    server = ThreadingServer(("127.0.0.1", args.port), functools.partial(Handler, directory=str(OUT / "home")))
    print(f"preview at http://127.0.0.1:{args.port}/  (Ctrl+C stops)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
