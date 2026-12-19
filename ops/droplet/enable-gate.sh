#!/bin/sh
# enable-gate: put one shared family password in front of the home page. Safe to run again.
# Run on the droplet, from a checkout of this repository:
#   sudo sh ops/droplet/enable-gate.sh          set (or change) the password; you type it here, twice, hidden
#   sudo sh ops/droplet/enable-gate.sh --off    remove the password
# The password never goes in the repository, a page, or a chat. Only its hash goes in the Caddyfile.
# Left open on purpose: manifest.json, sw.js and pwa/ (a browser fetches them without the password, and the page could
# not be installed otherwise) and the alerts API except "Tell the admin" (those have their own code or rate limits).
set -eu
MODE=on
case "${1:-}" in
  "") ;;
  --off) MODE=off ;;
  *) echo "unknown argument: $1" >&2; exit 2 ;;
esac
[ "$(id -u)" -eq 0 ] || { echo "run as root (sudo)" >&2; exit 2; }
KUMA=/opt/kuma
cd "$KUMA"
grep -q '^home\.jrflab\.dev {' Caddyfile || { echo "no home.jrflab.dev block in $KUMA/Caddyfile" >&2; exit 1; }
backup="Caddyfile.bak-$(date -u +%Y%m%d-%H%M%S)"
cp Caddyfile "$backup"

HASH=""
if [ "$MODE" = on ]; then
  trap 'stty echo 2>/dev/null || true' EXIT
  printf 'New family password (at least 10 characters, typing is hidden): '
  stty -echo; read -r PW1; stty echo; echo
  printf 'Type it again: '
  stty -echo; read -r PW2; stty echo; echo
  [ "$PW1" = "$PW2" ] || { echo "the two did not match; nothing changed" >&2; exit 1; }
  [ "${#PW1}" -ge 10 ] || { echo "too short (need at least 10 characters); nothing changed" >&2; exit 1; }
  HASH=$(docker compose exec -T caddy caddy hash-password --plaintext "$PW1")
  PW1=""; PW2=""
  case "$HASH" in '$2'*) ;; *) echo "could not make a hash; nothing changed" >&2; exit 1 ;; esac
fi

write_gate() {
  HASH="$HASH" DIRECTIVE="$1" python3 - "$KUMA/Caddyfile" "$MODE" <<'PY'
import os, re, sys
path, mode = sys.argv[1], sys.argv[2]
text = open(path, encoding="utf-8").read()
start = re.search(r"^home\.jrflab\.dev \{\n", text, re.M)
if not start:
    sys.exit("no home.jrflab.dev block")
end = text.find("\n}\n", start.end())
stop = end + 1 if end >= 0 else len(text)
block, tail = text[start.end():stop], text[stop:]
# drop any earlier gate
block = re.sub(r"\t# Family password \(enable-gate\.sh\)\n\t@gated [^\n]*\n\t(?:basic_auth|basicauth) @gated \{\n[^\n]*\n\t\}\n", "", block)
if mode == "on":
    gate = ("\t# Family password (enable-gate.sh)\n"
            "\t@gated not path /manifest.json /sw.js /pwa/* /push/key /push/subscribe /push/prefs /push/update /push/test /push/unsubscribe\n"
            f"\t{os.environ['DIRECTIVE']} @gated {{\n\t\tfamily {os.environ['HASH']}\n\t}}\n")
    anchor = block.find("\t# Status and feed files")
    if anchor < 0:
        anchor = block.find("\thandle_path /status/*")
    if anchor < 0:
        sys.exit("cannot find where to put the gate; add it by hand")
    block = block[:anchor] + gate + block[anchor:]
open(path, "w", encoding="utf-8").write(text[:start.end()] + block + tail)
PY
}

apply() {
  write_gate "$1"
  docker compose exec -T caddy caddy validate --config /etc/caddy/Caddyfile >/dev/null 2>&1
}

if [ "$MODE" = off ]; then
  write_gate ""
  docker compose exec -T caddy caddy validate --config /etc/caddy/Caddyfile >/dev/null 2>&1 || { cat "$backup" > Caddyfile; echo "Caddy rejected the change; restored $backup" >&2; exit 1; }
else
  if ! apply basic_auth; then
    cat "$backup" > Caddyfile
    if ! apply basicauth; then
      cat "$backup" > Caddyfile
      echo "Caddy rejected the gate; the Caddyfile was restored from $backup" >&2
      exit 1
    fi
  fi
fi
docker compose restart caddy >/dev/null
HASH=""
sleep 2
echo "backup: $KUMA/$backup"
if [ "$MODE" = on ]; then
  echo "check (should print 401, then 200):"
  curl -s -o /dev/null -w '  page without password: %{http_code}\n' https://home.jrflab.dev/
  curl -s -o /dev/null -w '  manifest without password: %{http_code}\n' https://home.jrflab.dev/manifest.json
  echo "Open the page on a phone and sign in with user name  family  and the password you typed."
else
  curl -s -o /dev/null -w 'page without password: %{http_code} (200 means the gate is off)\n' https://home.jrflab.dev/
fi
