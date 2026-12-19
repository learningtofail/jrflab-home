#!/usr/bin/env python3
"""Fetch public data for the family page and write feed.json plus media/ atomically.

Runs on a timer (GitHub Actions for the Pages site). Standard library plus PyYAML. One failing source never
breaks the others: the last good data stays in feed.json and the page hides it once it
is older than its max_age_minutes. Only headlines and links are kept from news feeds.

    python3 feeds/fetch_feeds.py --out /srv/jrf/status     # normal run (timer)
    python3 feeds/fetch_feeds.py --check                   # fetch everything, write nothing durable
"""
import argparse
import datetime as dt
import email.utils
import html
import ipaddress
import json
import math
import os
import re
import socket
import sys
import tempfile
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
UTC = dt.timezone.utc
UA = "dvara-home-feed/1 (private family page)"
MAX_TEXT = 2_000_000
MAX_IMAGE = 4_000_000
VERSION = 1
SYNODIC = 29.530588853
NEW_MOON = dt.datetime(2000, 1, 6, 18, 14, tzinfo=UTC)

WMO = {0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog", 48: "Freezing fog",
       51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle", 56: "Freezing drizzle", 57: "Freezing drizzle",
       61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain",
       71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains", 80: "Light showers",
       81: "Showers", 82: "Heavy showers", 85: "Snow showers", 86: "Heavy snow showers",
       95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Thunderstorm with hail"}


class Skip(Exception):
    """A source that is not configured; its tile is simply left out."""


# ---------- network ----------

def _check_url(url, allow_http):
    parts = urllib.parse.urlparse(url)
    if parts.scheme != "https" and not (allow_http and parts.scheme == "http"):
        raise ValueError("refused: not an https address")
    if not parts.hostname:
        raise ValueError("refused: no host")
    for info in socket.getaddrinfo(parts.hostname, None):
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise ValueError("refused: address is not public")


class _Guard(urllib.request.HTTPRedirectHandler):
    def __init__(self, allow_http):
        self.allow_http = allow_http

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl, self.allow_http)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def http_get(url, limit=MAX_TEXT, allow_http=False):
    """GET with a size cap, public-address check and redirect check."""
    _check_url(url, allow_http)
    opener = urllib.request.build_opener(_Guard(allow_http))
    request = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with opener.open(request, timeout=20) as reply:
        data = reply.read(limit + 1)
    if len(data) > limit:
        raise ValueError("response too large")
    return data


def redact(text):
    return re.sub(r"(?i)(api_?key|key|token)=[^&\s'\"]+", r"\1=***", str(text))


class Context:
    def __init__(self, cfg, get, media, now):
        self.cfg, self._get, self.media, self.now = cfg, get, media, now

    def get(self, url, limit=MAX_TEXT, allow_http=False):
        return self._get(url, limit=limit, allow_http=allow_http)

    def json(self, url, **kw):
        return json.loads(self.get(url, **kw).decode("utf-8"))

    def save_image(self, stem, url):
        """Download an image to media/<stem>.<ext> and return its page path."""
        data = self.get(url, limit=MAX_IMAGE)
        ext = sniff_image(data)
        self.media.mkdir(parents=True, exist_ok=True)
        for old in self.media.glob(stem + ".*"):
            old.unlink()
        path = self.media / f"{stem}.{ext}"
        tmp = self.media / f".{stem}.tmp"
        tmp.write_bytes(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
        return f"/status/media/{path.name}"


def sniff_image(data):
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"GIF8":
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    raise ValueError("download is not an image")


# ---------- modules ----------

def q(**params):
    return urllib.parse.urlencode(params)


def weather(ctx, cfg, loc):
    base = dict(latitude=loc["latitude"], longitude=loc["longitude"], timezone=loc["timezone"])
    fc = ctx.json("https://api.open-meteo.com/v1/forecast?" + q(
        current="temperature_2m,apparent_temperature,weather_code,wind_speed_10m,relative_humidity_2m",
        daily="weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset",
        forecast_days=5, **base))
    cur, daily = fc["current"], fc["daily"]
    data = {
        "place": loc["name"], "place_id": loc["id"],
        "current": {"temp": round(cur["temperature_2m"]), "feels": round(cur["apparent_temperature"]),
                    "condition": WMO.get(cur["weather_code"], "Unknown"),
                    "wind_kmh": round(cur["wind_speed_10m"]), "humidity": round(cur["relative_humidity_2m"])},
        "sunrise": daily["sunrise"][0][-5:], "sunset": daily["sunset"][0][-5:],
        "days": [{"date": d, "condition": WMO.get(c, "Unknown"), "high": round(hi), "low": round(lo),
                  "rain_chance": p}
                 for d, c, hi, lo, p in zip(daily["time"], daily["weather_code"], daily["temperature_2m_max"],
                                            daily["temperature_2m_min"], daily["precipitation_probability_max"])],
    }
    try:  # air quality is a bonus; never fail the tile for it
        air = ctx.json("https://air-quality-api.open-meteo.com/v1/air-quality?" + q(current="us_aqi", **base))
        aqi = round(air["current"]["us_aqi"])
        label = next(name for limit, name in ((50, "Good"), (100, "Moderate"), (150, "Unhealthy for sensitive groups"),
                                              (200, "Unhealthy"), (300, "Very unhealthy"), (10**6, "Hazardous"))
                     if aqi <= limit)
        data["air"] = {"aqi": aqi, "label": label}
    except Exception as error:
        print(f"  weather: air quality skipped: {redact(error)}", file=sys.stderr)
    return data


def moon(ctx, cfg, loc=None):
    """Approximate phase from the mean lunation; good to about a day."""
    days = (ctx.now - NEW_MOON).total_seconds() / 86400
    frac = (days % SYNODIC) / SYNODIC
    names = ((0.0338, "New Moon"), (0.2162, "Waxing crescent"), (0.2838, "First quarter"),
             (0.4662, "Waxing gibbous"), (0.5338, "Full Moon"), (0.7162, "Waning gibbous"),
             (0.7838, "Last quarter"), (0.9662, "Waning crescent"), (1.01, "New Moon"))
    name = next(n for limit, n in names if frac < limit)
    today = ctx.now.date()

    def when(target):
        return (today + dt.timedelta(days=round(((target - frac) % 1) * SYNODIC))).isoformat()

    return {"phase": name, "illumination": round((1 - math.cos(2 * math.pi * frac)) / 2 * 100),
            "next_full": when(0.5), "next_new": when(0.0), "approximate": True}


def holidays(ctx, cfg, loc=None):
    """National holidays plus provincial ones for every configured location, labelled by place.
    `items` feeds the Coming up tile (next few); `year` is this year and next, for the calendar page."""
    places = {l["holiday_region"]: l["name"] for l in ctx.cfg["locations"]}

    def keep(rows):
        found = []
        for row in rows:
            where = [] if row.get("global") else [places[r] for r in (row.get("counties") or []) if r in places]
            if row.get("global") or where:
                found.append({"date": row["date"], "name": row.get("localName") or row["name"], "where": where})
        return found

    out = keep(ctx.json("https://date.nager.at/api/v3/NextPublicHolidays/CA"))
    every = {}
    for year in (ctx.now.year, ctx.now.year + 1):
        try:
            for item in keep(ctx.json(f"https://date.nager.at/api/v3/PublicHolidays/{year}/CA")):
                every[(item["date"], item["name"])] = item
        except (OSError, ValueError, KeyError):
            pass     # the calendar then shows only the next few; the tile is unaffected
    for item in out:
        every.setdefault((item["date"], item["name"]), item)
    return {"items": out[:5], "year": sorted(every.values(), key=lambda i: (i["date"], i["name"]))}


def events(ctx, cfg, loc):
    key = os.environ.get("TICKETMASTER_KEY")
    if not key:
        raise Skip("TICKETMASTER_KEY is not set")
    start = ctx.now.strftime("%Y-%m-%dT%H:%M:%SZ")
    reply = ctx.json("https://app.ticketmaster.com/discovery/v2/events.json?" + urllib.parse.urlencode(
        [("apikey", key), ("countryCode", "CA"), ("size", 25), ("sort", "date,asc"), ("startDateTime", start)]
        + [("city", c) for c in loc["events_cities"]]))
    seen, items = set(), []
    for event in (reply.get("_embedded") or {}).get("events", []):
        date = (event.get("dates", {}).get("start") or {}).get("localDate")
        link = safe_url(event.get("url"))
        name = clean_text(event.get("name", ""), 120)
        if not (date and link and name) or (name, date) in seen:
            continue
        seen.add((name, date))
        venue = ((event.get("_embedded") or {}).get("venues") or [{}])[0].get("name", "")
        kind = ((event.get("classifications") or [{}])[0].get("segment") or {}).get("name", "")
        items.append({"name": name, "date": date, "venue": clean_text(venue, 80), "kind": clean_text(kind, 40),
                      "link": link})
    return {"place": loc["name"], "place_id": loc["id"], "items": items[: cfg.get("limit", 6)]}


def apod(ctx, cfg, loc=None):
    key = os.environ.get("NASA_API_KEY") or "DEMO_KEY"
    reply = ctx.json("https://api.nasa.gov/planetary/apod?" + q(api_key=key))
    data = {"title": clean_text(reply.get("title", ""), 120), "date": reply.get("date", ""),
            "credit": clean_text(reply.get("copyright", "NASA"), 80),
            "text": clean_text(reply.get("explanation", ""), 280),
            "link": "https://apod.nasa.gov/apod/astropix.html", "image": None}
    if reply.get("media_type") == "image" and safe_url(reply.get("url")):
        data["image"] = ctx.save_image("apod", reply["url"])
    return data


def launches(ctx, cfg, loc=None):
    reply = ctx.json("https://ll.thespacedevs.com/2.2.0/launch/upcoming/?" + q(limit=cfg.get("limit", 4), mode="list"))
    return {"items": [{"name": clean_text(r.get("name", ""), 100), "net": r.get("net", ""),
                       "status": clean_text((r.get("status") or {}).get("name", ""), 40)}
                      for r in reply.get("results", [])]}


def iss(ctx, cfg, loc=None):
    pos = ctx.json("http://api.open-notify.org/iss-now.json", allow_http=True)["iss_position"]
    return {"latitude": round(float(pos["latitude"]), 1), "longitude": round(float(pos["longitude"]), 1)}


def meal(ctx, cfg, loc=None):
    row = ctx.json("https://www.themealdb.com/api/json/v1/1/random.php")["meals"][0]
    thumb = row.get("strMealThumb") or ""
    image = None
    for candidate in (thumb + "/medium", thumb):
        try:
            image = ctx.save_image("meal", candidate)
            break
        except Exception as error:
            print(f"  meal: image skipped: {redact(error)}", file=sys.stderr)
    return {"name": clean_text(row.get("strMeal", ""), 100), "category": clean_text(row.get("strCategory") or "", 40),
            "area": clean_text(row.get("strArea") or "", 40), "image": image,
            "link": "https://www.themealdb.com/meal/" + re.sub(r"\D", "", row.get("idMeal", ""))}


def pets(ctx, cfg, loc=None):
    data = {"dog": None, "fox": None, "fact": None}
    for name, fetch in (
            ("dog", lambda: ctx.save_image("dog", ctx.json("https://dog.ceo/api/breeds/image/random")["message"])),
            ("fox", lambda: ctx.save_image("fox", ctx.json("https://randomfox.ca/floof/")["image"])),
            ("fact", lambda: clean_text(ctx.json("https://catfact.ninja/fact")["fact"], 220))):
        try:
            data[name] = fetch()
        except Exception as error:
            print(f"  pets: {name} skipped: {redact(error)}", file=sys.stderr)
    if not any(data.values()):
        raise ValueError("nothing could be fetched")
    return data


# ---------- news ----------

def clean_text(text, limit=200):
    text = html.unescape(re.sub(r"<[^>]*>", "", str(text or "")))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def safe_url(url):
    url = (url or "").strip()
    parts = urllib.parse.urlparse(url)
    return url if parts.scheme in ("http", "https") and parts.netloc else None


def parse_date(text):
    text = (text or "").strip()
    if not text:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError):
        parsed = None
    if parsed is None:
        try:
            parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_feed(raw, source, lang):
    """Return [{title, link, published, source, lang}] from RSS 2.0 or Atom. Rejects DTDs."""
    head = raw[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in raw[:65536].lower():
        raise ValueError("feed contains a DTD; refused")
    root = ET.fromstring(raw)
    items = []
    for node in root.iter():
        if local(node.tag) not in ("item", "entry"):
            continue
        fields = {}
        for child in node:
            name = local(child.tag)
            if name == "link" and child.get("href"):
                if child.get("rel", "alternate") == "alternate" or "link" not in fields:
                    fields["link"] = child.get("href")
            elif name in ("title", "link", "pubDate", "published", "updated", "date") and name not in fields:
                fields[name] = "".join(child.itertext())
        title, link = clean_text(fields.get("title", ""), 200), safe_url(fields.get("link"))
        if not title or not link:
            continue
        when = parse_date(fields.get("pubDate") or fields.get("published") or fields.get("updated") or fields.get("date"))
        items.append({"title": title, "link": link, "source": source, "lang": lang,
                      "published": when.isoformat() if when else None})
    return items


def news(ctx, cfg, loc=None):
    cutoff = ctx.now - dt.timedelta(days=cfg.get("max_age_days", 7))
    sections, failed, tried = [], [], 0
    for section in cfg["sections"]:
        drop = [d.lower() for d in section.get("drop_title_contains", [])]
        pool = []
        for feed in section["feeds"]:
            tried += 1
            try:
                items = parse_feed(ctx.get(feed["url"]), feed["name"], feed.get("lang", "en"))
            except Exception as error:
                failed.append(feed["name"])
                print(f"  news: {feed['name']} failed: {redact(error)}", file=sys.stderr)
                continue
            items = [i for i in items if not any(d in i["title"].lower() for d in drop)
                     and (i["published"] is None or parse_date(i["published"]) >= cutoff)]
            items.sort(key=lambda i: i["published"] or "", reverse=True)
            pool += items[: section.get("per_feed", 3)]
        pool.sort(key=lambda i: i["published"] or "", reverse=True)
        sections.append({"title": section["title"], "items": pool[: section.get("limit", 5)]})
    if tried and len(failed) == tried:
        raise ValueError("every feed failed")
    return {"sections": [s for s in sections if s["items"]], "failed": failed}


PER_LOCATION = ("weather", "events")
MODULES = {"weather": weather, "moon": moon, "holidays": holidays, "events": events, "apod": apod,
           "launches": launches, "iss": iss, "meal": meal, "pets": pets, "news": news}


# ---------- run ----------

def load_previous(path):
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if doc.get("version") == VERSION else {}
    except (OSError, ValueError):
        return {}


def write_json(path, doc):
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def jobs(cfg):
    """(key, function, source config, location) for every tile; per-location sources repeat per place."""
    for name, fn in MODULES.items():
        scfg = (cfg.get("sources") or {}).get(name) or {}
        if name in PER_LOCATION:
            for loc in cfg["locations"]:
                yield f"{name}.{loc['id']}", fn, scfg, loc
        else:
            yield name, fn, scfg, None


def run(cfg, out, get, now, force=False):
    out.mkdir(parents=True, exist_ok=True)
    ctx = Context(cfg, get, out / "media", now)
    all_jobs = list(jobs(cfg))
    wanted = {key for key, _, scfg, _ in all_jobs if scfg.get("enabled", True) is not False}
    previous = load_previous(out / "feed.json").get("sections", {})
    sections = {k: v for k, v in previous.items() if k in wanted}  # drops removed or disabled tiles
    results = []
    for key, fn, scfg, loc in all_jobs:
        if key not in wanted:
            continue
        ttl = dt.timedelta(minutes=scfg.get("ttl_minutes", 60))
        old = sections.get(key)
        if old and not force:
            fetched = parse_date(old.get("fetched"))
            if fetched and now - fetched < ttl:
                results.append((key, "cached", ""))
                continue
        try:
            data = fn(ctx, scfg, loc)
        except Skip as skip:
            sections.pop(key, None)
            results.append((key, "skipped", str(skip)))
            continue
        except Exception as error:
            results.append((key, "FAIL", redact(f"{type(error).__name__}: {error}")))
            continue
        sections[key] = {"fetched": now.isoformat(),
                         "max_age_minutes": scfg.get("max_age_minutes", 4 * ttl.total_seconds() / 60), "data": data}
        results.append((key, "ok", ""))
    ordered = {key: sections[key] for key, *_ in all_jobs if key in sections}
    doc = {"version": VERSION, "generated": now.isoformat(), "locations": [l["name"] for l in cfg["locations"]],
           "sections": ordered, "failed": [n for n, s, _ in results if s == "FAIL"]}
    write_json(out / "feed.json", doc)
    return doc, results


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=ROOT / "content" / "feeds.yaml")
    parser.add_argument("--out", type=Path, default=Path("/srv/jrf/status"))
    parser.add_argument("--force", action="store_true", help="ignore ttl_minutes and refetch everything")
    parser.add_argument("--check", action="store_true",
                        help="refetch everything into a temporary folder and print one line per source")
    args = parser.parse_args()
    cfg = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    now = dt.datetime.now(UTC)
    if args.check:
        with tempfile.TemporaryDirectory() as tmp:
            _, results = run(cfg, Path(tmp), http_get, now, force=True)
    else:
        _, results = run(cfg, args.out, http_get, now, force=args.force)
    for name, state, note in results:
        print(f"{state:8} {name}" + (f"  {note}" if note else ""))
    failed = [n for n, s, _ in results if s == "FAIL"]
    return 1 if args.check and failed else 0


if __name__ == "__main__":
    sys.exit(main())
