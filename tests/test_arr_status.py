import datetime as dt
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ops" / "arr"))
sys.path.insert(0, str(ROOT / "ops" / "droplet"))
import arr_status  # noqa: E402
import home_status_write as writer  # noqa: E402

NOW = dt.datetime(2026, 12, 19, 12, 0, tzinfo=dt.timezone.utc)
ROUTES = {
    "/api/v3/queue": {"totalRecords": 3, "records": [
        {"status": "downloading", "size": 1000, "sizeleft": 250, "timeleft": "00:12:30", "trackedDownloadState": "downloading",
         "series": {"title": "Some Show"}, "episode": {"seasonNumber": 1, "episodeNumber": 2}, "movie": {"title": "A Movie"}},
        {"status": "paused", "size": 0, "sizeleft": 0, "series": {"title": "Other"}, "movie": {"title": "Paused Movie"}},
        {"status": "completed", "trackedDownloadState": "importPending", "size": 10, "sizeleft": 0, "timeleft": "1.02:00:00",
         "movie": {"title": "Done"}, "series": {"title": "Done"}}]},
    "/api/v3/series": [{"monitored": True}, {"monitored": False}, {"monitored": True}],
    "/api/v3/movie": [{"monitored": True}],
    "/api/v3/wanted/missing": {"totalRecords": 7},
    "/api/v3/health": [{"type": "warning"}, {"type": "ok"}],
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.headers.get("X-Api-Key") != "k":
            self.send_response(401); self.end_headers(); return
        body = ROUTES.get(self.path.split("?")[0])
        if body is None:
            self.send_response(404); self.end_headers(); return
        data = json.dumps(body).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

    def log_message(self, *a):
        pass


class ArrStatusTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_summary_has_counts_titles_and_passes_the_writer(self):
        doc = arr_status.build({"ARR_SONARR_URL": self.base, "ARR_SONARR_KEY": "k"}, NOW)
        app = doc["apps"][0]
        self.assertEqual(app["counts"], {"queued": 3, "downloading": 1, "monitored": 2, "total": 3, "missing": 7, "warnings": 1})
        self.assertEqual(app["queue"][0], {"title": "Some Show S01E02", "state": "downloading", "progress": 75, "eta": "12m"})
        self.assertEqual(app["queue"][1]["state"], "paused")
        self.assertEqual(app["queue"][2]["state"], "importing")
        self.assertEqual(app["queue"][2]["eta"], "1d 2h")
        cleaned = writer.check_arr(json.dumps(doc).encode(), NOW)
        self.assertEqual(cleaned["apps"][0]["counts"]["missing"], 7)

    def test_unreachable_or_unauthorised_apps_report_not_ok_and_leak_nothing(self):
        down = arr_status.build({"ARR_RADARR_URL": "http://127.0.0.1:9", "ARR_RADARR_KEY": "k",
                                 "ARR_SONARR_URL": self.base, "ARR_SONARR_KEY": "wrong"}, NOW)
        self.assertEqual([(a["id"], a["ok"]) for a in down["apps"]], [("sonarr", False), ("radarr", False)])
        text = json.dumps(down)
        self.assertNotIn("127.0.0.1", text)
        self.assertNotIn("wrong", text)
        writer.check_arr(text.encode(), NOW)

    def test_apps_without_settings_are_skipped(self):
        self.assertEqual(arr_status.build({}, NOW)["apps"], [])

    def test_radarr_uses_the_movie_title(self):
        self.assertEqual(arr_status.row_title("radarr", ROUTES["/api/v3/queue"]["records"][0]), "A Movie")
        self.assertEqual(arr_status.row_title("lidarr", {"artist": {"artistName": "A"}, "album": {"title": "B"}}), "A - B")


if __name__ == "__main__":
    unittest.main()
