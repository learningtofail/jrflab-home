import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import preview  # noqa: E402

TILES = ("weather", "news", "holidays", "moon", "launches", "events", "apod", "meal", "pets", "iss")


class PreviewTest(unittest.TestCase):
    def test_preview_writes_fresh_samples_for_every_tile(self):
        now = dt.datetime(2026, 12, 18, 20, 0, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "dist-preview"
            self.assertEqual(preview.make(out, now), [])
            status = out / "home" / "status"
            feed = json.loads((status / "feed.json").read_text(encoding="utf-8"))
            public = json.loads((status / "public.json").read_text(encoding="utf-8"))
        names = feed["sections"].keys()
        for tile in TILES:
            self.assertTrue(any(n == tile or n.startswith(tile + ".") for n in names), tile)
        for section in feed["sections"].values():
            fetched = dt.datetime.fromisoformat(section["fetched"].replace("Z", "+00:00"))
            self.assertLess(now - fetched, dt.timedelta(minutes=section["max_age_minutes"]))
        self.assertEqual(len(public["services"]), 9)
        for item in feed["sections"]["holidays"]["data"]["items"]:
            self.assertGreaterEqual(item["date"], now.date().isoformat())

    def test_preview_never_touches_dist(self):
        self.assertNotEqual(preview.OUT, ROOT / "dist")


if __name__ == "__main__":
    unittest.main()
