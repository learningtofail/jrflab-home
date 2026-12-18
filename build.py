#!/usr/bin/env python3
"""Validate content/ and build the two static sites into dist/home and dist/admin, plus dist/status-map.json."""
import argparse
import datetime as dt
import html
import json
import ipaddress
import re
import shutil
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
# Also sent as a header by Caddy on the home server; GitHub Pages cannot send headers, so the meta tag carries it there.
# frame-ancestors only works as a header and is left out of the meta tag.
CSP = "default-src 'self'; base-uri 'none'; form-action 'none'"
TYPES = ("New", "Changed", "Fixed", "Planned maintenance", "Removed")
FIELDS = ("id", "name", "icon", "category", "monogram", "access", "published", "url",
          "description", "at_home", "away", "needs", "setup", "checks")
ACCESS = ("Home or Tailscale", "Anywhere", "Home only")
NODE_NAMES = re.compile(r"\b(srv-[a-z]+|lxc-[a-z]+)\b")
ADDRESS = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")

# Original generic glyphs, 24x24, stroke only.
ICONS = {
    "film": '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M10 9l5 3-5 3z"/>',
    "music": '<circle cx="7" cy="17" r="3"/><circle cx="17" cy="15" r="3"/><path d="M10 17V5l10-2v12"/>',
    "headphones": '<path d="M4 15v-2a8 8 0 0116 0v2"/><rect x="3" y="14" width="4" height="6" rx="1"/><rect x="17" y="14" width="4" height="6" rx="1"/>',
    "book": '<path d="M12 6C9 4 6 4 3 5v14c3-1 6-1 9 1 3-2 6-2 9-1V5c-3-1-6-1-9 1zM12 6v14"/>',
    "request": '<circle cx="12" cy="12" r="9"/><path d="M12 8v8M8 12h8"/>',
    "photo": '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="2"/><path d="M4 18l5-4 4 3 3-3 4 4"/>',
    "cloud": '<path d="M7 18a4 4 0 010-8 5 5 0 019.6-1A4.5 4.5 0 0117 18z"/>',
    "bookmark": '<path d="M6 3h12v18l-6-4-6 4z"/>',
    "feed": '<circle cx="6" cy="18" r="1.5"/><path d="M5 11a8 8 0 018 8M5 5a14 14 0 0114 14"/>',
}


def esc(value):
    return html.escape(str(value), quote=True)


def load(path):
    with open(path, encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def validate(catalogue, changelog, check_ids):
    errors, seen = [], set()
    for service in catalogue.get("services", []):
        sid = service.get("id", "?")
        missing = [f for f in FIELDS if f not in service]
        if missing:
            errors.append(f"{sid}: missing {', '.join(missing)}")
            continue
        if not re.fullmatch(r"[a-z0-9-]+", sid) or sid in seen:
            errors.append(f"{sid}: id is invalid or used twice")
        seen.add(sid)
        if service["icon"] not in ICONS:
            errors.append(f"{sid}: unknown icon {service['icon']}")
        if service["category"] not in catalogue.get("categories", []):
            errors.append(f"{sid}: unknown category {service['category']}")
        if not re.fullmatch(r"[A-Za-z0-9?]{1,2}", str(service["monogram"])):
            errors.append(f"{sid}: monogram must be one or two letters")
        if service.get("logo") is not None and not (ROOT / "web" / "icons" / f"{service['logo']}.svg").exists():
            errors.append(f"{sid}: no icon web/icons/{service['logo']}.svg")
        if service.get("logo_plate", "light") not in ("light", "dark"):
            errors.append(f"{sid}: logo_plate must be light or dark")
        if service["access"] not in ACCESS:
            errors.append(f"{sid}: access must be one of {', '.join(ACCESS)}")
        if not str(service["url"]).startswith("https://"):
            errors.append(f"{sid}: url must start with https://")
        for check in service["checks"]:
            if check_ids is None:
                errors.append(f"{sid}: lists check {check} but content/check-ids.txt is absent")
            elif check not in check_ids:
                errors.append(f"{sid}: check id {check} does not exist")
    if not str(catalogue.get("web_search", "")).startswith("https://"):
        errors.append("web_search must start with https://")
    for number, entry in enumerate(changelog.get("entries") or [], 1):
        where = f"changelog entry {number}"
        if not isinstance(entry.get("date"), dt.date):
            errors.append(f"{where}: date must be YYYY-MM-DD")
        if entry.get("service") != "All" and entry.get("service") not in seen:
            errors.append(f"{where}: unknown service {entry.get('service')}")
        if entry.get("type") not in TYPES:
            errors.append(f"{where}: type must be one of {', '.join(TYPES)}")
        for field in ("what", "action"):
            if not entry.get(field):
                errors.append(f"{where}: missing {field}")
    return errors


def leaks(folder, allowed):
    """Family pages must not name hosts or show internal addresses."""
    found = []
    for path in sorted(folder.rglob("*")):
        if path.suffix not in {".html", ".js", ".json", ".css", ".svg"}:
            continue
        text = path.read_text(encoding="utf-8")
        found += [f"{path.name}: host name {m}" for m in NODE_NAMES.findall(text)]
        for match in ADDRESS.findall(text):
            try:
                private = ipaddress.ip_address(match).is_private
            except ValueError:
                continue
            if private and match not in allowed:
                found.append(f"{path.name}: internal address {match}")
    return found


def page(title, body, scripts="", page_class=""):
    return (
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="robots" content="noindex, nofollow">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">\n'
        f"<title>{esc(title)}</title>\n"
        '<link rel="stylesheet" href="style.css">\n'
        '<link rel="preload" href="fonts/atkinson-hyperlegible-latin-400-normal.woff2" as="font" type="font/woff2" crossorigin>\n'
        '<link rel="preload" href="fonts/archivo-latin-800-normal.woff2" as="font" type="font/woff2" crossorigin>\n'
        '<script src="theme.js"></script>\n'
        f"{scripts}</head>\n<body{f' class="{page_class}"' if page_class else ''}>\n{body}\n</body>\n</html>\n"
    )


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")


def masthead(home=True):
    links = ('<a href="help.html">Help and setup</a><a href="#changes">What changed</a>' if home
             else '<a href="./">Back to Home</a>')
    return f"""<header class="mast"><div class="mast-inner">
<a class="wordmark" href="./">jrflab home<b>.</b></a>
<nav class="mast-meta" aria-label="Site">{links}<button class="theme-toggle" type="button" hidden>Dark theme</button></nav>
</div></header>"""


def site_data(catalogue, changelog, helpdoc, services, today):
    """Everything the page script draws, embedded in index.html as JSON."""
    entries = changelog.get("entries") or []
    names = {s["id"]: s["name"] for s in catalogue["services"]}
    changed = {}
    for e in sorted(entries, key=lambda e: e["date"]):
        if e["date"] <= today and e["type"] in ("New", "Changed"):
            changed[e["service"]] = {"date": e["date"].isoformat(), "type": "New" if e["type"] == "New" else "Changed"}
    groups = []
    for category in catalogue["categories"]:
        members = [{
            "id": s["id"], "name": s["name"], "logo": s.get("logo"), "plate": s.get("logo_plate", "light"), "monogram": str(s["monogram"]),
            "url": s["url"], "description": s["description"], "access": s["access"],
            "at_home": s["at_home"], "away": s["away"], "needs": s["needs"],
            "setup": [str(x) for x in s["setup"]], "changed": changed.get(s["id"]),
        } for s in services if s["category"] == category]
        if members:
            groups.append({"id": slug(category), "name": category, "services": members})
    recent = sorted((e for e in entries if (today - e["date"]).days <= 90), key=lambda e: e["date"], reverse=True)
    changes = [{"date": e["date"].isoformat(), "service": names.get(e["service"], "All services"),
                "type": e["type"], "what": str(e["what"]), "action": str(e["action"])} for e in recent]
    return {"version": 1, "web_search": catalogue["web_search"], "contact": helpdoc["contact"],
            "groups": groups, "changes": changes}


def status_map(catalogue):
    """Which health-check ids decide each card. Read by the checker, never served: it stays outside dist/home."""
    return {"version": 1, "services": {
        s["id"]: {"published": bool(s["published"]), "checks": [str(c) for c in s["checks"]]}
        for s in catalogue["services"]}}


def embed(data):
    """JSON that is safe inside a <script type="application/json"> element."""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def copy_fonts(out):
    """Ship the self-hosted fonts and their licenses; the OFL asks for the license to travel with the files."""
    shutil.copytree(ROOT / "web" / "fonts", out / "fonts")


def build_home(catalogue, changelog, helpdoc, out, show_all, today):
    services = [s for s in catalogue["services"] if s["published"] or show_all]
    data = site_data(catalogue, changelog, helpdoc, services, today)
    fallback = "".join(f'<li><a href="{esc(s["url"])}">{esc(s["name"])}</a> {esc(s["description"])}</li>'
                       for g in data["groups"] for s in g["services"])
    body = f"""{masthead()}
<main id="app">
<noscript><section class="panel fallback"><h1>Our services</h1><ul>{fallback}</ul>
<p><a href="help.html">Help and setup</a>. {esc(helpdoc['contact'])}</p></section></noscript>
</main>
<script id="site-data" type="application/json">{embed(data)}</script>"""
    out.mkdir(parents=True)
    (out / "index.html").write_text(
        page("Home", body, '<script type="module" src="js/main.js"></script>\n', "home"), encoding="utf-8")

    topics = "".join(
        f"<section><h2>{esc(t['title'])}</h2><ul>{''.join(f'<li>{esc(s)}</li>' for s in t['steps'])}</ul></section>"
        for t in helpdoc["topics"])
    setup = "".join(
        f"<section><h3>{esc(s['name'])}</h3><ul>{''.join(f'<li>{esc(x)}</li>' for x in s['setup'])}</ul></section>"
        for s in services)
    report = "".join(f"<li>{esc(r)}</li>" for r in helpdoc["report"])
    body = f"""{masthead(home=False)}
<main class="sheet">
<h1>Help and setup</h1>
<p><strong>{esc(helpdoc['contact'])}</strong> Include:</p><ul>{report}</ul>
{topics}
<h2>Set up each app</h2>
<div class="columns">{setup}</div>
</main>"""
    (out / "help.html").write_text(page("Help and setup", body), encoding="utf-8")
    for asset in ("style.css", "theme.js"):
        shutil.copy(ROOT / "web" / asset, out / asset)
    shutil.copytree(ROOT / "web" / "js", out / "js")
    copy_fonts(out)
    icons = {s["logo"] for s in services if s.get("logo")}
    (out / "icons").mkdir()
    for name in sorted(icons):
        shutil.copy(ROOT / "web" / "icons" / f"{name}.svg", out / "icons" / f"{name}.svg")


def build_admin(admin, out):
    groups = "".join(
        f'<section><h2>{esc(g["title"])}</h2><ul class="links">'
        + "".join(f'<li><a href="{esc(u)}">{esc(n)}</a></li>' for n, u in g["links"])
        + "</ul></section>"
        for g in admin["groups"])
    body = f"""<header class="mast"><div class="mast-inner"><span class="wordmark">jrflab admin<b>.</b></span>
<nav class="mast-meta" aria-label="Site"><button class="theme-toggle" type="button" hidden>Dark theme</button></nav></div></header>
<main class="sheet">
<p>Health view arrives in a later phase. Until then, the JRFLAB emails are the source of truth.</p>
<section class="add"><h2>Add a service</h2><ol>
<li>Add a block for it to <code>content/catalogue.yaml</code>: group, tile letters (<code>monogram</code>) and <code>access</code>.</li>
<li>Open its address on a phone on Wi-Fi and over Tailscale, then set <code>published: true</code>.</li>
<li>Run the tests, build, and deploy as in <code>DEPLOY.md</code>. Only the admin does this; the family page has no add button.</li>
</ol></section>
{groups}
</main>"""
    out.mkdir(parents=True)
    (out / "index.html").write_text(page("Admin", body), encoding="utf-8")
    for asset in ("style.css", "theme.js"):
        shutil.copy(ROOT / "web" / asset, out / asset)
    copy_fonts(out)


def build(content, dist, show_all=False, today=None):
    catalogue = load(content / "catalogue.yaml")
    changelog = load(content / "changelog.yaml")
    helpdoc = load(content / "help.yaml")
    ids_file = content / "check-ids.txt"
    check_ids = set(ids_file.read_text().split()) if ids_file.exists() else None
    errors = validate(catalogue, changelog, check_ids)
    if errors:
        return errors
    if dist.exists():
        shutil.rmtree(dist)
    build_home(catalogue, changelog, helpdoc, dist / "home", show_all, today or dt.date.today())
    if (content / "admin.yaml").exists():  # kept out of public copies of this project
        build_admin(load(content / "admin.yaml"), dist / "admin")
    errors = leaks(dist / "home", set(helpdoc.get("allowed_addresses", [])))
    if errors:
        shutil.rmtree(dist)
    else:
        (dist / "status-map.json").write_text(json.dumps(status_map(catalogue), indent=1) + "\n", encoding="utf-8")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="include unpublished cards, for review")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    errors = build(ROOT / "content", args.out, args.all)
    for error in errors:
        print(f"ERROR {error}", file=sys.stderr)
    if not errors:
        print(f"built {args.out}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
