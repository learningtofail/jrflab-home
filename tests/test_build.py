import datetime as dt
import json
import re
import shutil
import subprocess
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

    def only(self, *ids):
        """Publish exactly these cards, whatever the real catalogue says."""
        self.edit("catalogue.yaml", lambda d: [s.update(published=s["id"] in ids) for s in d["services"]])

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
        self.only("seerr", "immich")
        self.assertEqual(self.run_build(), [])
        self.assertIn("seerr", self.ids())
        self.assertNotIn("jellyfin", self.ids())
        self.assertNotIn("jellyfin.jrflab.dev", self.home())

    def test_review_build_has_all_nine(self):
        self.assertEqual(self.run_build(show_all=True), [])
        self.assertEqual(len(self.ids()), 9)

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
        self.only("seerr", "immich")
        self.assertEqual(self.run_build(), [])
        icons = sorted(p.name for p in (self.tmp / "dist" / "home" / "icons").iterdir())
        self.assertEqual(icons, ["immich.svg", "seerr.svg"])
        self.assertTrue((self.tmp / "dist" / "home" / "js" / "main.js").exists())
        self.assertIn('href="app-seerr.html"', self.home())  # no-JS fallback list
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
        self.only("seerr", "immich")
        self.assertEqual(self.run_build(), [])
        dist = self.tmp / "dist"
        data = json.loads((dist / "status-map.json").read_text())
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["services"]["seerr"], {"published": True})
        self.assertEqual(data["services"]["jellyfin"], {"published": False})
        self.assertFalse(list((dist / "home").rglob("status-map.json")))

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


    # ── app pages ──
    def app_page(self, sid):
        return (self.tmp / "dist" / "home" / f"app-{sid}.html").read_text(encoding="utf-8")

    def test_every_published_card_gets_an_app_page_and_unpublished_do_not(self):
        self.only("seerr", "immich")
        self.assertEqual(self.run_build(), [])
        home = self.tmp / "dist" / "home"
        self.assertTrue((home / "app-seerr.html").exists())
        self.assertTrue((home / "app-immich.html").exists())
        self.assertFalse((home / "app-jellyfin.html").exists())

    def test_review_build_has_rich_pages_for_jellyfin_and_navidrome(self):
        self.assertEqual(self.run_build(show_all=True), [])
        jelly = self.app_page("jellyfin")
        self.assertLess(jelly.index("Moonfin"), jelly.index("Jellyfin for Android TV"))
        self.assertIn("Recommended", jelly)
        music = self.app_page("navidrome")
        self.assertLess(music.index("subtracks"), music.index("Symfonium"))
        self.assertIn("com.subtracks", music)
        self.assertIn("https://www.navidrome.org/apps/", music)

    def test_app_page_has_two_choices_and_no_address_before_the_click(self):
        self.assertEqual(self.run_build(), [])
        page = self.app_page("seerr")
        self.assertEqual(page.count("<details name=\"gate\">"), 2)
        self.assertIn("I have an account", page)
        self.assertIn("I need access", page)
        # the server address sits inside the first choice, after its summary, not in the header
        self.assertGreater(page.index("https://seerr.jrflab.dev"), page.index("I have an account"))
        self.assertNotIn("https://seerr.jrflab.dev", page[:page.index("I have an account")])

    def test_pages_name_the_admin_and_never_a_person_or_a_plain_mailto(self):
        self.assertEqual(self.run_build(show_all=True), [])
        home = self.tmp / "dist" / "home"
        for path in home.glob("*.html"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("mailto:", text, path.name)
            self.assertNotIn("@gmail.com", text, path.name)
            self.assertNotIn("Faysal", text, path.name)
            self.assertNotIn("Gibran", text, path.name)

    def test_home_links_go_to_the_app_page_not_the_server(self):
        self.assertEqual(self.run_build(), [])
        data = self.data()
        for group in data["groups"]:
            for service in group["services"]:
                self.assertEqual(service["page"], f"app-{service['id']}.html")

    def test_apps_file_checks(self):
        def bad(change):
            apps = yaml.safe_load((self.content / "apps.yaml").read_text())
            change(apps)
            (self.content / "apps.yaml").write_text(yaml.safe_dump(apps, sort_keys=False))
            return self.run_build()
        self.assertIn("apps.yaml: unknown service nope", bad(lambda a: a.update(nope={"about": "x"})))
        self.assertIn("apps.yaml jellyfin: exactly one app must have pick: true",
                      bad(lambda a: a["jellyfin"]["apps"][0].update(pick=False)))
        self.assertTrue(any("store must start with https://" in e
                            for e in bad(lambda a: a["jellyfin"]["apps"][0].update(store="http://x"))))

    def test_app_pages_show_features_and_benefits(self):
        self.assertEqual(self.run_build(show_all=True), [])
        for sid in ("jellyfin", "navidrome", "seerr", "immich", "audiobookshelf",
                    "kavita", "karakeep", "miniflux", "cloud"):
            html = self.app_page(sid)
            self.assertIn("What you can do", html, sid)
            self.assertIn("Why we use it", html, sid)
            self.assertGreaterEqual(html.count("<li><h3>"), 5, sid)

    def test_apps_validation_flags_bad_features_and_screenshots(self):
        errs = build.validate_apps(
            {"jellyfin": {"about": "x", "features": [{"title": "", "text": "t"}],
                          "screenshots": [{"file": "nope.png", "alt": "a", "caption": "c"}]}},
            {"jellyfin"})
        self.assertTrue(any("feature needs" in e for e in errs))
        self.assertTrue(any("does not exist" in e for e in errs))

    def test_screenshots_render_when_files_exist(self):
        screens = ROOT / "web" / "screens"
        screens.mkdir(exist_ok=True)
        shot = screens / "_test.png"
        shot.write_bytes(b"\x89PNG\r\n\x1a\n")
        self.addCleanup(lambda: (shot.unlink(missing_ok=True), screens.rmdir() if not any(screens.iterdir()) else None))
        self.edit("apps.yaml", lambda d: d["seerr"].update(
            screenshots=[{"file": "_test.png", "alt": "Seerr home", "caption": "The home screen"}]))
        self.assertEqual(self.run_build(show_all=True), [])
        html = self.app_page("seerr")
        self.assertIn("What it looks like", html)
        self.assertIn('src="screens/_test.png"', html)

    def test_pwa_manifest_icons_and_head_tags(self):
        self.assertEqual(self.run_build(show_all=True), [])
        site = self.tmp / "dist" / "home"
        manifest = json.loads((site / "manifest.json").read_text())
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["start_url"], "./")
        self.assertIn("maskable", [i["purpose"] for i in manifest["icons"]])
        for icon in manifest["icons"]:
            self.assertTrue((site / icon["src"]).is_file(), icon["src"])
        self.assertTrue((site / "pwa" / "apple-touch-icon.png").is_file())
        for page in sorted(site.glob("*.html")):
            html = page.read_text()
            self.assertIn('rel="manifest" href="manifest.json"', html, page.name)
            self.assertIn('name="theme-color"', html, page.name)
            self.assertIn('rel="apple-touch-icon"', html, page.name)
            if page.name == "login.html":
                self.assertNotIn('src="pwa.js"', html)   # no worker before sign-in
            else:
                self.assertIn('src="pwa.js"', html, page.name)

    def test_service_worker_lists_shell_and_never_caches_status(self):
        self.assertEqual(self.run_build(show_all=True), [])
        site = self.tmp / "dist" / "home"
        worker = (site / "sw.js").read_text()
        self.assertNotIn("__BUILD__", worker)
        self.assertNotIn("__SHELL__", worker)
        shell = json.loads(re.search(r"const SHELL = (\[.*\]);", worker).group(1))
        for name in ("./", "index.html", "app-jellyfin.html", "style.css", "manifest.json", "pwa/icon-192.png"):
            self.assertIn(name, shell)
        self.assertNotIn("sw.js", shell)
        self.assertFalse([n for n in shell if n.startswith("status")])
        self.assertIn('"status/"', worker)   # the fetch handler skips live data

    def test_service_worker_cache_name_follows_the_content(self):
        def build_id():
            self.assertEqual(self.run_build(show_all=True), [])
            text = (self.tmp / "dist" / "home" / "sw.js").read_text()
            return re.search(r'const BUILD = "([0-9a-f]{12})"', text).group(1)
        first, again = build_id(), build_id()
        self.assertEqual(first, again)
        self.edit("catalogue.yaml", lambda d: d["services"][0].update(description="A different line."))
        self.assertNotEqual(first, build_id())

    def test_alerts_page_is_opt_in_and_lists_services(self):
        self.assertEqual(self.run_build(show_all=True), [])
        out = self.tmp / "dist" / "home"
        page = (out / "alerts.html").read_text()
        self.assertIn('js/alerts.js', page)
        self.assertIn('id="alerts-form" hidden', page)
        for state in ("down", "problems", "recovered"):
            self.assertIn(f'name="state" value="{state}"', page)
        self.assertIn('name="quiet"', page)
        self.assertNotIn('name="problems" value="problems" checked', page)
        self.assertRegex(page, r'value="problems">')   # Having problems is not ticked by default
        self.assertIn('href="alerts.html"', (out / "index.html").read_text())
        self.assertIn(">Get alerts</a>", (out / "index.html").read_text())
        for kind in ("service", "software", "other"):
            self.assertIn(f'name="notice" value="{kind}"><', page)
            self.assertNotIn(f'name="notice" value="{kind}" checked', page)    # opt-in
        listed = json.loads((out / "services.json").read_text())["services"]
        self.assertIn("jellyfin", [s["id"] for s in listed])
        for s in listed:
            self.assertEqual(set(s), {"id", "name", "page"})
            self.assertTrue((out / s["page"]).exists())
            self.assertIn(f'name="service" value="{s["id"]}"', page)

    def test_service_worker_handles_push_and_skips_the_alerts_api(self):
        self.assertEqual(self.run_build(show_all=True), [])
        worker = (self.tmp / "dist" / "home" / "sw.js").read_text()
        self.assertIn('addEventListener("push"', worker)
        self.assertIn('addEventListener("notificationclick"', worker)
        self.assertIn("showNotification", worker)
        self.assertIn('"push/"', worker)

    def test_fix_page_lists_every_app_with_steps_and_a_way_to_tell_the_admin(self):
        self.assertEqual(self.run_build(show_all=True), [])
        out = self.tmp / "dist" / "home"
        page = (out / "fix.html").read_text()
        listed = json.loads((out / "services.json").read_text())["services"]
        for s in listed:
            self.assertIn(f'name="app" value="{s["id"]}"', page)
            self.assertIn(f'data-fix="{s["id"]}"', page)
            self.assertIn(f'fix.html?app={s["id"]}', (out / s["page"]).read_text())
        for kind in ("wont_open", "sign_in", "slow", "other"):
            self.assertIn(f'name="kind" value="{kind}"', page)
        self.assertIn("js/fix.js", page)
        self.assertIn('id="fix-form" hidden', page)
        self.assertIn('name="contact"', page)
        self.assertIn('href="fix.html"', (out / "index.html").read_text())
        self.assertNotIn("@", page)   # no address sits in the page source
        self.assertNotIn("data-mail", page)   # problems go to the admin by notification, not by email
        for sid in ("jellyfin", "seerr"):
            app = (out / f"app-{sid}.html").read_text()
            self.assertIn("Tell the admin", app)
            self.assertNotIn("email the admin about this problem", app)

    def test_no_email_anywhere_and_access_requests_use_the_notification_flow(self):
        self.assertEqual(self.run_build(show_all=True), [])
        out = self.tmp / "dist" / "home"
        for path in out.rglob("*"):
            if path.suffix in (".html", ".js", ".json", ".css"):
                text = path.read_text(errors="ignore")
                for needle in ("data-mail", "mailto:", "gmail", "contactfaysal"):
                    self.assertNotIn(needle, text, f"{needle} in {path.name}")
        self.assertFalse((out / "js" / "mail.js").exists())
        for s in json.loads((out / "services.json").read_text())["services"]:
            self.assertIn(f'fix.html?app={s["id"]}&amp;kind=access', (out / s["page"]).read_text())
        self.assertIn('name="kind" value="access"', (out / "fix.html").read_text())
        self.assertIn('href="fix.html"', (out / "help.html").read_text())

    def test_menu_links_are_never_hidden_on_narrow_screens(self):
        css = (ROOT / "web" / "style.css").read_text()
        self.assertNotRegex(css, r"\.mast-meta a:not\(:first-child\)\s*\{[^}]*display\s*:\s*none")
        self.assertIn("flex-wrap:wrap", css.split("@media (max-width:720px)", 1)[1].split("}", 8)[0] + css.split("@media (max-width:720px)", 1)[1][:600])

    def test_login_page_is_plain_and_not_a_worker_page(self):
        self.assertEqual(self.run_build(show_all=True), [])
        out = self.tmp / "dist" / "home"
        page = (out / "login.html").read_text()
        self.assertIn('type="password"', page)
        self.assertIn('autocomplete="current-password"', page)
        self.assertIn('autocomplete="username"', page)
        self.assertIn("js/login.js", page)
        self.assertNotIn("pwa.js", page)          # no worker is installed from the sign-in page
        self.assertIn("auth/login", (out / "js" / "login.js").read_text())
        self.assertNotIn("localStorage", (out / "js" / "login.js").read_text())

    def test_install_list_carries_platforms_for_the_visitors_own_device(self):
        self.assertEqual(self.run_build(show_all=True), [])
        page = (self.tmp / "dist" / "home" / "app-jellyfin.html").read_text()
        self.assertIn('id="install-heading"', page)
        self.assertRegex(page, r'data-platforms="android tv ios"')
        self.assertIn("who.js", (self.tmp / "dist" / "home" / "js" / "app.js").read_text())

    def test_unknown_platform_is_an_error(self):
        doc = yaml.safe_load((self.content / "apps.yaml").read_text())
        doc["jellyfin"]["apps"][0]["platforms"] = ["toaster"]
        (self.content / "apps.yaml").write_text(yaml.safe_dump(doc))
        self.assertTrue(any("unknown platform" in e for e in self.run_build(show_all=True)))

    def test_accessibility_basics_on_every_page(self):
        self.run_build(show_all=True)
        pages = sorted((self.tmp / "dist" / "home").glob("*.html"))
        self.assertTrue(pages)
        for page in pages:
            html = page.read_text()
            self.assertIn("lang=", html, page.name)
            self.assertEqual(len(re.findall(r"<main\b", html)), 1, page.name)
            self.assertRegex(html, r'class="skip-link" href="#(app|main)"', page.name)
            self.assertRegex(html, r'<main[^>]*tabindex="-1"', page.name)
            self.assertEqual(len(re.findall(r"<h1\b", html)), 1, page.name)
            if page.name != "login.html":
                self.assertIn('aria-controls="site-menu"', html, page.name)

    def test_type_scale_follows_browser_text_size(self):
        css = (ROOT / "web" / "style.css").read_text()
        self.assertEqual(re.findall(r"font-size:\s*[\d.]+px", css), [], "use rem so the user's text size setting applies")

    def test_sign_in_check_hashes_match_the_server(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = """
import { sha256, solve } from process.argv[1];
""".replace("process.argv[1]", json.dumps((ROOT / "web" / "js" / "pow-core.js").as_uri()))
        script += """
import { createHash } from "node:crypto";
for (const s of ["", "abc", "x".repeat(55), "x".repeat(56), "x".repeat(64), "1999999999.AbC.def:123456"]) {
  const mine = [...sha256(new TextEncoder().encode(s))].map((w) => w.toString(16).padStart(8, "0")).join("");
  if (mine !== createHash("sha256").update(s).digest("hex")) { console.log("MISMATCH " + s.slice(0, 10)); process.exit(1); }
}
const counter = solve("1999999999.abc.def", 12);
console.log(createHash("sha256").update("1999999999.abc.def:" + counter).digest().readUInt32BE(0) >>> 20 === 0 ? "ok" : "BAD");
"""
        out = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), "ok", out.stdout + out.stderr)

    def test_every_script_parses(self):
        import shutil as sh, subprocess
        if not sh.which("node"):
            self.skipTest("node is not installed")
        self.assertEqual(self.run_build(show_all=True), [])
        site = self.tmp / "dist" / "home"
        for script in sorted([*site.glob("*.js"), *(site / "js").glob("*.js")]):
            done = subprocess.run(["node", "--check", str(script)], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, f"{script.name}: {done.stderr}")

    def test_changes_json_maps_changelog_entries_to_notice_kinds(self):
        (self.content / "changelog.yaml").write_text(yaml.safe_dump({"entries": [
            {"date": dt.date(2026, 12, 20), "service": "jellyfin", "type": "Changed", "what": "Updated.", "action": "Nothing"},
            {"date": dt.date(2026, 12, 21), "service": "All", "type": "Planned maintenance", "what": "Off.", "action": "Nothing"},
            {"date": dt.date(2026, 12, 22), "service": "navidrome", "type": "Fixed", "what": "Quiet fix.", "action": "Nothing", "notice": "none"},
            {"date": dt.date(2026, 12, 23), "service": "kavita", "type": "Changed", "what": "Say so.", "action": "Nothing", "notice": "other"}]}))
        self.assertEqual(self.run_build(show_all=True), [])
        rows = json.loads((self.tmp / "dist" / "home" / "changes.json").read_text())["changes"]
        self.assertEqual([(r["type"], r["notice"]) for r in rows],
                         [("Changed", "software"), ("Planned maintenance", "service"), ("Changed", "other")])   # "none" is left out
        self.assertEqual(len({r["id"] for r in rows}), 3)

    def test_service_worker_never_keeps_a_redirected_or_failed_response(self):
        self.assertEqual(self.run_build(show_all=True), [])
        worker = (self.tmp / "dist" / "home" / "sw.js").read_text()
        self.assertIn("!response.redirected", worker)
        self.assertIn('response.type === "basic"', worker)
        self.assertNotIn("cache.addAll", worker)

    def test_gate_script_edits_only_the_home_block_and_undoes_cleanly(self):
        import subprocess
        script = (ROOT / "ops" / "droplet" / "enable-gate.sh").read_text()
        code = script.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        original = "watch.jrflab.dev {\n\trespond ok\n}\n\n" + (ROOT / "ops" / "droplet" / "Caddyfile.home").read_text()
        caddy = self.tmp / "Caddyfile"
        caddy.write_text(original)

        def run(mode):
            subprocess.run([sys.executable, "-c", code, str(caddy), mode], check=True, env={"PATH": ""})
        run("on")
        run("on")
        text = caddy.read_text()
        self.assertEqual(text.count("forward_auth @gated"), 1)
        self.assertEqual(text.count("handle /auth/*"), 1)
        self.assertNotIn("basic_auth", text)
        self.assertTrue(text.startswith("watch.jrflab.dev {\n\trespond ok\n}\n"))
        self.assertLess(text.index("forward_auth"), text.index("handle_path /status"))
        matcher = text.split("@gated not path", 1)[1].split("\n", 1)[0]
        for kept in ("/login.html", "/js/login.js", "/style.css", "/manifest.json", "/sw.js", "/pwa/*", "/auth/*", "/push/key"):
            self.assertIn(kept, matcher)
        for gated in ("/push/help", "/status", "/index.html", "/fix.html"):
            self.assertNotIn(gated, matcher)
        run("off")
        self.assertEqual(caddy.read_text(), original)

    def test_gate_script_removes_the_older_popup_password_block(self):
        import subprocess
        script = (ROOT / "ops" / "droplet" / "enable-gate.sh").read_text()
        code = script.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        base = (ROOT / "ops" / "droplet" / "Caddyfile.home").read_text()
        old = base.replace("\t# Status and feed files", "\t# Family password (enable-gate.sh)\n\t@gated not path /sw.js\n\tbasic_auth @gated {\n\t\tfamily $2a$14$x\n\t}\n\t# Status and feed files", 1)
        caddy = self.tmp / "Caddyfile"
        caddy.write_text(old)
        subprocess.run([sys.executable, "-c", code, str(caddy), "on"], check=True, env={"PATH": ""})
        text = caddy.read_text()
        self.assertNotIn("basic_auth", text)
        self.assertIn("forward_auth", text)


if __name__ == "__main__":
    unittest.main()
