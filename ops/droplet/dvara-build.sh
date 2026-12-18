#!/bin/sh
# dvara-build: pull the family page repository, test, build, publish a release, refresh the feeds.
# Installed as /usr/local/bin/dvara-build and run by dvara-build.timer. Safe to run by hand.
# A failed test or build leaves the live release untouched. A failed feed fetch keeps the previous feed.json.
set -eu
VERSION="2026-12-18_1520"
REPO="${DVARA_REPO:-/opt/dvara/repo}"
SITE="${DVARA_SITE:-/srv/home/site}"
STATUS="${DVARA_STATUS:-/srv/home/status}"
KEEP=5

echo "dvara-build $VERSION"
mkdir -p "$SITE/releases" "$STATUS"
exec 9>"$SITE/.build.lock"
flock -n 9 || { echo "another build is running"; exit 0; }
rm -rf "$SITE"/releases/.work-*

cd "$REPO"
fetched=no
for try in 1 2 3 4; do   # GitHub sometimes refuses a connection for a minute; the live release must not suffer for it
  if git fetch --quiet origin main; then fetched=yes; break; fi
  sleep "${DVARA_RETRY_WAIT:-20}"
done
if [ "$fetched" = no ]; then
  echo "cannot reach GitHub; keeping the current release and refreshing feeds only"
  head=none
  stamp=none
else
  git merge --ff-only --quiet FETCH_HEAD
  head=$(git rev-parse HEAD)
  stamp="$head $(date -u +%F)"   # the date is in the stamp because the changelog window moves daily
fi

if [ "$fetched" = no ]; then
  :
elif [ ! -e "$SITE/current" ] || [ "$(cat "$SITE/.built" 2>/dev/null || true)" != "$stamp" ]; then
  python3 -m unittest discover -s tests
  release=$(date -u +%Y%m%d-%H%M%S)
  work="$SITE/releases/.work-$release"
  python3 build.py --out "$work"
  mv "$work/home" "$SITE/releases/$release"
  mv "$work/status-map.json" "$SITE/status-map.json"   # beside the site, never inside it
  rm -rf "$work"
  ln -sfn "releases/$release" "$SITE/current.new"      # relative, so it also resolves inside the Caddy container
  mv -T "$SITE/current.new" "$SITE/current"
  printf '%s\n' "$stamp" > "$SITE/.built"
  ls -1dt "$SITE"/releases/[0-9]* | tail -n +$((KEEP + 1)) | xargs -r rm -rf
  echo "live: $release ($head)"
else
  echo "page is up to date ($head)"
fi

python3 feeds/fetch_feeds.py --out "$STATUS" || echo "feeds failed; the previous feed.json stays"
