#!/bin/sh
# install: one-time setup of the family page on the droplet. Safe to run again.
# Run on the droplet, from a checkout of this repository:
#   sudo sh install.sh                       stage at home-next.jrflab.dev
#   sudo sh install.sh --name home.jrflab.dev    cutover name, after the staging tests pass
#   sudo sh install.sh --push-key 'ssh-ed25519 AAAA... home-status-push'    also install the checker's push key
# It never edits a file in place: the Caddyfile only gets a block appended, after a backup, and is restored if Caddy rejects it.
set -eu
VERSION="2026-12-18_1415"
NAME="home-next.jrflab.dev"
PUSH_KEY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --name) NAME="$2"; shift 2 ;;
    --push-key) PUSH_KEY="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[ "$(id -u)" -eq 0 ] || { echo "run as root (sudo)" >&2; exit 2; }
case "$NAME" in *[!a-z0-9.-]*|"") echo "bad --name" >&2; exit 2 ;; esac
if [ -n "$PUSH_KEY" ]; then
  case "$PUSH_KEY" in
    "ssh-ed25519 "*) ;;
    *) echo "--push-key must be one ssh-ed25519 public key line" >&2; exit 2 ;;
  esac
  case "$PUSH_KEY" in *'"'*|*"'"*|*'\'*) echo "--push-key has quotes or backslashes" >&2; exit 2 ;; esac
  [ "$(printf '%s\n' "$PUSH_KEY" | wc -l)" -eq 1 ] || { echo "--push-key must be one line" >&2; exit 2; }
fi
HERE=$(cd "$(dirname "$0")" && pwd)
KUMA=/opt/kuma
echo "install $VERSION for $NAME"

echo "--- packages and users"
apt-get install -y git python3-yaml >/dev/null
id dvara >/dev/null 2>&1 || adduser --system --group --home /opt/dvara --shell /usr/sbin/nologin dvara
id homestatus >/dev/null 2>&1 || adduser --system --group --home /var/lib/homestatus --shell /bin/sh homestatus
usermod -aG dvara homestatus

echo "--- folders and repository"
install -d -o dvara -g dvara -m 755 /srv/home /srv/home/site
install -d -o dvara -g dvara -m 2775 /srv/home/status
[ -d /opt/dvara/repo/.git ] || sudo -u dvara git clone https://github.com/learningtofail/jrflab-home /opt/dvara/repo

echo "--- scripts and units (copies, so a git pull never changes a running script)"
install -m 755 "$HERE/dvara-build.sh" /usr/local/bin/dvara-build
install -m 755 "$HERE/home_status_write.py" /usr/local/bin/home-status-write
install -m 644 "$HERE/dvara-build.service" "$HERE/dvara-build.timer" /etc/systemd/system/
[ -e /etc/dvara-feeds.env ] || install -m 600 /dev/null /etc/dvara-feeds.env
systemctl daemon-reload

if [ -n "$PUSH_KEY" ]; then
  echo "--- push key"
  install -d -o homestatus -g homestatus -m 700 /var/lib/homestatus/.ssh
  printf 'restrict,command="/usr/local/bin/home-status-write" %s\n' "$PUSH_KEY" > /var/lib/homestatus/.ssh/authorized_keys
  chown homestatus:homestatus /var/lib/homestatus/.ssh/authorized_keys
  chmod 600 /var/lib/homestatus/.ssh/authorized_keys
  sshd -T 2>/dev/null | grep -i '^allowusers ' && echo "NOTE  sshd has an AllowUsers list: add homestatus to it"
fi

echo "--- first build"
systemctl start dvara-build.service
journalctl -u dvara-build.service -n 12 --no-pager
[ -L /srv/home/site/current ] || { echo "the first build did not produce a release; stopping before Caddy is touched" >&2; exit 1; }
systemctl enable --now dvara-build.timer

echo "--- Caddy"
cd "$KUMA"
if [ ! -f docker-compose.override.yml ]; then
  printf 'services:\n  caddy:\n    volumes:\n      - /srv/home:/srv/home:ro\n' > docker-compose.override.yml
elif ! grep -q '/srv/home' docker-compose.override.yml; then
  echo "docker-compose.override.yml exists without the /srv/home mount: add '- /srv/home:/srv/home:ro' under caddy volumes by hand, then run this again" >&2
  exit 1
fi
docker compose up -d
if grep -q "^$NAME {" Caddyfile; then
  echo "Caddyfile already has a block for $NAME"
else
  backup="Caddyfile.bak-$(date -u +%Y%m%d-%H%M%S)"
  cp Caddyfile "$backup"
  { echo; sed -n '/^home\.jrflab\.dev {/,$p' "$HERE/Caddyfile.home" | sed "s/^home\.jrflab\.dev {/$NAME {/"; } >> Caddyfile
  if docker compose exec -T caddy caddy validate --config /etc/caddy/Caddyfile >/dev/null 2>&1; then
    docker compose restart caddy
    echo "Caddy now serves $NAME (backup: $KUMA/$backup)"
  else
    cat "$backup" > Caddyfile
    echo "Caddy rejected the new block; the Caddyfile was restored from $backup" >&2
    exit 1
  fi
fi
echo "--- done"
echo "Next: add a DNS-only A record for $NAME to this droplet in Cloudflare, then:  curl -sI https://$NAME | head -20"
