#!/bin/sh
# preflight: read-only checks before installing the family page on the droplet (Phase 0). Changes nothing.
# Run on the droplet:  sudo sh preflight.sh
VERSION="2026-12-18_1415"
echo "preflight $VERSION"
ok()   { echo "OK    $*"; }
warn() { echo "WARN  $*"; }

echo "--- memory and disk"
free -m | sed -n '1,2p'
avail=$(free -m | awk '/^Mem:/ {print $7}')
[ "${avail:-0}" -ge 300 ] && ok "available memory ${avail} MB (need 300)" || warn "available memory ${avail:-?} MB is under 300"
df -h / | sed -n '1,2p'
free_gb=$(df -BG --output=avail / | tail -1 | tr -dc 0-9)
[ "${free_gb:-0}" -ge 5 ] && ok "free disk ${free_gb} GB (need 5)" || warn "free disk ${free_gb:-?} GB is under 5"

echo "--- unattended upgrades"
if systemctl is-enabled apt-daily-upgrade.timer >/dev/null 2>&1 && dpkg -s unattended-upgrades >/dev/null 2>&1; then
  ok "unattended-upgrades installed and apt-daily-upgrade.timer enabled"
  apt-config dump 2>/dev/null | grep -i 'APT::Periodic::Unattended-Upgrade' || warn "no APT::Periodic::Unattended-Upgrade setting found"
else
  warn "unattended-upgrades is not installed or its timer is off"
fi

echo "--- firewall on this host"
ufw status 2>/dev/null | sed -n '1,12p' || warn "ufw not readable"
echo "NOTE  the DigitalOcean cloud firewall cannot be read from inside the droplet: check it in the control panel (only 22, 80, 443 inbound)"

echo "--- ssh"
sshd -T 2>/dev/null | grep -iE '^(allowusers|permitrootlogin|passwordauthentication) ' || warn "sshd -T not readable"

echo "--- tools"
for tool in git python3 flock docker; do command -v "$tool" >/dev/null 2>&1 && ok "$tool present" || warn "$tool missing"; done
python3 -c 'import yaml' 2>/dev/null && ok "python3-yaml present" || warn "python3-yaml missing (install.sh installs it)"
python3 --version

echo "--- Kuma and Caddy"
[ -f /opt/kuma/docker-compose.yml ] && ok "/opt/kuma/docker-compose.yml found" || warn "/opt/kuma/docker-compose.yml not found"
[ -f /opt/kuma/Caddyfile ] && ok "/opt/kuma/Caddyfile found" || warn "/opt/kuma/Caddyfile not found"
(cd /opt/kuma 2>/dev/null && docker compose ps 2>/dev/null) || warn "docker compose ps failed"
ss -ltn 2>/dev/null | awk '$4 ~ /:(80|443)$/ {print "listening: " $4}'

echo "--- Kuma backup"
[ -d /opt/kuma/kuma-data ] && du -sh /opt/kuma/kuma-data || warn "no /opt/kuma/kuma-data"
echo "NOTE  back this folder up before continuing (droplet backups, or a copy off the droplet)"

echo "--- names"
for name in home-next.jrflab.dev home.jrflab.dev watch.jrflab.dev; do
  printf '%s -> ' "$name"; getent hosts "$name" | awk '{print $1}' | head -1 || true; echo
done
echo "this droplet's public address: $(curl -fsS -m 5 https://api.ipify.org 2>/dev/null || echo unknown)"
