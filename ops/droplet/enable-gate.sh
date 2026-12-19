#!/bin/sh
# enable-gate: put a family sign-in page in front of the home page. Safe to run again.
# Run on the droplet, from a checkout of this repository, after install-push.sh:
#   sudo sh ops/droplet/enable-gate.sh              turn the sign-in on (asks for the password if none is set yet)
#   sudo sh ops/droplet/enable-gate.sh --password   change the password only (everyone is signed out)
#   sudo sh ops/droplet/enable-gate.sh --off        turn the sign-in off
# People type one shared password on a normal page of the site, not in a browser popup. The password is typed here,
# on the terminal, hidden. Only a salted hash is stored (/etc/dvara-push/gate-password), never in the repository,
# a page, the Caddyfile or a chat. The Caddyfile is backed up first, validated, and restored if Caddy refuses it.
# Left open on purpose: the sign-in page and what it needs to draw, manifest.json, sw.js, pwa/ (a browser fetches them
# without a session, and the page could not be installed otherwise), and the alerts calls that have their own code.
set -eu
MODE=on
case "${1:-}" in
  "") ;;
  --password) MODE=password ;;
  --off) MODE=off ;;
  *) echo "unknown argument: $1" >&2; exit 2 ;;
esac
[ "$(id -u)" -eq 0 ] || { echo "run as root (sudo)" >&2; exit 2; }
KUMA=/opt/kuma
CONF=/etc/dvara-push
command -v home-push >/dev/null 2>&1 && grep -q set-password /usr/local/bin/home-push \
  || { echo "home-push is missing or old: run  sudo sh ops/droplet/install-push.sh  first" >&2; exit 1; }

if [ "$MODE" = password ] || { [ "$MODE" = on ] && [ ! -s "$CONF/gate-password" ]; }; then
  home-push set-password
fi
[ "$MODE" = password ] && { echo "Done. Sign in again with the new password."; exit 0; }
[ "$MODE" = on ] && [ ! -s "$CONF/gate-password" ] && { echo "no password was set; nothing changed" >&2; exit 1; }

cd "$KUMA"
grep -q '^home\.jrflab\.dev {' Caddyfile || { echo "no home.jrflab.dev block in $KUMA/Caddyfile" >&2; exit 1; }
backup="Caddyfile.bak-$(date -u +%Y%m%d-%H%M%S)"
cp Caddyfile "$backup"

python3 - "$KUMA/Caddyfile" "$MODE" <<'PY'
import re, sys
path, mode = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()
start = re.search(r"^home\.jrflab\.dev \{\n", text, re.M)
if not start:
    sys.exit("no home.jrflab.dev block")
end = text.find("\n}\n", start.end())
stop = end + 1 if end >= 0 else len(text)
block, tail = text[start.end():stop], text[stop:]
# drop an earlier sign-in block, and the older popup-password block if it is still there
block = re.sub(r"\t# Family sign-in \(enable-gate\.sh\)\n.*?\t# end family sign-in\n", "", block, flags=re.S)
block = re.sub(r"\t# Family password \(enable-gate\.sh\)\n\t@gated [^\n]*\n\t(?:basic_auth|basicauth) @gated \{\n[^\n]*\n\t\}\n", "", block)
if mode == "on":
    gate = ("\t# Family sign-in (enable-gate.sh)\n"
            "\t@gated not path /login.html /js/login.js /js/pow-core.js /js/pow-worker.js /style.css /theme.js /fonts/* /manifest.json /sw.js /pwa/* /auth/*"
            " /push/key /push/subscribe /push/prefs /push/update /push/test /push/unsubscribe\n"
            "\tforward_auth @gated unix//srv/home/run/push.sock {\n\t\turi /auth/check\n\t}\n"
            "\thandle /auth/* {\n\t\theader Cache-Control \"no-store\"\n\t\treverse_proxy unix//srv/home/run/push.sock\n\t}\n"
            "\t# end family sign-in\n")
    anchor = block.find("\t# Status and feed files")
    if anchor < 0:
        anchor = block.find("\thandle_path /status/*")
    if anchor < 0:
        sys.exit("cannot find where to put the sign-in; add it by hand")
    block = block[:anchor] + gate + block[anchor:]
open(path, "w", encoding="utf-8").write(text[:start.end()] + block + tail)
PY
if ! docker compose exec -T caddy caddy validate --config /etc/caddy/Caddyfile >/dev/null 2>&1; then
  cat "$backup" > Caddyfile
  echo "Caddy rejected the change; the Caddyfile was restored from $backup" >&2
  exit 1
fi
docker compose restart caddy >/dev/null
sleep 2
echo "backup: $KUMA/$backup"
if [ "$MODE" = on ]; then
  echo "check (the first should redirect to the sign-in page, the others should be 200):"
  curl -s -o /dev/null -H 'Accept: text/html' -w '  home page without signing in: %{http_code} -> %{redirect_url}\n' https://home.jrflab.dev/
  curl -s -o /dev/null -w '  sign-in page: %{http_code}\n' https://home.jrflab.dev/login.html
  curl -s -o /dev/null -w '  manifest: %{http_code}\n' https://home.jrflab.dev/manifest.json
  curl -s -o /dev/null -w '  status without signing in (should be 401): %{http_code}\n' https://home.jrflab.dev/status/public.json
  echo "Open the home page on a phone: it should show the Family sign-in page."
else
  curl -s -o /dev/null -w 'home page without signing in: %{http_code} (200 means the sign-in is off)\n' https://home.jrflab.dev/
fi
