#!/bin/sh
# Run as root on the LAN host that will push the media summary. Installs the script, a root-only settings file
# template and a systemd timer (every 2 minutes). It never asks for or prints a key: edit the settings file yourself.
set -eu
[ "$(id -u)" = 0 ] || { echo "run with sudo" >&2; exit 1; }
here=$(cd "$(dirname "$0")" && pwd)
install -m 755 "$here/arr_status.py" /usr/local/bin/home-arr-status
if [ ! -e /etc/home-arr.env ]; then
  umask 077
  cat > /etc/home-arr.env <<'ENV'
# Fill in the ones you use. Leave a pair out to skip that app. Keep this file root-only.
#ARR_SONARR_URL=
#ARR_SONARR_KEY=
#ARR_RADARR_URL=
#ARR_RADARR_KEY=
#ARR_LIDARR_URL=
#ARR_LIDARR_KEY=
# Same key and droplet the health checker uses; the last word must be: arr
#ARR_PUSH_CMD=ssh -o BatchMode=yes -i /path/to/the/status/push/key homestatus@DROPLET arr
ENV
  chmod 600 /etc/home-arr.env
  echo "Created /etc/home-arr.env. Edit it with sudo, then run: sudo systemctl enable --now home-arr.timer"
fi
cat > /etc/systemd/system/home-arr.service <<'UNIT'
[Unit]
Description=Push the media download summary to the home page
[Service]
Type=oneshot
EnvironmentFile=/etc/home-arr.env
ExecStart=/usr/local/bin/home-arr-status
UNIT
cat > /etc/systemd/system/home-arr.timer <<'UNIT'
[Unit]
Description=Media summary every 2 minutes
[Timer]
OnBootSec=1min
OnUnitActiveSec=2min
[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
echo "Test without pushing: sudo sh -c 'set -a; . /etc/home-arr.env; /usr/local/bin/home-arr-status --print' | head -c 600"
