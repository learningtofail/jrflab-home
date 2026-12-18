import datetime as dt
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import build  # noqa: E402


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.content = self.tmp / "content"
        shutil.copytree(ROOT / "content", self.content)
        self.addCleanup(shutil.rmtree, self.tmp)

    def edit(self, name, change):
        path = self.content / name
        data = yaml.safe_load(path.read_text())
        change(data)
        path.write_text(yaml.safe_dump(data, sort_keys=False))

    def run_build(self, **kwargs):
        return build.build(self.content, self.tmp / "dist", today=dt.date(2026, 12, 12), **kwargs)

    def home(self):
        return (self.tmp / "dist" / "home" / "index.html").read_text()

    def data(self):
        match = re.search(r'<script id="site-data" type="application/json">(.*?)</script>', self.home(), re.S)
        return json.loads(match.group(1))

    def ids(self):
        return [s["id"] for g in self.data()["groups"] for s in g["services"]]

    def test_published_cards_only(self):
        self.assertEqual(self.run_build(), [])
        self.assertIn("seerr", self.ids())
        self.assertNotIn("jellyfin", self.ids())
        self.assertNotIn("jellyfin.jrflab.dev", self.home())

    def test_review_build_has_all_nine(self):
        self.assertEqual(self.run_build(show_all=True), [])
        self.assertEqual(len(self.ids()), 9)

    def test_unknown_check_id_fails(self):
        (self.content / "check-ids.txt").write_text("real:one\n")
        self.edit("catalogue.yaml", lambda d: d["services"][0].update(checks=["made:up"]))
        self.assertIn("jellyfin: check id made:up does not exist", self.run_build())

    def test_checks_without_id_list_fail(self):
        self.edit("catalogue.yaml", lambda d: d["services"][0].update(checks=["real:one"]))
        self.assertEqual(len(self.run_build()), 1)

    def test_host_name_on_family_page_fails(self):
        self.edit("help.yaml", lambda d: d["report"].append("Ask about srv-example"))
        self.assertTrue(any("srv-example" in e for e in self.run_build()))
        self.assertFalse((self.tmp / "dist").exists())

    def test_unlisted_address_fails(self):
        self.edit("help.yaml", lambda d: d["report"].append("Try 192.168.250.43"))
        self.assertTrue(any("192.168.250.43" in e for e in self.run_build()))

    def test_text_is_escaped(self):
        entry = {"date": dt.date(2026, 12, 12), "service": "All", "type": "New",
                 "what": "<script>x</script>", "action": "Nothing"}
        self.edit("changelog.yaml", lambda d: d.update(entries=[entry]))
        self.assertEqual(self.run_build(), [])
        self.assertNotIn("<script>x", self.home())

    def test_page_ships_only_the_icons_it_uses(self):
        self.assertEqual(self.run_build(), [])
        icons = sorted(p.name for p in (self.tmp / "dist" / "home" / "icons").iterdir())
        self.assertEqual(icons, ["immich.svg", "seerr.svg"])
        self.assertTrue((self.tmp / "dist" / "home" / "js" / "main.js").exists())
        self.assertIn('href="https://seerr.jrflab.dev"', self.home())  # no-JS fallback list
        self.assertNotIn("Add a service", self.home())  # admin only

    def test_fonts_ship_with_licenses_and_every_face_has_a_file(self):
        self.assertEqual(self.run_build(), [])
        css = (ROOT / "web" / "style.css").read_text(encoding="utf-8")
        faces = re.findall(r'url\("fonts/([^"]+)"\)', css)
        self.assertEqual(len(faces), 6)
        sites = ["home"] + (["admin"] if (self.content / "admin.yaml").exists() else [])
        for site in sites:
            fonts = self.tmp / "dist" / site / "fonts"
            for name in faces:
                self.assertEqual((fonts / name).read_bytes()[:4], b"wOF2", name)
            self.assertEqual(len(list(fonts.glob("*-LICENSE.txt"))), 3)
        for href in re.findall(r'rel="preload" href="fonts/([^"]+)"', self.home()):
            self.assertIn(href, faces)

    def test_paths_are_relative_so_pages_can_serve_a_sub_path(self):
        self.assertEqual(self.run_build(), [])
        home = self.tmp / "dist" / "home"
        texts = [p.read_text(encoding="utf-8") for p in [*home.glob("*.html"), home / "style.css", *home.glob("js/*.js")]]
        for text in texts:
            self.assertEqual(re.findall(r'(?:href|src)="/[^"]*"|url\("/|fetch\("/|src: `/', text), [])
        self.assertIn('http-equiv="Content-Security-Policy" content="default-src \'self\'', self.home())

    def test_status_map_is_written_beside_the_site_not_inside_it(self):
        self.edit("catalogue.yaml", lambda d: d["services"][7].update(checks=["tunnel:cloudflared"]))
        (self.content / "check-ids.txt").write_text("tunnel:cloudflared\n")
        self.assertEqual(self.run_build(), [])
        dist = self.tmp / "dist"
        data = json.loads((dist / "status-map.json").read_text())
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["services"]["seerr"], {"published": True, "checks": ["tunnel:cloudflared"]})
        self.assertEqual(data["services"]["jellyfin"], {"published": False, "checks": []})
        self.assertFalse(list((dist / "home").rglob("status-map.json")))
        self.assertNotIn("tunnel:cloudflared", self.home())

    def test_failed_build_leaves_no_status_map(self):
        self.edit("help.yaml", lambda d: d["report"].append("Ask about srv-example"))
        self.assertTrue(self.run_build())
        self.assertFalse((self.tmp / "dist").exists())

    def test_admin_is_optional(self):
        (self.content / "admin.yaml").unlink(missing_ok=True)
        self.assertEqual(self.run_build(), [])
        self.assertFalse((self.tmp / "dist" / "admin").exists())

    def test_missing_logo_fails(self):
        self.edit("catalogue.yaml", lambda d: d["services"][0].update(logo="nope"))
        self.assertIn("jellyfin: no icon web/icons/nope.svg", self.run_build())

    def test_bad_monogram_and_access_fail(self):
        self.edit("catalogue.yaml", lambda d: d["services"][0].update(monogram="Jel", access="Sometimes"))
        errors = self.run_build()
        self.assertIn("jellyfin: monogram must be one or two letters", errors)
        self.assertTrue(any(e.startswith("jellyfin: access must be one of") for e in errors))

    def test_web_search_must_be_https(self):
        self.edit("catalogue.yaml", lambda d: d.update(web_search="http://example.com/?q="))
        self.assertIn("web_search must start with https://", self.run_build())

    def test_bad_changelog_entry_fails(self):
        entry = {"date": dt.date(2026, 12, 12), "service": "nope", "type": "Oops",
                 "what": "a", "action": "b"}
        self.edit("changelog.yaml", lambda d: d.update(entries=[entry]))
        self.assertEqual(len(self.run_build()), 2)


if __name__ == "__main__":
    unittest.main()
