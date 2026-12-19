# Hosting the family page on the droplet

The droplet's Caddy serves `home.jrflab.dev`. A timer on the droplet builds the page from this repository. The health checker pushes `public.json` to the droplet. Nothing here names an internal machine: keep it that way, because the repository is public.

| File | Installed as | What it does |
|---|---|---|
| `dvara-build.sh` | `/usr/local/bin/dvara-build` | Pulls `main`, runs the tests, builds a release, flips the `current` link, refreshes the feeds. A failed test or build leaves the live release alone |
| `dvara-build.service`, `.timer` | `/etc/systemd/system/` | Runs the script every 15 minutes as user `dvara`, memory capped at 400 MB |
| `home_status_write.py` | `/usr/local/bin/home-status-write` | The only thing the push key can run. Checks `public.json` against an allowlist and replaces it atomically |
| `preflight.sh`, `install.sh` | run from the checkout | Read-only checks, then the whole one-time setup |
| `Caddyfile.home` | block in the droplet's Caddyfile | Serves the page and `/status/*` with security headers |

Layout on the droplet: `/srv/home/site/releases/<time>` (last 5), `/srv/home/site/current` (link), `/srv/home/status/` (`public.json` from the checker, `feed.json` and `media/` from the feed fetcher), `/srv/home/site/status-map.json` (card id to `published`; read by the status writer, never served).

## Quick path (on the droplet)

    sudo apt-get install -y git
    git clone https://github.com/learningtofail/jrflab-home /tmp/jrflab-home && cd /tmp/jrflab-home/ops/droplet
    sudo sh preflight.sh                                   # read-only checks; fix any WARN first
    sudo sh install.sh --push-key 'ssh-ed25519 AAAA... home-status-push'

`install.sh` does everything in the sections below, in order, and is safe to run again. It stages at `home-next.jrflab.dev`; after the staging tests pass, run it once more with `--name home.jrflab.dev` for the cutover. It appends a block to the Caddyfile after a backup, and restores the backup if Caddy rejects it. The sections below are the same steps by hand.

## One-time setup (on the droplet)

    sudo apt-get install -y git python3-yaml
    sudo adduser --system --group --home /opt/dvara --shell /usr/sbin/nologin dvara
    sudo adduser --system --group --home /var/lib/homestatus --shell /bin/sh homestatus
    sudo usermod -aG dvara homestatus
    sudo install -d -o dvara -g dvara -m 755 /srv/home /srv/home/site
    sudo install -d -o dvara -g dvara -m 2775 /srv/home/status
    sudo -u dvara git clone https://github.com/learningtofail/jrflab-home /opt/dvara/repo

`homestatus` needs a real shell only because sshd runs a forced command through it; the key restrictions below are what keep it harmless. If `sudo sshd -T | grep -i allowusers` shows a list, add `homestatus`.

    cd /opt/dvara/repo/ops/droplet
    sudo install -m 755 dvara-build.sh /usr/local/bin/dvara-build
    sudo install -m 755 home_status_write.py /usr/local/bin/home-status-write
    sudo install -m 644 dvara-build.service dvara-build.timer /etc/systemd/system/
    sudo install -m 600 /dev/null /etc/dvara-feeds.env     # then add TICKETMASTER_KEY=... and NASA_API_KEY=... with an editor
    sudo systemctl daemon-reload
    sudo systemctl start dvara-build.service               # first build by hand
    journalctl -u dvara-build.service -n 30 --no-pager
    sudo systemctl enable --now dvara-build.timer

Scripts are installed as copies on purpose: a `git pull` must never change a script while it runs. After changing one in the repository, run its `install` line again.

## Caddy

In `/opt/kuma/docker-compose.yml`, add this under the `caddy` service's `volumes`:

    - /srv/home:/srv/home:ro

Paste `Caddyfile.home` into `/opt/kuma/Caddyfile` (tabs, not spaces), then:

    cd /opt/kuma
    sudo docker compose up -d
    sudo docker compose exec caddy caddy validate --config /etc/caddy/Caddyfile
    sudo docker compose restart caddy
    curl -sI https://home-next.jrflab.dev | head -20       # check the served headers, not just the file

Stage under `home-next.jrflab.dev` first: add a DNS-only A record for it in Cloudflare, and use that name in the block. Switch the block's name to `home.jrflab.dev` only at cutover. Never edit the Caddyfile with `sed -i` (a bind-mounted file can stay on its old copy); rewrite it with an editor, then check the served headers.

## Alerts (opt-in web push)

After `install.sh`, from the checkout on the droplet:

    cd /opt/dvara/repo && sudo -u dvara git pull
    sudo sh ops/droplet/install-push.sh

It installs `python3-cryptography`, a `dvara-push` user, the `home-push` program, a service for the API (unix socket `/srv/home/run/push.sock`) and a timer that checks for changes every minute. The first run prints the alert code once. Read it later with `sudo cat /etc/dvara-push/code`; replace it with `sudo sh ops/droplet/install-push.sh --new-code`. Devices already turned on keep working.

Day to day: `sudo home-push list` shows each device's name, statuses, services and quiet hours (never the push address); `sudo home-push remove ID` removes one. `journalctl -u dvara-push-notify -n 20` shows what the notifier did. Nobody gets alerts until they turn them on from the Alerts page on their own device, and the API refuses unknown codes (five wrong tries locks that address for ten minutes).

iPhone and iPad: alerts work only from the page added to the Home Screen (iOS 16.4 or later). If Apple rejects the signing contact, set `Environment=HOME_PUSH_SUBJECT=mailto:...` in `dvara-push.service` and `dvara-push-notify.service` to an alias address.

## Tell the admin (help messages)

`fix.html` ("Not working?") shows an app's live status and steps, then lets a person send a short message. It lands in `/var/lib/dvara-push/inbox.jsonl` (mode 600) and is pushed to devices marked as the admin's. After you turn alerts on from your own phone:

    sudo home-push list                # find your phone's ID (the line with your device name)
    sudo home-push admin ID            # mark it; `admin ID off` clears it
    sudo home-push inbox               # read the last 20 messages

Limits: 300 characters, 3 messages per address per hour, 30 per day in total. If no admin device is marked, the page says the message will be seen next time the admin checks (`home-push inbox`). There is no email fallback.

## Family sign-in

    sudo sh ops/droplet/enable-gate.sh              turn it on (asks for the password the first time)
    sudo sh ops/droplet/enable-gate.sh --password   change the password only (signs everyone out)
    sudo sh ops/droplet/enable-gate.sh --off        turn it off

People type one shared password into a normal form on the site (`login.html`), not a browser popup. The password is typed on the droplet terminal, hidden, and only a salted scrypt hash is stored (`/etc/dvara-push/gate-password`). The right password only opens a short second step, "Who is this?": the person types their first name and a name for the device (the page suggests one, such as Android phone). That step records the device in `/var/lib/dvara-push/devices.json` (name, device, date, never in a page or the repository), pushes "New device signed in" to the admin's devices, and then sets two cookies. `home_session` is the signed key (Secure, HttpOnly, SameSite=Lax) and carries the device id. `home_who` is a plain note of the name and device so the page can say who is signed in and fill the sign-in form again; it grants nothing. Both last 180 days and renew: each visit (once per browser session) asks `/auth/renew`, and a cookie that is at least a day old is replaced by a fresh 180-day one, so a device in regular use stays signed in and one unused for six months signs in again. A browser may cap cookie lifetime below this. The admin can list and cut off devices:

    sudo home-push devices            list name, device, date
    sudo home-push revoke ID          that device must sign in again

The name and device also personalize the page, in the browser only: the home greeting says "Good evening, Maria"; the Tell the admin form starts with the name filled in and tells the admin which device the message came from; the Get alerts page starts with the device name; and each app page puts the apps that run on the visitor's own device first (from `platforms:` in `content/apps.yaml`, matched to the browser's device type) with a "Works on your ..." tag.

The naming step is a record, not a check of identity: anyone with the password can type any name. Changing the password or running this change for the first time signs everyone out once.

 Caddy asks the push service to check the cookie (`forward_auth`) before serving any page; signed-out page requests are redirected to the sign-in form and data requests get 401. Five wrong passwords from one address lock it out for ten minutes. Changing the password signs everyone out. Run `install-push.sh` first so `home-push` knows `set-password`.

Left open on purpose: the sign-in page and what it needs to draw, `manifest.json`, `sw.js`, `pwa/`, and the alerts calls that have their own code. The service worker never keeps a redirected response, so the sign-in page is never cached as the home page. The Caddyfile is backed up first, validated, and restored if Caddy refuses it. Running the script also removes the older popup-password block.

## Notices from the admin

On the Get alerts page each device can also choose Service updates, Software updates and Other messages from the admin (all off until chosen; a device may take only these and no up/down alerts). Send one by hand:

    sudo home-push announce service "Planned maintenance" "Music will be offline Sunday 2am to 3am."
    sudo home-push announce software "Jellyfin updated" "New version installed. Nothing for you to do."
    sudo home-push announce other "Reminder" "Please update the phone apps."

It reaches only the devices that chose that kind and prints how many. Devices in quiet hours are skipped, not held. Titles are cut at 80 characters and messages at 200.

Changelog entries are announced automatically. The site build writes `changes.json` from `content/changelog.yaml`, and the notifier (every minute) sends each entry once, on its date, to devices that chose its kind: New, Planned maintenance and Removed are Service updates; Changed and Fixed are Software updates. An entry can set `notice:` to `service`, `software`, `other` or `none`. A device in quiet hours gets it when quiet hours end. Entries older than a week, or dated before the device turned alerts on, are not sent, and the first run only records what already exists. The health checker does not feed this yet.

## Push key (health checker to droplet)

On the health checker host, one time:

    ssh-keygen -t ed25519 -f ~/.ssh/home_status -C home-status-push -N ""

The key has no passphrase because it runs unattended. It can run one program that writes one validated file, and nothing else. On the droplet, with the public half in place of `<PUBLIC KEY>`:

    sudo install -d -o homestatus -g homestatus -m 700 /var/lib/homestatus/.ssh
    echo 'restrict,command="/usr/local/bin/home-status-write" <PUBLIC KEY>' | sudo -u homestatus tee /var/lib/homestatus/.ssh/authorized_keys
    sudo chmod 600 /var/lib/homestatus/.ssh/authorized_keys

Do not add `from=`: the house address changes. `restrict` turns off shells, forwarding and a terminal.

Optional freshness monitor: put a Kuma push URL (https only) in `/etc/home-status/ping-url`, owned by root, group `homestatus`, mode 640. The writer fetches it after each good push and never prints it.

## Push tests (run from the health checker host)

    printf '{"version":1,"generated":"%s","maintenance":false,"services":[{"id":"seerr","state":"working","cause":""}]}' "$(date -u +%FT%TZ)" \
      | ssh -i ~/.ssh/home_status homestatus@watch.jrflab.dev
    echo $?                                                 # 0, and https://home-next.jrflab.dev/status/public.json shows it
    echo 'nope' | ssh -i ~/.ssh/home_status homestatus@watch.jrflab.dev; echo $?     # 2, old file unchanged
    ssh -i ~/.ssh/home_status homestatus@watch.jrflab.dev id </dev/null              # prints "rejected", never a uid
    ssh -i ~/.ssh/home_status -L 9999:127.0.0.1:80 -N homestatus@watch.jrflab.dev    # refused (restrict)

## Roll back

Page: `ln -sfn releases/<older release> /srv/home/site/current.new && mv -T /srv/home/site/current.new /srv/home/site/current` (as `dvara`), and `sudo systemctl stop dvara-build.timer` until the cause is fixed.
Hosting: point the `home` record back at GitHub Pages (see `PROJECT-SUMMARY.md`).


## Tickets (What's going on)

Every "Not working?" report is a ticket in `/var/lib/dvara-push/tickets.db` (sqlite, mode 600). A report on an app that already has an open ticket joins it (the person is added as a follower and their words become a comment). A report on an app whose ticket was marked fixed in the last 24 hours reopens that ticket. Account requests are tickets too but are only shown to the person who asked.
Everyone signed in sees all other tickets, without names, devices or contact details. Authors show as "You", "A family member" or "The admin".

Admin commands (on the droplet):

    sudo home-push tickets [STATUS]           open tickets, or those with one status
    sudo home-push ticket 3 status looking    new, looking, planned, fixed, wontfix, dismissed
    sudo home-push ticket 3 reply "Restarted it, try again"
    sudo home-push ticket 3 notes "private note, never shown"

Status changes and replies push to followers who turned on "Updates on my reports" on the Get alerts page (quiet hours are respected). A device is matched to its sign-in when it saves its alert settings while signed in, so existing alert devices need to open Get alerts and press Save changes once. The first start after the upgrade imports the old `inbox.jsonl` as dismissed tickets, once.


## Sign-in safety check and show password

The password step has a proof-of-work check instead of a CAPTCHA. The page asks `GET /auth/challenge` for a signed token (valid 5 minutes, one use), the device finds a counter so that `sha256(token:counter)` starts with 18 zero bits (a second or two; `POW_BITS` in `home_push.py`), and sends it with the password. No puzzle, image or outside service, so it passes WCAG 3.3.8 (accessible authentication) and needs nothing added to the content security policy. It slows automated guessing and is not a test for humans; the lockout (5 wrong passwords per 10 minutes per address) still does the main work. To make it harder, raise `POW_BITS` by one (doubles the work), run `sudo sh ops/droplet/install-push.sh`, and test on an older phone.
The check scripts `js/pow-core.js` and `js/pow-worker.js` must be reachable before sign-in, so re-run `sudo sh ops/droplet/enable-gate.sh` once after updating (it adds them to the list of files that need no sign-in).
The password box has a "Show password" checkbox; the characters stay hidden unless it is ticked.

## Downloads page (media summary)

`ops/arr/arr_status.py` runs on a LAN host that can reach Sonarr, Radarr and Lidarr. It reads their API keys from a
root-only file (`/etc/home-arr.env`, created by `ops/arr/install.sh`), builds counts and queue titles, and pipes the JSON over SSH
with the same push key the health checker uses, adding the word `arr` to the command (`ssh ... homestatus@droplet arr`).
`home_status_write.py` reads `SSH_ORIGINAL_COMMAND`: `arr` makes it validate and write `/srv/home/status/arr.json`; anything else is the
normal `public.json` push. `/status/*` is behind the family sign-in once the gate is on, so only signed-in devices can read it.
The page is `media.html`. No addresses or keys are in the repo, the file or the page.
