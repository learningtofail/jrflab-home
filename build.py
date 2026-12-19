#!/usr/bin/env python3
"""Validate content/ and build the two static sites into dist/home and dist/admin, plus dist/status-map.json."""
import argparse
import datetime as dt
import html
import hashlib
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
# Which notice a changelog entry becomes on the Get alerts page. An entry may override it with `notice:` (or "none").
NOTICE_FOR_TYPE = {"New": "service", "Planned maintenance": "service", "Removed": "service", "Changed": "software", "Fixed": "software"}
NOTICES = ("service", "software", "other", "none")
PLATFORMS = ("android", "ios", "tv", "windows", "mac", "linux")
FIELDS = ("id", "name", "icon", "category", "monogram", "access", "published", "url",
          "description", "at_home", "away", "needs", "setup")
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


def validate(catalogue, changelog):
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
        if entry.get("notice") is not None and entry.get("notice") not in NOTICES:
            errors.append(f"{where}: notice must be one of {', '.join(NOTICES)}")
        for field in ("what", "action"):
            if not entry.get(field):
                errors.append(f"{where}: missing {field}")
    return errors


def validate_apps(apps, service_ids):
    errors = []
    for sid, entry in (apps or {}).items():
        if sid not in service_ids:
            errors.append(f"apps.yaml: unknown service {sid}")
            continue
        if not str(entry.get("about", "")).strip():
            errors.append(f"apps.yaml {sid}: missing about")
        listed = entry.get("apps") or []
        picks = [a for a in listed if a.get("pick")]
        if listed and len(picks) != 1:
            errors.append(f"apps.yaml {sid}: exactly one app must have pick: true")
        for app in listed:
            for field in ("name", "where", "why", "store"):
                if not str(app.get(field, "")).strip():
                    errors.append(f"apps.yaml {sid}: an app is missing {field}")
            bad = [p for p in app.get("platforms") or [] if p not in PLATFORMS]
            if bad:
                errors.append(f"apps.yaml {sid} {app.get('name', '?')}: unknown platform {', '.join(map(str, bad))}")
            if not str(app.get("store", "")).startswith("https://"):
                errors.append(f"apps.yaml {sid} {app.get('name', '?')}: store must start with https://")
        for feat in entry.get("features") or []:
            if not str(feat.get("title", "")).strip() or not str(feat.get("text", "")).strip():
                errors.append(f"apps.yaml {sid}: a feature needs a title and text")
        for shot in entry.get("screenshots") or []:
            for field in ("file", "alt", "caption"):
                if not str(shot.get(field, "")).strip():
                    errors.append(f"apps.yaml {sid}: a screenshot is missing {field}")
            name = str(shot.get("file", ""))
            if name and not (ROOT / "web" / "screens" / name).is_file():
                errors.append(f"apps.yaml {sid}: web/screens/{name} does not exist")
        more = entry.get("more_apps")
        if more and not str(more.get("url", "")).startswith("https://"):
            errors.append(f"apps.yaml {sid}: more_apps url must start with https://")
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


def skip_link(body):
    """The first thing a keyboard or screen-reader user meets: a way past the menu to the content (WCAG 2.4.1)."""
    target = "app" if '<main id="app"' in body else "main"
    return f'<a class="skip-link" href="#{target}">Skip to main content</a>\n'


def mark_main(body):
    """Give the page's <main> an id the skip link can reach, and let it take focus when the link is used."""
    if '<main id="app"' in body:
        return body.replace('<main id="app"', '<main id="app" tabindex="-1"', 1)
    return body.replace("<main ", '<main id="main" tabindex="-1" ', 1)


def page(title, body, scripts="", page_class="", pwa=True):
    skip = skip_link(body)
    body = mark_main(body)
    return (
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="robots" content="noindex, nofollow">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{CSP}">\n'
        f"<title>{esc(title)}</title>\n"
        '<link rel="manifest" href="manifest.json">\n'
        '<meta name="theme-color" content="#2e0b63">\n'
        '<link rel="icon" type="image/png" sizes="32x32" href="pwa/favicon-32.png">\n'
        '<link rel="apple-touch-icon" href="pwa/apple-touch-icon.png">\n'
        '<meta name="mobile-web-app-capable" content="yes">\n'
        '<meta name="apple-mobile-web-app-capable" content="yes">\n'
        '<meta name="apple-mobile-web-app-title" content="Home">\n'
        '<link rel="stylesheet" href="style.css">\n'
        '<link rel="preload" href="fonts/atkinson-hyperlegible-latin-400-normal.woff2" as="font" type="font/woff2" crossorigin>\n'
        '<link rel="preload" href="fonts/archivo-latin-800-normal.woff2" as="font" type="font/woff2" crossorigin>\n'
        '<script src="theme.js"></script>\n'
        f'{"<script src=\"pwa.js\" defer></script><script src=\"signout.js\" defer></script><script src=\"menu.js\" defer></script>" + chr(10) if pwa else ""}'
        f"{scripts}</head>\n<body{f' class="{page_class}"' if page_class else ''}>\n{skip}{body}\n</body>\n</html>\n"
    )


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")


def masthead(home=True):
    links = ('<a href="fix.html">Not working?</a><a href="media.html">Downloads</a><a href="calendar.html">Calendar</a><a href="tickets.html">What&#8217;s going on</a><a href="alerts.html">Get alerts</a><a href="help.html">Help and setup</a><a href="#changes">What changed</a>' if home
             else '<a href="./">Back to Home</a>')
    return f"""<header class="mast"><div class="mast-inner">
<a class="wordmark" href="./">jrflab home<b>.</b></a>
<button class="menu-toggle" type="button" aria-expanded="false" aria-controls="site-menu" hidden><span class="menu-icon" aria-hidden="true"></span><span>Menu</span></button>
<nav id="site-menu" class="mast-meta" aria-label="Site">{links}<button class="sign-out" type="button">Sign out</button><button class="theme-toggle" type="button" hidden>Dark theme</button></nav>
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
            "url": s["url"], "page": f"app-{s['id']}.html", "description": s["description"], "access": s["access"],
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
    """Which card ids exist and which are published. Read by the droplet's status writer, never served.

    The checker tags its own checks with these card ids in its private inventory, so no internal address,
    port or host name is ever written into this repository.
    """
    return {"version": 1, "services": {s["id"]: {"published": bool(s["published"])} for s in catalogue["services"]}}


def embed(data):
    """JSON that is safe inside a <script type="application/json"> element."""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def copy_fonts(out):
    """Ship the self-hosted fonts and their licenses; the OFL asks for the license to travel with the files."""
    shutil.copytree(ROOT / "web" / "fonts", out / "fonts")


def app_icon_html(service):
    if service.get("logo"):
        plate = " plate-dark" if service.get("logo_plate", "light") == "dark" else ""
        return (f'<span class="app-icon app-icon-lg{plate}" aria-hidden="true">'
                f'<img src="icons/{esc(service["logo"])}.svg" alt="" width="40" height="40"></span>')
    return f'<span class="app-icon app-icon-lg app-mono mono-{slug(service["category"])}" aria-hidden="true">{esc(service["monogram"])}</span>'


def trouble_steps_for(service, entry, helpdoc):
    return [helpdoc["app_trouble"][service["access"]], *helpdoc["app_trouble"]["common"], *(entry.get("extra_trouble") or [])]


def pick_label(service, apps):
    """What the app does first, then its name: people know the job before they know the product."""
    short = (apps.get(service["id"]) or {}).get("short")
    name = esc(service["name"])
    return f'{esc(short)} <span class="pick-name">({name})</span>' if short else name


def client_names(service, apps):
    """Other apps people may use to reach this service, as listed on its page (the service's own name excluded)."""
    own = service["name"].lower()
    names = [a["name"] for a in (apps.get(service["id"]) or {}).get("apps") or []]
    return [n for n in names if n.lower() != own]


def pick_apps(service, apps):
    names = client_names(service, apps)
    return f'<span class="pick-apps">Also through: {esc(", ".join(names))}</span>' if names else ""


def fix_clients_note(service, apps):
    names = client_names(service, apps)
    if not names:
        return ""
    return (f'<p class="hint">Using an app such as {esc(", ".join(names))}? The steps below still apply: it talks to the same server, '
            f'so "down" here means the app will not work either. If the status is up, check the server address and your sign-in in the app\'s settings.</p>')


def fix_body(services, apps, helpdoc):
    """Something not working? Pick the app, see its status and steps, then tell the admin."""
    picks = "".join(
        f'<label class="check"><input type="radio" name="app" value="{esc(s["id"])}"><span>{pick_label(s, apps)}{pick_apps(s, apps)}</span></label>' for s in services)
    sections = "".join(
        f'<section class="fix-app" data-fix="{esc(s["id"])}" hidden><h2>{pick_label(s, apps)}</h2>'
        f'<p class="status" data-status="{esc(s["id"])}" data-state="unknown"><span class="shape" aria-hidden="true"></span><span class="word">Can\'t check</span></p>'
        f'<p class="hint" data-hint="{esc(s["id"])}">Status is unavailable. Try it.</p>'
        f'<p class="fix-down" hidden>The checker already sees this as not working, so the admin has been told. You can still add details below.</p>'
        f'{fix_clients_note(s, apps)}'
        f'<h3>Try these first</h3><ol>{"".join(f"<li>{esc(x)}</li>" for x in trouble_steps_for(s, apps.get(s["id"]) or {}, helpdoc))}</ol>'
        f'<p><a href="app-{esc(s["id"])}.html">All about {esc(s["name"])}</a></p></section>'
        for s in services)
    kinds = "".join(
        f'<label class="check"><input type="radio" name="kind" value="{k}"{" checked" if k == "wont_open" else ""}> {label}</label>'
        for k, label in (("wont_open", "It will not open"), ("sign_in", "It will not let me sign in"),
                         ("slow", "It is slow or keeps stopping"), ("other", "Something else"), ("access", "I need an account")))
    return f"""{masthead(home=False)}
<main class="sheet fix-page">
<h1>Something not working?</h1>
<p>Pick the app. You will see whether it is up right now and what to try, then you can tell the admin.</p>
<fieldset><legend>Which app</legend><div class="app-picks">{picks}</div></fieldset>
{sections}
<form id="fix-form" hidden>
<fieldset><legend>What is happening</legend>{kinds}</fieldset>
<div><label for="fix-message" id="fix-message-label">Details (optional, up to 300 characters)</label>
<textarea id="fix-message" name="message" maxlength="300" rows="3"></textarea></div>
<div><label for="fix-name">Your first name (optional)</label>
<input id="fix-name" name="name" type="text" maxlength="30" autocomplete="given-name"></div>
<div><label for="fix-contact">How can the admin reach you? (optional)</label>
<input id="fix-contact" name="contact" type="text" maxlength="60" autocomplete="off" aria-describedby="fix-note" placeholder="A phone number, an email address, or &quot;in person&quot;"></div>
<p class="small">Do not type passwords. The message and how to reach you go only to the admin.</p>
<p class="buttons"><button class="btn btn-primary" type="submit" id="fix-send">Tell the admin</button></p>
</form>
<p id="fix-note" class="alerts-note" role="status" aria-live="polite"></p>
</main>"""


def app_body(service, entry, helpdoc):
    """One page per app: what it is, two ways in, what to do when it fails."""
    name = service["name"]
    examples = "".join(f"<li>{esc(x)}</li>" for x in entry.get("examples") or [])
    about = f"<p>{esc(entry.get('about') or service['description'])}</p>" + (f"<ul>{examples}</ul>" if examples else "")

    listed = sorted(entry.get("apps") or [], key=lambda a: not a.get("pick"))
    recommended = ' <span class="tag">Recommended</span>'
    picks = "".join(
        f'<li class="pick{" is-pick" if a.get("pick") else ""}" data-platforms="{esc(" ".join(a.get("platforms") or []))}"><h4>{esc(a["name"])}'
        f'{recommended if a.get("pick") else ""}</h4>'
        f'<p>{esc(a["where"])}</p>' + (f'<p>{esc(a["cost"])}</p>' if a.get("cost") else "")
        + f'<p>{esc(a["why"])}</p><p><a class="btn" href="{esc(a["store"])}" rel="noopener noreferrer">Get {esc(a["name"])}</a></p></li>'
        for a in listed)
    more = entry.get("more_apps")
    more_html = f'<p><a href="{esc(more["url"])}" rel="noopener noreferrer">{esc(more["label"])}</a></p>' if more else ""
    apps_html = f'<h3 id="install-heading">Install an app</h3><ul class="picks">{picks}</ul>{more_html}' if picks else ""
    steps = "".join(f"<li>{esc(x)}</li>" for x in service["setup"])
    features = "".join(f"<li><h3>{esc(f['title'])}</h3><p>{esc(f['text'])}</p></li>"
                       for f in entry.get("features") or [])
    features_html = f'<section class="features"><h2>What you can do</h2><ul class="feature-list">{features}</ul></section>' if features else ""
    benefits = "".join(f"<li>{esc(b)}</li>" for b in entry.get("benefits") or [])
    benefits_html = f'<section class="benefits"><h2>Why we use it</h2><ul class="tick-list">{benefits}</ul></section>' if benefits else ""
    shots = "".join(
        f'<figure><img src="screens/{esc(x["file"])}" alt="{esc(x["alt"])}" loading="lazy">'
        f'<figcaption>{esc(x["caption"])}</figcaption></figure>' for x in entry.get("screenshots") or [])
    shots_html = f'<section class="shots"><h2>What it looks like</h2><div class="shot-row">{shots}</div></section>' if shots else ""

    trouble_steps = trouble_steps_for(service, entry, helpdoc)
    trouble = "".join(f"<li>{esc(x)}</li>" for x in trouble_steps)
    return f"""{masthead(home=False)}
<main class="sheet app-page">
<header class="app-head">{app_icon_html(service)}
<div class="titles"><h1>{esc(name)}</h1><p>{esc(service["description"])}</p></div>
<p class="status" data-status="{esc(service["id"])}" data-state="unknown"><span class="shape" aria-hidden="true"></span><span class="word">Can't check</span></p>
<p class="hint" data-hint="{esc(service["id"])}">Status is unavailable. Try it.</p></header>
<section><h2>What it is for</h2>{about}</section>
{shots_html}{features_html}{benefits_html}
<section class="gate"><h2>Get started</h2>
<details name="gate"><summary class="btn btn-primary">I have an account</summary><div class="gate-body">
<p>Server address: <code>{esc(service["url"])}</code></p>
<p><a class="btn btn-primary" href="{esc(service["url"])}">Open {esc(name)} in the browser</a></p>
{apps_html}
<h3>First-time setup</h3><ol>{steps}</ol>
<dl><dt>Works from</dt><dd>{esc(service["access"])}</dd><dt>At home</dt><dd>{esc(service["at_home"])}</dd>
<dt>Away</dt><dd>{esc(service["away"])}</dd><dt>You need</dt><dd>{esc(service["needs"])}</dd></dl>
</div></details>
<details name="gate"><summary class="btn">I need access</summary><div class="gate-body">
<p>The admin sets up accounts, on home Wi-Fi.</p>
<p><a class="btn btn-primary" href="fix.html?app={esc(service["id"])}&amp;kind=access">Ask the admin for access</a></p>
</div></details></section>
<section><h2>If it is not working</h2><ol>{trouble}</ol>
<p>Still stuck? <a href="fix.html?app={esc(service["id"])}">Tell the admin</a>.</p></section>
</main>"""


def login_body():
    return f"""<header class="mast"><div class="mast-inner"><span class="wordmark">jrflab home<b>.</b></span>
<nav class="mast-meta" aria-label="Site"><button class="theme-toggle" type="button" hidden>Dark theme</button></nav></div></header>
<main class="sheet login-page">
<h1>Family sign-in</h1>
<p>Type the family password to open the home page. If you do not have it, ask the admin.</p>
<form id="login-form" method="post" action="login.html">
<input class="visually-hidden" type="text" name="username" value="family" autocomplete="username" tabindex="-1" aria-hidden="true" readonly>
<div><label for="login-password">Password</label>
<input id="login-password" name="password" type="password" aria-describedby="login-note" autocomplete="current-password" required autofocus>
<label class="check show-password"><input type="checkbox" id="login-show"> Show password</label></div>
<p class="buttons"><button class="btn btn-primary" type="submit" id="login-send">Sign in</button></p>
<p id="login-note" class="alerts-note" role="status" aria-live="polite"></p>
</form>
<form id="device-form" hidden>
<h2>Who is this?</h2>
<p>Tell the admin who is signing in and which device this is. Only the admin sees it, and the admin can cut a device off if it is lost.</p>
<div><label for="device-name">Your first name</label>
<input id="device-name" name="name" type="text" aria-describedby="device-note" maxlength="30" autocomplete="given-name" required></div>
<div><label for="device-label">Name for this device</label>
<input id="device-label" name="device" type="text" maxlength="30" autocomplete="off" required placeholder="For example, Maria's phone"></div>
<p class="buttons"><button class="btn btn-primary" type="submit" id="device-send">Continue</button></p>
<p id="device-note" class="alerts-note" role="status" aria-live="polite"></p>
</form>
<noscript><p>Signing in needs JavaScript.</p></noscript>
</main>"""


def calendar_body():
    kinds = {"holiday": "Holidays", "moon": "Moon phases", "launch": "Rocket launches", "show": "Shows and events", "news": "Home page news"}
    boxes = "".join(f'<label class="check"><input type="checkbox" name="kind" value="{k}" checked><span class="dot dot-{k}" aria-hidden="true"></span>{v}</label>'
                    for k, v in kinds.items())
    return f"""{masthead(home=False)}
<main class="sheet calendar-page">
<h1>Calendar</h1>
<noscript><p>The calendar needs scripts turned on. Holidays and news are also on the <a href="./">home page</a>.</p></noscript>
<fieldset class="cal-filters"><legend>Show</legend>{boxes}</fieldset>
<div class="cal-bar">
<button class="btn" type="button" id="cal-prev" aria-label="Previous month">&#8249;<span class="cal-bar-text"> Previous</span></button>
<h2 id="cal-title" class="cal-title" aria-live="polite"></h2>
<button class="btn" type="button" id="cal-next" aria-label="Next month"><span class="cal-bar-text">Next </span>&#8250;</button>
<button class="btn" type="button" id="cal-today">Today</button>
</div>
<p class="small">Arrow keys move between days, Page Up and Page Down change month.</p>
<div id="cal-root"></div>
<section id="cal-day" class="cal-day" aria-live="polite" aria-labelledby="cal-day-title"></section>
<p class="small">Holidays are Canadian national plus Ontario and Qu&#233;bec. Moon phases are worked out here and are right to about a day.
Launches come from Launch Library 2 and shows from Ticketmaster when the admin has set that up. Home page news is the list of changes on the home page.
Nothing from the family&#8217;s own calendars is shown here.</p>
</main>"""


def media_body():
    return f"""{masthead(home=False)}
<main class="sheet media-page">
<h1>Downloads</h1>
<p>What the TV, movie and music apps are fetching for the house right now, and how much each one is keeping up to date. This page only shows.
To ask for a movie or a show, use <strong>Moonfin</strong> on your phone or TV, or open <a href="app-seerr.html">Seerr</a>. For music, use Report a problem and say what you would like; the admin adds it.</p>
<p><a class="btn btn-primary" href="app-seerr.html">Ask for a movie or show</a> <a class="btn" href="fix.html">Ask for music</a></p>
<noscript><p>This page needs scripts turned on.</p></noscript>
<p id="media-note" class="alerts-note" role="status" aria-live="polite">Loading.</p>
<div id="media-root"></div>
</main>"""


def tickets_body():
    return f"""{masthead(home=False)}
<main class="sheet tickets-page">
<h1>What's going on</h1>
<p>Every problem anyone reports is listed here, so you can see whether the admin already knows. If it is happening to you
too, press <strong>I have this too</strong> instead of sending another report. Account requests are only shown to the person who asked.</p>
<p id="tickets-note" class="alerts-note" role="status" aria-live="polite"></p>
<section aria-labelledby="open-h"><h2 id="open-h">Open</h2><ul id="tickets-open" class="ticket-list"></ul></section>
<section aria-labelledby="done-h"><h2 id="done-h">Recently closed</h2><ul id="tickets-done" class="ticket-list"></ul></section>
<p><a class="btn btn-primary" href="fix.html">Report a problem</a> <a class="btn" href="alerts.html">Get updates on my reports</a></p>
</main>"""


def alerts_body(services, apps):
    boxes = "".join(
        f'<label class="check"><input type="checkbox" name="service" value="{esc(s["id"])}"><span>{pick_label(s, apps)}{pick_apps(s, apps)}</span></label>'
        for s in services)
    return f"""{masthead(home=False)}
<main class="sheet alerts-page">
<h1>Get alerts</h1>
<p>Get a notification on this device when a service goes down or comes back, or when the admin has news. Alerts are off
until you turn them on, and they only apply to the device you turn them on from.</p>
<p id="alerts-note" class="alerts-note" role="status" aria-live="polite"></p>
<form id="alerts-form" hidden>
<div id="alerts-code-row"><label for="alerts-code">Alert code from the admin</label>
<input id="alerts-code" name="code" type="text" autocomplete="off" autocapitalize="none" spellcheck="false"></div>
<div><label for="alerts-label">Device name (optional, helps the admin)</label>
<input id="alerts-label" name="label" type="text" maxlength="30" autocomplete="off"></div>
<fieldset><legend>Tell me when a service is</legend>
<label class="check"><input type="checkbox" name="state" value="down" checked> Down</label>
<label class="check"><input type="checkbox" name="state" value="problems"> Having problems</label>
<label class="check"><input type="checkbox" name="state" value="recovered" checked> Back up</label>
</fieldset>
<fieldset><legend>Also tell me about</legend>
<label class="check"><input type="checkbox" name="notice" value="service"><span>Service updates <span class="pick-name">(maintenance, new apps and changes)</span></span></label>
<label class="check"><input type="checkbox" name="notice" value="software"><span>Software updates <span class="pick-name">(new versions of the apps)</span></span></label>
<label class="check"><input type="checkbox" name="notice" value="other"><span>Other messages from the admin</span></label>
<label class="check"><input type="checkbox" name="tickets"><span>Updates on my reports <span class="pick-name">(when the admin replies or changes a report you sent or followed)</span></span></label>
</fieldset>
<fieldset><legend>Which services (for the up and down alerts)</legend>
<label class="check"><input type="radio" name="scope" value="all" checked> All of them</label>
<label class="check"><input type="radio" name="scope" value="some"> Only the ones I choose</label>
<div id="alerts-services" class="service-picks" hidden>{boxes}</div>
</fieldset>
<fieldset><legend>Quiet hours</legend>
<label class="check"><input type="checkbox" name="quiet"> No alerts during quiet hours</label>
<div id="alerts-quiet-times" hidden>
<p><label for="alerts-start">From</label> <input id="alerts-start" name="start" type="time" value="22:00">
<label for="alerts-end">to</label> <input id="alerts-end" name="end" type="time" value="07:00"></p>
<p class="small">Uses this device's time zone (<span id="alerts-zone"></span>). If something is still wrong when quiet hours end, you get one summary.</p>
</div>
</fieldset>
<p class="buttons"><button class="btn btn-primary" type="submit" id="alerts-save">Turn on alerts</button>
<button class="btn" type="button" id="alerts-test" hidden>Send a test</button>
<button class="btn" type="button" id="alerts-off" hidden>Turn off alerts</button></p>
<p class="small">"Having problems" can come and go, so it may be noisy. If alerts stop arriving, open this page and turn them on again.</p>
</form>
<noscript><p>Alerts need JavaScript.</p></noscript>
</main>"""


def write_changes(out, changelog):
    """changes.json: the changelog for the push service, which announces each entry once to devices that opted in."""
    rows = []
    for entry in sorted(changelog.get("entries") or [], key=lambda e: e["date"]):
        notice = entry.get("notice") or NOTICE_FOR_TYPE[entry["type"]]
        if notice == "none":
            continue
        key = f"{entry['date']}|{entry['service']}|{entry['type']}|{entry['what']}"
        rows.append({"id": hashlib.sha256(key.encode()).hexdigest()[:16], "date": entry["date"].isoformat(), "service": entry["service"],
                     "type": entry["type"], "what": entry["what"], "action": entry["action"], "notice": notice})
    (out / "changes.json").write_text(json.dumps({"changes": rows}, indent=1) + "\n", encoding="utf-8")


def build_home(catalogue, changelog, helpdoc, out, show_all, today, apps_doc=None):
    services = [s for s in catalogue["services"] if s["published"] or show_all]
    data = site_data(catalogue, changelog, helpdoc, services, today)
    fallback = "".join(f'<li><a href="{esc(s["page"])}">{esc(s["name"])}</a> {esc(s["description"])}</li>'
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
        f"<section><h3><a href=\"app-{esc(s['id'])}.html\">{esc(s['name'])}</a></h3><ul>{''.join(f'<li>{esc(x)}</li>' for x in s['setup'])}</ul></section>"
        for s in services)
    report = "".join(f"<li>{esc(r)}</li>" for r in helpdoc["report"])
    body = f"""{masthead(home=False)}
<main class="sheet">
<h1>Help and setup</h1>
<p><strong><a href="fix.html">{esc(helpdoc['contact'])}</a></strong> It sends the admin a notification. Say:</p><ul>{report}</ul>
{topics}
<h2>Set up each app</h2>
<div class="columns">{setup}</div>
</main>"""
    apps = apps_doc or {}
    for s in services:
        (out / f"app-{s['id']}.html").write_text(
            page(s["name"], app_body(s, apps.get(s["id"]) or {}, helpdoc), '<script type="module" src="js/app.js"></script>\n'),
            encoding="utf-8")
    (out / "help.html").write_text(page("Help and setup", body), encoding="utf-8")
    (out / "fix.html").write_text(
        page("Something not working?", fix_body(services, apps, helpdoc), '<script type="module" src="js/fix.js"></script>\n'), encoding="utf-8")
    (out / "login.html").write_text(
        page("Family sign-in", login_body(), '<script type="module" src="js/login.js"></script>\n', pwa=False), encoding="utf-8")
    (out / "calendar.html").write_text(
        page("Calendar", calendar_body(), '<script type="module" src="js/calendar.js"></script>\n'), encoding="utf-8")
    (out / "media.html").write_text(
        page("Downloads", media_body(), '<script type="module" src="js/media.js"></script>\n'), encoding="utf-8")
    (out / "tickets.html").write_text(
        page("What's going on", tickets_body(), '<script type="module" src="js/tickets.js"></script>\n'), encoding="utf-8")
    (out / "alerts.html").write_text(
        page("Get alerts", alerts_body(services, apps), '<script type="module" src="js/alerts.js"></script>\n'), encoding="utf-8")
    write_changes(out, changelog)
    listed = [{"id": s["id"], "name": s["name"], "page": f"app-{s['id']}.html"} for s in services]
    (out / "services.json").write_text(json.dumps({"services": listed}, indent=1) + "\n", encoding="utf-8")   # names for alert text
    for asset in ("style.css", "theme.js", "pwa.js", "signout.js", "menu.js"):
        shutil.copy(ROOT / "web" / asset, out / asset)
    shutil.copytree(ROOT / "web" / "js", out / "js")
    if (ROOT / "web" / "screens").is_dir():
        shutil.copytree(ROOT / "web" / "screens", out / "screens")
    copy_fonts(out)
    icons = {s["logo"] for s in services if s.get("logo")}
    (out / "icons").mkdir()
    for name in sorted(icons):
        shutil.copy(ROOT / "web" / "icons" / f"{name}.svg", out / "icons" / f"{name}.svg")
    write_pwa(out)


MANIFEST = {
    "id": "./",
    "name": "jrflab home",
    "short_name": "Home",
    "description": "Our family services, in one place.",
    "start_url": "./",
    "scope": "./",
    "display": "standalone",
    "background_color": "#2e0b63",
    "theme_color": "#2e0b63",
    "icons": [
        {"src": "pwa/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "pwa/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "pwa/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ],
}


def write_pwa(out):
    """Manifest, icons and the offline worker. Runs last so the worker lists every shipped file."""
    shutil.copytree(ROOT / "web" / "pwa", out / "pwa")
    (out / "manifest.json").write_text(json.dumps(MANIFEST, indent=1) + "\n", encoding="utf-8")
    shipped = sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())
    digest = hashlib.sha256()
    for name in shipped:
        digest.update(name.encode() + b"\0" + (out / name).read_bytes() + b"\0")
    shell = ["./"] + shipped
    worker = (ROOT / "web" / "sw.js").read_text(encoding="utf-8")
    worker = worker.replace('"__BUILD__"', json.dumps(digest.hexdigest()[:12]), 1)
    worker = worker.replace('["__SHELL__"]', json.dumps(shell), 1)
    (out / "sw.js").write_text(worker, encoding="utf-8")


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
    apps = load(content / "apps.yaml") if (content / "apps.yaml").exists() else {}
    errors = validate(catalogue, changelog) + validate_apps(apps, {s["id"] for s in catalogue.get("services", [])})
    if errors:
        return errors
    if dist.exists():
        shutil.rmtree(dist)
    build_home(catalogue, changelog, helpdoc, dist / "home", show_all, today or dt.date.today(), apps)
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
