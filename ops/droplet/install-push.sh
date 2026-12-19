#!/bin/sh
# install-push: one-time setup of opt-in push alerts on the droplet. Safe to run again.
# Run on the droplet, from a checkout of this repository, after install.sh has run:
#   sudo sh ops/droplet/install-push.sh              set up (prints the alert code once, only the first time)
#   sudo sh ops/droplet/install-push.sh --new-code   replace the alert code (existing devices keep working)
# It never edits the Caddyfile in place: the block is inserted into a copy, validated, and the old file is restored on failure.
set -eu
VERSION="2026-12-18_1730"
NEW_CODE=0
case "${1:-}" in
  "") ;;
  --new-code) NEW_CODE=1 ;;
  *) echo "unknown argument: $1" >&2; exit 2 ;;
esac
[ "$(id -u)" -eq 0 ] || { echo "run as root (sudo)" >&2; exit 2; }
HERE=$(cd "$(dirname "$0")" && pwd)
KUMA=/opt/kuma
CONF=/etc/dvara-push
[ -L /srv/home/site/current ] || { echo "run install.sh first (no release at /srv/home/site/current)" >&2; exit 1; }
echo "install-push $VERSION"

echo "--- packages and user"
apt-get install -y python3-cryptography >/dev/null
id dvara-push >/dev/null 2>&1 || adduser --system --group --home /var/lib/dvara-push --shell /usr/sbin/nologin dvara-push
install -d -o root -g dvara-push -m 750 "$CONF"
install -d -o dvara-push -g dvara-push -m 700 /var/lib/dvara-push
install -d -o dvara-push -g dvara-push -m 755 /srv/home/run

echo "--- program and units"
install -m 755 "$HERE/home_push.py" /usr/local/bin/home-push
install -m 644 "$HERE/dvara-push.service" "$HERE/dvara-push-notify.service" "$HERE/dvara-push-notify.timer" /etc/systemd/system/
systemctl daemon-reload

echo "--- keys and code"
/usr/local/bin/home-push genkey
chown root:dvara-push "$CONF/vapid-private.pem"; chmod 640 "$CONF/vapid-private.pem"
if [ ! -s "$CONF/code" ] || [ "$NEW_CODE" -eq 1 ]; then
  CODE=$(python3 -c 'import secrets; a="abcdefghjkmnpqrstuvwxyz23456789"; print("-".join("".join(secrets.choice(a) for _ in range(4)) for _ in range(3)))')
  printf '%s\n' "$CODE" > "$CONF/code"
  chown root:dvara-push "$CONF/code"; chmod 640 "$CONF/code"
  echo
  echo "ALERT CODE (shown once; give it to people who should get alerts; read it again with: sudo cat $CONF/code)"
  echo "  $CODE"
  echo
fi

echo "--- Caddy"
cd "$KUMA"
if grep -q 'push.sock' Caddyfile; then
  echo "Caddyfile already routes /push/*"
else
  backup="Caddyfile.bak-$(date -u +%Y%m%d-%H%M%S)"
  cp Caddyfile "$backup"
  python3 - "$KUMA/Caddyfile" <<'PY'
import re, sys
path = sys.argv[1]
text = open(path, encoding="utf-8").read()
block = "\t# Opt-in alerts API (home-push, unix socket inside the read-only /srv/home mount).\n\thandle /push/* {\n\t\theader Cache-Control \"no-store\"\n\t\treverse_proxy unix//srv/home/run/push.sock\n\t}\n"
start = re.search(r"^home\.jrflab\.dev \{\n", text, re.M)
if not start:
    sys.exit("no home.jrflab.dev block found; add the /push block by hand (see ops/droplet/Caddyfile.home)")
generic = text.find("\n\thandle {\n", start.end())
if generic < 0:
    sys.exit("no generic handle block in the home block; add the /push block by hand")
text = text[:generic + 1] + block + text[generic + 1:]
open(path, "w", encoding="utf-8").write(text)
PY
  if [ $? -ne 0 ]; then cat "$backup" > Caddyfile; exit 1; fi
  if docker compose exec -T caddy caddy validate --config /etc/caddy/Caddyfile >/dev/null 2>&1; then
    echo "Caddyfile updated (backup: $KUMA/$backup)"
  else
    cat "$backup" > Caddyfile
    echo "Caddy rejected the new block; the Caddyfile was restored from $backup" >&2
    exit 1
  fi
fi

echo "--- start"
systemctl enable --now dvara-push.service dvara-push-notify.timer
systemctl restart dvara-push.service
docker compose restart caddy
sleep 3
systemctl --no-pager --lines=3 status dvara-push.service || true
echo "--- check"
curl -s https://home.jrflab.dev/push/key | head -c 120; echo
echo "After you turn alerts on from your own phone, mark it as the admin's: sudo home-push list, then sudo home-push admin ID (it then also gets Tell the admin messages)."
echo "A line with a long \"key\" value above means alerts are ready. Next, open https://home.jrflab.dev/alerts.html on a phone."
