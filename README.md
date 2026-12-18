# JRF Lab Home: household home page (dvara)

Live at https://home.jrflab.dev/, published from this repository by GitHub Pages. For an overview of the project, see `PROJECT-SUMMARY.md`.

## Change something
Edit the files in `content/`, then rebuild.

    pip install -r requirements.txt
    python -m unittest discover -s tests
    python build.py          # published cards only
    python build.py --all    # every card, for review
    python -m http.server -d dist/home 8000

To see the whole page, Today tiles and status included, run `python preview.py` and open
http://127.0.0.1:8780/. It builds every card into `dist-preview/` (never `dist/`), adds made-up status
and feed data dated now, and serves with the live CSP. Ctrl+C stops it; `--port N` picks another port.

## GitHub Pages
The page is published by `.github/workflows/pages.yml` on every push to `main`, every 30 minutes (to refresh
the Today tiles and News) and by hand from the Actions tab. It runs the tests, builds `dist/home`, runs
`feeds/fetch_feeds.py` and publishes the result. Paths are relative, so the page works at
`https://<user>.github.io/<repo>/` or on a custom domain; it is served at `home.jrflab.dev` through a
Cloudflare CNAME to `learningtofail.github.io` (DNS only, not proxied). GitHub Pages cannot send headers, so the CSP
travels as a `<meta>` tag (without `frame-ancestors`, which only works as a header).

- Add `TICKETMASTER_KEY` (events) and `NASA_API_KEY` (astronomy picture) under Settings > Secrets and variables > Actions.
- The repository and the page are public. `.gitignore` keeps `content/admin.yaml`, `deploy/` and `DEPLOY.md` on this
  computer, because they name internal machines; the build skips the admin page when `admin.yaml` is absent.
- There is no live status on Pages yet: every app reads "Can't check" until something publishes `status/public.json`.

## Droplet hosting
The page is moving from GitHub Pages to the off-site droplet. Install files, units, the Caddy block and the push-key runbook are in `ops/droplet/`; `README.md` there is the runbook. `build.py` also writes `dist/status-map.json` (card id to `published`), which the droplet's status writer reads to drop any card that is not published. It is never served. The checker ties its own checks to cards in its private inventory (`cards = ["seerr"]`), so no address, port or host name is ever committed here.

## Publish a card
All nine cards are published. For a new service, open its address on a phone on Wi-Fi
and over Tailscale, then set `published: true` in `content/catalogue.yaml`.

## App pages
Every card gets `app-<id>.html`. The tiles on the home page open that page, not the server. A page shows what the app is for, then two choices: "I have an account" (server address, the apps to install with one marked Recommended, first-time setup) and "I need access" (an email link to the admin). `content/apps.yaml` holds the extra detail per app; an app without an entry gets a page from its catalogue block. Only state a `cost` that was read on the store page. The contact address is in `content/help.yaml` (`contact_mail`) and is assembled in the browser. The site says "the admin", never a name.

## Feeds (Today tiles and News)
`feeds/fetch_feeds.py` writes `feed.json` and `media/` into the folder given by `--out`; the Pages workflow
keeps that folder in the Actions cache and copies it into `dist/home/status`. Sources and feed URLs live in
`content/feeds.yaml`. Test with `python3 feeds/fetch_feeds.py --check`.
The page CSP stays `default-src 'self'`, so the browser never calls outside APIs: images are downloaded by the fetcher.

## Look

The page follows the JRF Lab Home design system's palette in a modern layout: a greeting and search hero, an app launcher with each app's own icon, a Today dashboard with drawn weather and moon art, then "How to connect" cards and "What changed".

It is a JavaScript frontend with no framework and no build tools. `build.py` writes a small HTML shell with the service data embedded as JSON, and plain ES modules in `web/js/` draw the page in the browser. JS-off readers get a plain list of links.

- `web/js/main.js` lays out the page. `services.js` draws the launcher and cards, `search.js` the search box (apps first, then the web via `web_search`), `status.js` the live status, `today.js` the tiles and news, and `weather-art.js` the original weather and moon SVG art.
- `web/style.css` holds all styles. Light is the default theme; `web/theme.js` lets each reader pick dark, and the choice stays on that device. Animations stop when the device asks for reduced motion.
- App icons live in `web/icons/` (see `CREDITS.txt` there). Set `logo:` on a service to use one, and `logo_plate: dark` for a white logo; without a logo the tile shows the `monogram` letters. The build copies only the icons of the cards it publishes.
- Fonts are self-hosted in `web/fonts/` (Archivo 600/700/800, Atkinson Hyperlegible 400/700, JetBrains Mono 400; Latin subset, SIL OFL), declared with `@font-face` at the top of `style.css`. The build copies them, with their licenses, into both sites. A weight not listed there is faked by the browser: add its file and face first (see `web/fonts/CREDITS.txt`).

## Not done
- Status file from the health check (Phase 2). Every card reads "Can't check" until then.
- Card ids in `catalogue.yaml` must match the `cards` tags in the checker's private inventory.
- The admin page has no password of its own yet and is not part of the deploy. Do not serve it without one.
- `TICKETMASTER_KEY` and `NASA_API_KEY` are not set yet (see GitHub Pages above).

### Features, benefits and screenshots

Each entry in `content/apps.yaml` can carry `features` (title and text, five or six), `benefits` (short lines) and
`screenshots`. All of it is original copy in plain words, written from the project's public description. Do not paste
text from the project's own site.

Screenshots are optional. Put each PNG or JPEG in `web/screens/` and add `{file, alt, caption}` to the app's
`screenshots` list. The build fails if a listed file is missing. Use pictures from a demo or test account only.
A screenshot of our own server can show names, titles or photos, so check it first and keep it free of personal details.

## Installable page (PWA)

The site can be installed from the browser (Android: the install prompt; iPhone: Share, then Add to Home Screen).

- `manifest.json` is written by `build.py` (`MANIFEST`). Icons are the PNGs in `web/pwa/`, rendered by `ops/make_icons.py`
  (needs Pillow and the Archivo Black font; run it only when the logo changes, then commit the PNGs).
- `web/sw.js` is the offline worker, `web/pwa.js` registers it. The build fills in a content hash and the list of shipped files.
  Each release gets its own cache (`home-<hash>`); the previous one is deleted when the new worker activates.
- Pages and assets are network-first (4 s wait), then the cache, so a new release shows up on the next visit.
- Anything under `status/` goes straight to the network and is never stored. Offline, every card reads "Can't check".
- No Caddy change is needed: the whole site already sends `Cache-Control: no-cache`, which also covers `sw.js`, and the
  CSP (`default-src 'self'`) allows the manifest and the worker.
- The services themselves still need home Wi-Fi or Tailscale. Installing the page changes nothing about access.
