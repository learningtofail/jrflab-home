import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "feeds"))
import fetch_feeds as ff  # noqa: E402

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 20

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Snow &amp; cold <b>today</b></title><link>https://a.example/1</link><pubDate>Fri, 18 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Bad link</title><link>javascript:alert(1)</link></item>
<item><title>No weather alerts. No watches or warnings in effect</title><link>https://a.example/3</link><pubDate>Fri, 18 Dec 2026 09:00:00 GMT</pubDate></item>
<item><title>Too old</title><link>https://a.example/4</link><pubDate>Mon, 01 Jan 2024 09:00:00 GMT</pubDate></item>
</channel></rss>"""
ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">
<entry><title>Atom story</title><link rel="alternate" href="https://b.example/x"/><updated>2026-12-18T08:00:00Z</updated></entry>
</feed>"""

WEATHER = {"current": {"temperature_2m": -3.4, "apparent_temperature": -9.1, "weather_code": 71,
                       "wind_speed_10m": 18.2, "relative_humidity_2m": 80},
           "daily": {"time": ["2026-12-18", "2026-12-19"], "weather_code": [71, 3], "temperature_2m_max": [-2, 0],
                     "temperature_2m_min": [-8, -5], "precipitation_probability_max": [60, 10],
                     "sunrise": ["2026-12-18T07:18", "x"], "sunset": ["2026-12-18T16:23", "x"]}}
AIR = {"current": {"us_aqi": 42}}
HOLIDAYS = [{"date": "2026-12-25", "name": "Christmas Day", "localName": "Christmas Day", "global": True, "counties": None},
            {"date": "2027-01-01", "name": "New Year", "localName": "New Year", "global": True, "counties": None},
            {"date": "2027-06-24", "name": "St-Jean", "localName": "Fête nationale", "global": False, "counties": ["CA-QC"]},
            {"date": "2027-08-02", "name": "Civic", "localName": "Civic", "global": False, "counties": ["CA-ON"]}]


def cfg(**overrides):
    base = {"locations": [
        {"id": "mississauga", "name": "Mississauga", "latitude": 43.6, "longitude": -79.6, "timezone": "America/Toronto",
         "holiday_region": "CA-ON", "events_cities": ["Toronto", "Mississauga"]},
        {"id": "montreal", "name": "Montréal", "latitude": 45.5, "longitude": -73.5, "timezone": "America/Toronto",
         "holiday_region": "CA-QC", "events_cities": ["Montreal"]}],
            "sources": {"weather": {"ttl_minutes": 30}, "holidays": {"ttl_minutes": 60},
                        "news": {"ttl_minutes": 60, "max_age_days": 7, "sections": [
                            {"title": "Local", "limit": 5, "per_feed": 3,
                             "drop_title_contains": ["no watches"],
                             "feeds": [{"name": "A", "url": "https://a.example/rss", "lang": "en"},
                                       {"name": "B", "url": "https://b.example/atom", "lang": "fr"}]}]},
                        }}
    base["sources"].update(overrides)
    for name in ff.MODULES:
        base["sources"].setdefault(name, {"enabled": False})
    return base


class Fake:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, url, limit=0, allow_http=False):
        self.calls.append(url)
        for part, value in self.routes.items():
            if part in url:
                if isinstance(value, Exception):
                    raise value
                return value if isinstance(value, bytes) else json.dumps(value).encode()
        raise AssertionError("unexpected request " + url)


ROUTES = {"air-quality-api": AIR, "api.open-meteo.com": WEATHER, "nager.at": HOLIDAYS,
          "a.example/rss": RSS, "b.example/atom": ATOM}


class FeedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp)

    def run_feeds(self, get, config=None, now=NOW, **kw):
        return ff.run(config or cfg(), self.tmp, get, now, **kw)

    def test_parse_rss_and_atom(self):
        rss = ff.parse_feed(RSS, "A", "en")
        self.assertEqual(rss[0]["title"], "Snow & cold today")
        self.assertNotIn("Bad link", [i["title"] for i in rss])
        atom = ff.parse_feed(ATOM, "B", "fr")
        self.assertEqual((atom[0]["link"], atom[0]["lang"]), ("https://b.example/x", "fr"))

    def test_dtd_is_refused(self):
        evil = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><rss><channel/></rss>'
        with self.assertRaises(ValueError):
            ff.parse_feed(evil, "A", "en")

    def test_news_filters_and_merges(self):
        doc, _ = self.run_feeds(Fake(ROUTES))
        items = doc["sections"]["news"]["data"]["sections"][0]["items"]
        titles = [i["title"] for i in items]
        self.assertEqual(titles, ["Snow & cold today", "Atom story"])  # alert, old and bad-link items dropped

    def test_weather_and_holiday_shapes(self):
        doc, _ = self.run_feeds(Fake(ROUTES))
        self.assertEqual([k for k in doc["sections"] if k.startswith("weather")], ["weather.mississauga", "weather.montreal"])
        self.assertEqual(doc["sections"]["weather.montreal"]["data"]["place"], "Montréal")
        wx = doc["sections"]["weather.mississauga"]["data"]
        self.assertEqual((wx["current"]["temp"], wx["current"]["condition"], wx["sunrise"]), (-3, "Light snow", "07:18"))
        self.assertEqual(wx["air"], {"aqi": 42, "label": "Good"})
        items = doc["sections"]["holidays"]["data"]["items"]
        names = {h["name"]: h["where"] for h in items}
        self.assertEqual(names["Fête nationale"], ["Montréal"])
        self.assertEqual(names["Civic"], ["Mississauga"])
        self.assertEqual(names["Christmas Day"], [])

    def test_failure_keeps_last_good_data(self):
        self.run_feeds(Fake(ROUTES))
        later = NOW + dt.timedelta(hours=2)
        broken = dict(ROUTES, **{"api.open-meteo.com": OSError("down")})
        doc, results = self.run_feeds(Fake(broken), now=later)
        self.assertIn(("weather.montreal", "FAIL", "OSError: down"), results)
        self.assertEqual(doc["failed"], ["weather.mississauga", "weather.montreal"])
        self.assertEqual(doc["sections"]["weather.montreal"]["fetched"], NOW.isoformat())

    def test_ttl_skips_refetch(self):
        self.run_feeds(Fake(ROUTES))
        again = Fake(ROUTES)
        _, results = self.run_feeds(again, now=NOW + dt.timedelta(minutes=10))
        self.assertEqual(again.calls, [])
        self.assertTrue(all(state == "cached" for _, state, _ in results if state != "skipped"))

    def test_missing_key_hides_events(self):
        import os
        os.environ.pop("TICKETMASTER_KEY", None)
        _, results = self.run_feeds(Fake(ROUTES), config=cfg(events={"ttl_minutes": 60}))
        self.assertEqual([s for n, s, _ in results if n.startswith("events")], ["skipped", "skipped"])

    def test_errors_do_not_leak_keys(self):
        self.assertEqual(ff.redact("GET https://x/y?api_key=SECRET&a=1 failed"), "GET https://x/y?api_key=***&a=1 failed")

    def test_image_must_be_an_image(self):
        ctx = ff.Context(cfg(), Fake({"img": b"<html>nope</html>"}), self.tmp / "media", NOW)
        with self.assertRaises(ValueError):
            ctx.save_image("dog", "https://img.example/a")
        ctx = ff.Context(cfg(), Fake({"img": JPEG}), self.tmp / "media", NOW)
        self.assertEqual(ctx.save_image("dog", "https://img.example/a"), "/status/media/dog.jpg")

    def test_pets_survive_partial_failure(self):
        routes = {"dog.ceo": {"message": "https://img.example/d.jpg"}, "img.example": JPEG,
                  "randomfox": OSError("down"), "catfact": {"fact": "Cats sleep a lot."}}
        ctx = ff.Context(cfg(), Fake(routes), self.tmp / "media", NOW)
        data = ff.pets(ctx, {})
        self.assertEqual((data["dog"], data["fox"], data["fact"]), ("/status/media/dog.jpg", None, "Cats sleep a lot."))

    def test_events_query_covers_every_city_and_stays_per_place(self):
        import os
        os.environ["TICKETMASTER_KEY"] = "secret"
        self.addCleanup(os.environ.pop, "TICKETMASTER_KEY", None)
        body = {"_embedded": {"events": [
            {"name": "Band", "url": "https://tm.example/1", "dates": {"start": {"localDate": "2026-12-30"}}},
            {"name": "Band", "url": "https://tm.example/1", "dates": {"start": {"localDate": "2026-12-30"}}}]}}
        fake = Fake(dict(ROUTES, ticketmaster=body))
        doc, _ = self.run_feeds(fake, config=cfg(events={"ttl_minutes": 60}))
        urls = [u for u in fake.calls if "ticketmaster" in u]
        self.assertEqual(len(urls), 2)
        self.assertIn("city=Toronto&city=Mississauga", urls[0])
        self.assertIn("city=Montreal", urls[1])
        self.assertEqual(len(doc["sections"]["events.montreal"]["data"]["items"]), 1)  # duplicate removed

    def test_removed_tiles_leave_feed_json(self):
        self.run_feeds(Fake(ROUTES))
        doc, _ = self.run_feeds(Fake(ROUTES), force=True, config=cfg(holidays={"enabled": False}))
        self.assertNotIn("holidays", doc["sections"])

    def test_moon_at_known_new_and_full(self):
        ctx = ff.Context(cfg(), Fake({}), self.tmp, dt.datetime(2000, 1, 6, 18, 14, tzinfo=UTC))
        self.assertEqual((ff.moon(ctx, {})["phase"], ff.moon(ctx, {})["illumination"]), ("New Moon", 0))
        ctx = ff.Context(cfg(), Fake({}), self.tmp, dt.datetime(2000, 1, 21, 12, 0, tzinfo=UTC))
        self.assertEqual(ff.moon(ctx, {})["phase"], "Full Moon")

    def test_output_is_valid_json_and_versioned(self):
        self.run_feeds(Fake(ROUTES))
        doc = json.loads((self.tmp / "feed.json").read_text())
        self.assertEqual(doc["version"], 1)
        self.assertFalse(list(self.tmp.glob(".*.tmp")))


if __name__ == "__main__":
    unittest.main()
