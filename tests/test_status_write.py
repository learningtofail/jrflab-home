import datetime as dt
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ops" / "droplet"))
import home_status_write as writer  # noqa: E402

NOW = dt.datetime(2026, 12, 18, 18, 0, tzinfo=dt.timezone.utc)


def doc(**changes):
    base = {"version": 1, "generated": "2026-12-18T17:58:00Z", "maintenance": False,
            "services": [{"id": "seerr", "state": "working", "cause": ""}, {"id": "immich", "state": "down", "cause": "Restarting"}]}
    base.update(changes)
    return json.dumps(base).encode()


class WriterTest(unittest.TestCase):
    def setUp(self):
        self.out = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.out)
        self.pings = []
        self.map = self.out.parent / f"{self.out.name}-map.json"
        self.addCleanup(self.map.unlink, missing_ok=True)
        self.set_map({"seerr": True, "immich": True})

    def set_map(self, cards):
        self.map.write_text(json.dumps({"version": 1, "services": {k: {"published": v} for k, v in cards.items()}}))

    def push(self, raw):
        return writer.run(raw, self.out, NOW, Path("/nonexistent"), lambda p: self.pings.append(p), self.map)

    def public(self):
        return json.loads((self.out / "public.json").read_text())

    def test_good_push_writes_the_file_and_pings_once(self):
        self.push(doc())
        self.assertEqual(self.public()["services"][1], {"id": "immich", "state": "down", "cause": "Restarting"})
        self.assertEqual(len(self.pings), 1)
        self.assertEqual((self.out / "public.json").stat().st_mode & 0o777, 0o644)

    def test_time_is_normalised_to_utc_and_cause_defaults_to_empty(self):
        raw = doc(generated="2026-12-18T12:58:00-05:00", services=[{"id": "seerr", "state": "working"}])
        self.push(raw)
        self.assertEqual(self.public()["generated"], "2026-12-18T17:58:00Z")
        self.assertEqual(self.public()["services"], [{"id": "seerr", "state": "working", "cause": ""}])

    def test_unpublished_and_unknown_cards_are_dropped(self):
        self.set_map({"seerr": True, "immich": False})
        self.push(doc(services=[{"id": "seerr", "state": "working"}, {"id": "immich", "state": "down"},
                                {"id": "karakeep", "state": "working"}]))
        self.assertEqual(self.public()["services"], [{"id": "seerr", "state": "working", "cause": ""}])

    def test_card_flagged_with_a_non_true_value_is_not_published(self):
        self.map.write_text(json.dumps({"version": 1, "services": {"seerr": {"published": "yes"}, "immich": {}}}))
        self.push(doc())
        self.assertEqual(self.public()["services"], [])

    def test_unreadable_map_rejects_and_keeps_the_old_file(self):
        self.push(doc())
        before = (self.out / "public.json").read_bytes()
        for bad in (None, "not json", '{"version": 1}', '{"services": []}'):
            if bad is None:
                self.map.unlink()
            else:
                self.map.write_text(bad)
            with self.assertRaises(writer.Rejected) as caught:
                self.push(doc())
            self.assertIn("status map is unreadable", str(caught.exception))
        self.assertEqual((self.out / "public.json").read_bytes(), before)

    def reject(self, raw, text):
        self.push(doc())  # a good file is already live
        before = (self.out / "public.json").read_bytes()
        pinged = len(self.pings)
        with self.assertRaises(writer.Rejected) as caught:
            self.push(raw)
        self.assertIn(text, str(caught.exception))
        self.assertEqual((self.out / "public.json").read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["public.json"])
        self.assertEqual(len(self.pings), pinged)  # a rejected push never pings

    def test_rejections_keep_the_old_file_and_leave_no_temp_files(self):
        self.reject(b"not json", "not JSON")
        self.reject(b"\xff\xfe", "not JSON")
        self.reject(b"[]", "top-level keys")
        self.reject(doc(version=2), "version")
        self.reject(doc(version=True), "version")
        self.reject(doc(maintenance="no"), "maintenance")
        self.reject(doc(generated="yesterday"), "ISO time")
        self.reject(doc(generated="2026-12-18T17:58:00"), "time zone")
        self.reject(doc(generated="2026-12-18T19:00:00Z"), "future")
        self.reject(doc(services="all"), "services")
        self.reject(doc(services=[{"id": "x"}]), "id and state")
        self.reject(doc(services=[{"id": "x", "state": "working", "host": "srv-one"}]), "id and state")
        self.reject(doc(services=[{"id": "Seerr", "state": "working"}]), "id is invalid")
        self.reject(doc(services=[{"id": "../x", "state": "working"}]), "id is invalid")
        self.reject(doc(services=[{"id": "a", "state": "working"}, {"id": "a", "state": "down"}]), "repeated")
        self.reject(doc(services=[{"id": "a", "state": "up"}]), "unknown state")
        self.reject(doc(services=[{"id": "a", "state": "down", "cause": "Disk full on srv-one"}]), "fixed list")

    def test_extra_top_level_key_is_rejected(self):
        raw = json.loads(doc())
        raw["nodes"] = ["srv-one"]
        self.reject(json.dumps(raw).encode(), "top-level keys")

    def test_size_and_count_limits(self):
        self.reject(b" " * (writer.MAX_BYTES + 1), "too large")
        many = [{"id": f"s{i}", "state": "working"} for i in range(writer.MAX_SERVICES + 1)]
        self.reject(doc(services=many), "at most")

    def test_ping_never_raises_and_never_fetches_plain_http(self):
        writer.ping(Path("/nonexistent"))  # missing file: ignored
        ping_file = self.out / "ping-url"
        ping_file.write_text("http://127.0.0.1:1/")
        writer.ping(ping_file)  # not https: not fetched
        ping_file.write_text("https://127.0.0.1:1/")
        writer.ping(ping_file)  # unreachable monitor: swallowed

    def test_main_rejects_bad_input_with_code_2_and_prints_the_version(self):
        self.assertEqual(writer.main([], io.BytesIO(b"nope")), 2)
        self.assertEqual(writer.main(["--version"], io.BytesIO(b"")), 0)


if __name__ == "__main__":
    unittest.main()
