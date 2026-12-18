# JRF Lab Home: project summary

A family start page in the spirit of the classic Yahoo! homepage. It has one search box, a launcher for the apps the household runs on its home lab, and a "Today" dashboard of weather, news and local information.

- **Live:** https://home.jrflab.dev/
- **Repository:** https://github.com/learningtofail/jrflab-home (public)
- **Design system:** "JRF Lab Home design system" artifact on claude.ai (private)
- **State:** v1, live since 2026-12-18

## What the page shows

1. **Hero:** a greeting with the date, and one search box. It looks through the household's apps first, then the web.
2. **Apps:** a launcher grouped by category, using each app's real icon, plus a status dot and a Help tile. Only cards marked `published: true` appear. Today those are Seerr and Immich.
3. **Today:**
   - weather for Mississauga and Montréal, with drawn SVG art
   - upcoming holidays
   - the moon phase
   - the ISS position
   - a dinner idea
   - a pet photo
   - rocket launches
   - local events
   - NASA's picture of the day
   - news in four tabs: Montréal, Toronto and area, World, and Science and space
4. **How to connect** cards, and **What changed** (from `content/changelog.yaml`).

Light theme by default. Each reader can switch to dark, and the choice stays on that device. Readers without JavaScript get a plain list of links.

## How it is built

| Part | What it does |
|---|---|
| `content/*.yaml` | The content: the app catalogue, per-app page detail (`apps.yaml`), help text, changelog and feed sources |
| `build.py` | Python, with PyYAML as the only dependency. It writes `dist/home`: an HTML page with the content embedded as JSON, plus CSS, JS, icons and fonts. The build fails if internal host names or private IP addresses would leak into the page |
| `web/js/*.js` | Plain ES modules, no framework and no bundler. They draw the launcher, search, status, Today tiles and weather art in the browser |
| `web/style.css` | All styles, built on design tokens (CSS custom properties) that match the design system |
| `web/icons/`, `web/fonts/` | App icons, and the self-hosted fonts (Archivo, Atkinson Hyperlegible and JetBrains Mono, under the SIL OFL), with credits |
| `feeds/fetch_feeds.py` | Fetches every Today source and writes `status/feed.json`, plus images in `status/media/`. Each source has its own cache time (`ttl_minutes`) and hide-after age (`max_age_minutes`) |
| `preview.py` | A local preview with made-up status and feed data, at http://127.0.0.1:8780/ |
| `tests/` | 47 unittest tests: the build, the leak check, the feeds and the preview |

**Security:** the Content Security Policy (CSP) is `default-src 'self'`, set in a `<meta>` tag because GitHub Pages can't send headers. The browser never calls outside services. The fetcher downloads everything, images included, ahead of time.

## Hosting and publishing

- **GitHub Pages:** the workflow `.github/workflows/pages.yml` runs:
  - on every push to `main`
  - every 30 minutes, to refresh the feeds
  - by hand, from the Actions tab
- **Each run:**
  - runs the tests and builds the page
  - restores the feed cache and fetches the feeds
  - publishes `dist/home`
- **Actions:** all on their Node 24 releases (checkout v7, setup-python v7, cache v6, configure-pages v6, upload-pages-artifact v5.0.0, deploy-pages v5).
- **Domain:**
  - Cloudflare has a CNAME `home` → `learningtofail.github.io`, set to DNS only (not proxied).
  - GitHub's custom domain setting is `home.jrflab.dev`, with HTTPS enforced and a Let's Encrypt certificate that renews automatically.
  - `jrflab.dev` is a verified domain on the GitHub account. Keep its `_github-pages-challenge` TXT record in Cloudflare.
- **Publishing:** pushing to `main` publishes to the public page right away.

## Kept off GitHub

The repository is public, so `.gitignore` keeps these on this computer only:
- `content/admin.yaml`, the admin page. It has no password of its own, so don't serve it.
- `deploy/` and `DEPLOY.md`, the old home-server deploy files.

Internal host names, addresses and ports must stay out of committed files. The build's leak check catches most of them.

## Open items

- **Feed keys:** add `TICKETMASTER_KEY` (events) and `NASA_API_KEY` (picture of the day) under the repository's Settings → Secrets and variables → Actions. Until then the events tile is hidden, and the picture of the day often fails on NASA's shared demo key.
- **Live status:** every app reads "Can't check" until a health check publishes `status/public.json` (Phase 2).
- **Unpublished cards:** Jellyfin, Navidrome, Audiobookshelf, Kavita, Miniflux, Karakeep and Cloud are hidden until each is tested and set to `published: true`.
- **Feed check:** some feed URLs were written from memory. Run `python feeds/fetch_feeds.py --check` and fix any that report FAIL.
- **upload-pages-artifact:** move to `@v5` once v5.0.1 is two weeks old (after 2026-12-31).

## Everyday commands

```powershell
pip install -r requirements.txt
```

```powershell
python -m unittest discover -s tests
```

```powershell
python preview.py
```

```powershell
python feeds/fetch_feeds.py --check
```
