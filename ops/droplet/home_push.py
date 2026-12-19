#!/usr/bin/env python3
"""home-push: opt-in web push alerts for the family page (installed as /usr/local/bin/home-push).

    home-push serve        the small API behind /push/* (runs as a service, listens on a unix socket)
    home-push notify       compare the latest public.json with the last one seen and send alerts (run every minute)
    home-push genkey       create the VAPID key pair if it does not exist
    home-push announce KIND TITLE MESSAGE  tell the devices that opted in (KIND: service, software or other)
    home-push devices      list the devices that signed in (name, device, date)
    home-push revoke ID    cut one device off; it must sign in again
    home-push set-password set or change the family password for the sign-in page (typed on the terminal, hidden)
    home-push list         show subscriptions (admin; endpoints are never printed)
    home-push remove ID    delete one subscription (ID from `list`)
    home-push admin ID [off]  mark a subscription as the admin's: it also gets "Tell the admin" messages
    home-push inbox [N]    show the last N help messages (default 20)
    home-push tickets [STATUS]            list open tickets (or those with that status)
    home-push ticket ID status STATUS     new, looking, planned, fixed, wontfix or dismissed; tells the people following it
    home-push ticket ID reply TEXT...     a public reply from the admin; tells the people following it
    home-push ticket ID notes TEXT...     private notes, never shown to the family

Nothing is sent to anyone who has not turned alerts on from the Alerts page on their own device. Each device picks
which statuses alert it (down, having problems, back up), which services, and optional quiet hours.

Needs only python3 and python3-cryptography (apt). Web push (RFC 8030, message encryption RFC 8291, VAPID RFC 8292)
is implemented here, so there is no pip package on the host.

Secrets and data:
  /etc/dvara-push/vapid-private.pem  the push signing key (never leaves the droplet)
  /etc/dvara-push/code               the code the admin gives people so they can turn alerts on
  /etc/dvara-push/gate-password      the family password, stored as a salted scrypt hash (never the password)
  /etc/dvara-push/session-key        signs the sign-in cookies
  /var/lib/dvara-push/               subscriptions.json (push addresses: treat as secret), state.json, inbox.jsonl (help messages)
"""
import base64
import contextlib
import datetime as dt
import fcntl
import getpass
import hashlib
import hmac
import json
import os
import re
import socketserver
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

VERSION = "2026-12-18_1700"
CONF = Path(os.environ.get("HOME_PUSH_CONF", "/etc/dvara-push"))
STATE = Path(os.environ.get("HOME_PUSH_STATE", "/var/lib/dvara-push"))
STATUS_FILE = Path(os.environ.get("HOME_PUSH_STATUS", "/srv/home/status/public.json"))
SERVICES_FILE = Path(os.environ.get("HOME_PUSH_SERVICES", "/srv/home/site/current/services.json"))
SOCKET = Path(os.environ.get("HOME_PUSH_SOCKET", "/srv/home/run/push.sock"))
SUBJECT = os.environ.get("HOME_PUSH_SUBJECT", "https://home.jrflab.dev")

MAX_BODY = 8 * 1024
MAX_SUBSCRIPTIONS = 40
MAX_ENDPOINT = 800
STALE = dt.timedelta(minutes=15)
FUTURE_SLACK = dt.timedelta(minutes=5)
STATE_CHOICES = ("down", "problems", "recovered")
# Messages from the admin, sent by hand with `home-push announce`. Each device opts in to the kinds it wants.
NOTICE_CHOICES = {"service": "Service updates", "software": "Software updates", "other": "Other messages from the admin"}
ID = re.compile(r"[a-z0-9-]{1,40}")
LABEL = re.compile(r"[\w .,'()-]{0,30}")
CLOCK = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
PUSH_EXACT = {"fcm.googleapis.com", "web.push.apple.com"}
PUSH_SUFFIX = (".push.services.mozilla.com", ".push.apple.com", ".notify.windows.com")
GROUP_FROM = 3          # this many alerts of one kind in one run become a single notification
TEST_GAP = 20           # seconds between test notifications for one device
RATE_PER_MINUTE = 60
BAD_CODE_LIMIT = 5      # wrong codes per address in BAD_CODE_WINDOW seconds
BAD_CODE_WINDOW = 600
HELP_KINDS = {"wont_open": "Won't open", "sign_in": "Sign-in problem", "slow": "Slow or stops", "other": "Something else", "access": "Account request"}
HELP_MAX = 300          # characters in a help message
CONTACT_MAX = 60        # characters in "how to reach me"
HELP_PER_IP = 3         # help messages per address per hour
# Sign-in check: a small proof of work, so guessing the password costs a robot real time on every try. It needs no
# puzzle, image or third party, so it works for everyone, with a keyboard or a screen reader.
POW_BITS = 18           # leading zero bits wanted: about 260,000 hashes, a second or two on a phone
POW_SECONDS = 300       # how long a challenge stays valid
HELP_PER_DAY = 30       # help messages in total per day, so nobody can flood the admin's phone
# Tickets: every report becomes one, so the family can see what is already known and hear back.
TICKET_STATUSES = {"new": "New", "looking": "Looking into it", "planned": "Planned", "fixed": "Fixed", "wontfix": "Won't fix", "dismissed": "Dismissed"}
TICKET_ACTIVE = ("new", "looking", "planned")
TICKET_ARCHIVED = ("fixed", "wontfix")
REOPEN_SECONDS = 24 * 3600   # a report on an app fixed within this long reopens that ticket
COMMENT_MAX = 500
COMMENTS_PER_DAY = 20        # comments, per device
ARCHIVE_SHOWN = 20           # closed tickets listed to the family


class Invalid(ValueError):
    """A request the person can fix; the message is shown to them."""


class Gone(Exception):
    """The push service says this subscription no longer exists."""


class DeliveryError(Exception):
    pass


# ---------------------------------------------------------------- encoding

def b64e(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64d(text):
    if not isinstance(text, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", text):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def point_bytes(public_key):
    return public_key.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


# ---------------------------------------------------------------- web push crypto

def encrypt(payload, p256dh, auth, salt=None, as_private=None):
    """RFC 8291 aes128gcm body for one message. `p256dh` is the browser's 65-byte key, `auth` its 16-byte secret."""
    ua_public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p256dh)
    as_private = as_private or ec.generate_private_key(ec.SECP256R1())
    as_public = point_bytes(as_private.public_key())
    salt = salt or os.urandom(16)
    shared = as_private.exchange(ec.ECDH(), ua_public)
    key_info = b"WebPush: info\x00" + p256dh + as_public
    ikm = HKDF(algorithm=hashes.SHA256(), length=32, salt=auth, info=key_info).derive(shared)
    cek = HKDF(algorithm=hashes.SHA256(), length=16, salt=salt, info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(algorithm=hashes.SHA256(), length=12, salt=salt, info=b"Content-Encoding: nonce\x00").derive(ikm)
    sealed = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)   # 0x02 marks the last (only) record
    return salt + (4096).to_bytes(4, "big") + bytes([len(as_public)]) + as_public + sealed


def vapid_authorization(key, endpoint, now=None):
    """RFC 8292 `Authorization` header value: a short-lived ES256 token for the push service that owns `endpoint`."""
    parts = urllib.parse.urlsplit(endpoint)
    claims = {"aud": f"{parts.scheme}://{parts.netloc}", "exp": int((now or time.time()) + 12 * 3600), "sub": SUBJECT}
    head = b64e(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = b64e(json.dumps(claims, separators=(",", ":")).encode())
    r, s = utils.decode_dss_signature(key.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256())))
    token = f"{head}.{body}.{b64e(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    return f"vapid t={token}, k={b64e(point_bytes(key.public_key()))}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def deliver(sub, message, key, urgency="normal", opener=None):
    """Send one notification. Raises Gone when the subscription is dead, DeliveryError for anything else."""
    body = encrypt(json.dumps(message, separators=(",", ":")).encode(), b64d(sub["p256dh"]), b64d(sub["auth"]))
    request = urllib.request.Request(sub["endpoint"], data=body, method="POST", headers={
        "Authorization": vapid_authorization(key, sub["endpoint"]),
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": "3600",
        "Urgency": urgency,
    })
    try:
        (opener or _OPENER).open(request, timeout=10).close()
    except urllib.error.HTTPError as error:
        if error.code in (404, 410):
            raise Gone(str(error.code))
        raise DeliveryError(f"push service answered {error.code}")
    except (urllib.error.URLError, OSError) as error:
        raise DeliveryError(f"could not reach the push service: {error}")


def load_key(conf=None):
    return serialization.load_pem_private_key((conf or CONF).joinpath("vapid-private.pem").read_bytes(), password=None)


def genkey(conf=None):
    conf = conf or CONF
    path = conf / "vapid-private.pem"
    if path.exists():
        return False
    conf.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
    with os.fdopen(fd, "wb") as handle:
        handle.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    return True


# ---------------------------------------------------------------- validation

def check_subscription(raw):
    """Return {endpoint, p256dh, auth} for a browser PushSubscription, or raise Invalid."""
    if not isinstance(raw, dict) or not isinstance(raw.get("keys"), dict):
        raise Invalid("This device did not give a valid alert address.")
    endpoint, keys = raw.get("endpoint"), raw["keys"]
    if not isinstance(endpoint, str) or len(endpoint) > MAX_ENDPOINT:
        raise Invalid("This device did not give a valid alert address.")
    parts = urllib.parse.urlsplit(endpoint)
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        port = -1
    known = host in PUSH_EXACT or host.endswith(PUSH_SUFFIX)
    if parts.scheme != "https" or not known or port not in (None, 443) or parts.username or parts.password or not parts.path:
        raise Invalid("This device's alert service is not supported.")
    try:
        p256dh, auth = b64d(keys.get("p256dh")), b64d(keys.get("auth"))
        if len(p256dh) != 65 or len(auth) != 16:
            raise ValueError("length")
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p256dh)
    except (ValueError, TypeError):
        raise Invalid("This device did not give a valid alert address.")
    return {"endpoint": endpoint, "p256dh": keys["p256dh"], "auth": keys["auth"]}


def check_prefs(raw, known_ids=None):
    """Clean a preferences object from the page. Raises Invalid with a message the person can act on."""
    if not isinstance(raw, dict):
        raise Invalid("Choose what to be told about.")
    states, notices = raw.get("states"), raw.get("notices", [])
    if not isinstance(states, list) or any(s not in STATE_CHOICES for s in states):
        raise Invalid("Choose at least one thing to be told about.")
    if not isinstance(notices, list) or any(n not in NOTICE_CHOICES for n in notices):
        raise Invalid("Choose from the listed kinds of messages.")
    tickets = raw.get("tickets", False)
    if not isinstance(tickets, bool):
        raise Invalid("Choose from the listed kinds of messages.")
    if not states and not notices and not tickets:
        raise Invalid("Choose at least one thing to be told about.")
    services = raw.get("services")
    if services != "all":
        if (not isinstance(services, list) or not services or len(services) > 40
                or any(not isinstance(s, str) or not ID.fullmatch(s) for s in services)):
            raise Invalid("Choose at least one service, or choose all.")
        if known_ids is not None and any(s not in known_ids for s in services):
            raise Invalid("One of those services is not on the page.")
        services = sorted(set(services))
    quiet = raw.get("quiet")
    if quiet is not None:
        if not isinstance(quiet, dict):
            raise Invalid("Quiet hours need a start, an end and a time zone.")
        start, end, tz = quiet.get("start"), quiet.get("end"), quiet.get("tz")
        if not (isinstance(start, str) and CLOCK.fullmatch(start) and isinstance(end, str) and CLOCK.fullmatch(end)):
            raise Invalid("Quiet hours need a start and an end time.")
        if start == end:
            raise Invalid("Quiet hours must start and end at different times.")
        try:
            ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError, TypeError):
            raise Invalid("This device's time zone is not recognised.")
        quiet = {"start": start, "end": end, "tz": tz}
    label = raw.get("label", "")
    if not isinstance(label, str) or not LABEL.fullmatch(label.strip()):
        raise Invalid("The device name can use letters, numbers and simple punctuation, up to 30 characters.")
    return {"states": [s for s in STATE_CHOICES if s in states], "notices": [n for n in NOTICE_CHOICES if n in notices], "tickets": tickets,
            "services": services, "quiet": quiet, "label": label.strip()}


def in_quiet(quiet, now_utc):
    if not quiet:
        return False
    local = now_utc.astimezone(ZoneInfo(quiet["tz"]))
    minutes = local.hour * 60 + local.minute
    start = int(quiet["start"][:2]) * 60 + int(quiet["start"][3:])
    end = int(quiet["end"][:2]) * 60 + int(quiet["end"][3:])
    return start <= minutes < end if start < end else minutes >= start or minutes < end


# ---------------------------------------------------------------- storage

def sub_id(endpoint):
    return hashlib.sha256(endpoint.encode()).hexdigest()[:16]


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=1, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class Store:
    """subscriptions.json behind a file lock, so the API and the notifier never overwrite each other."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.path = self.folder / "subscriptions.json"

    def read(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data.get("subs"), dict):
                return data
        except (OSError, ValueError):
            pass
        return {"version": 1, "subs": {}}

    @contextlib.contextmanager
    def transaction(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(self.folder / ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = self.read()
            yield data
            write_json(self.path, data)


def load_services(path=None):
    """{id: {name, page}} for the cards on the page, from the site build."""
    try:
        listed = json.loads((path or SERVICES_FILE).read_text(encoding="utf-8"))["services"]
        return {s["id"]: {"name": s["name"], "page": s["page"]} for s in listed}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


# ---------------------------------------------------------------- the family sign-in

COOKIE = "home_session"
SESSION_SECONDS = 180 * 86400     # sliding: each visit that is a day old renews it (see /auth/renew)
RENEW_AFTER = 86400                # renew when the cookie is at least this old
WHO_COOKIE = "home_who"
PASSWORD_MIN = 10
PASSWORD_MAX = 200
SCRYPT = (2 ** 14, 8, 1)     # n, r, p: about 16 MiB and a tenth of a second per try


def hash_password(password, salt=None):
    salt = salt or os.urandom(16)
    n, r, p = SCRYPT
    digest = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, dklen=32)
    return f"scrypt${n}${r}${p}${b64e(salt)}${b64e(digest)}"


def password_matches(record, given):
    try:
        kind, n, r, p, salt, digest = record.strip().split("$")
        if kind != "scrypt":
            return False
        got = hashlib.scrypt(given.encode(), salt=b64d(salt), n=int(n), r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(got, b64d(digest))
    except (ValueError, TypeError):
        return False


def safe_next(uri):
    """A same-site path to return to after sign-in, or '' when the address is not safe to follow."""
    if (not isinstance(uri, str) or not uri.startswith("/") or uri.startswith("//") or "\\" in uri
            or len(uri) > 300 or not uri.isprintable() or uri.startswith("/login.html") or uri.startswith("/auth/")):
        return ""
    return uri


PENDING_COOKIE = "home_pending"
PENDING_SECONDS = 15 * 60
DEVICE_ID = re.compile(r"[A-Za-z0-9_-]{8,24}")
DEVICE_LABEL = re.compile(r"[\w .,'()-]{1,30}")


def proof_ok(token, counter, bits):
    """True when sha256("token:counter") starts with `bits` zero bits."""
    if not isinstance(counter, int) or isinstance(counter, bool) or not 0 <= counter < 2 ** 40 or not 1 <= bits <= 32:
        return False
    first = int.from_bytes(hashlib.sha256(f"{token}:{counter}".encode()).digest()[:4], "big")
    return first >> (32 - bits) == 0


class Gate:
    """One shared family password, then each device is named and gets its own signed cookie.

    The password alone only opens a short "who is this?" step (the pending cookie). Naming the device records it in
    devices.json (name, device, when) and issues the 30-day session cookie, which carries that device's id so the
    admin can list devices and cut one off with `home-push revoke`. Secrets live in /etc/dvara-push."""

    def __init__(self, conf=None, clock=time.time, state=None):
        self.conf, self.clock = Path(conf or CONF), clock
        self.devices_path = Path(state or STATE) / "devices.json"

    def _read(self, name):
        try:
            return (self.conf / name).read_bytes().strip()
        except OSError:
            return b""

    def enabled(self):
        return bool(self._read("gate-password")) and bool(self._read("session-key"))

    def check_password(self, given):
        record = self._read("gate-password").decode("utf-8", "replace")
        return bool(record) and password_matches(record, given)

    def _key(self):
        # Tied to the stored password record, so changing the password signs everyone out.
        return hashlib.sha256(self._read("session-key") + b"|" + self._read("gate-password")).digest()

    def _sign(self, text):
        return b64e(hmac.new(self._key(), text.encode(), hashlib.sha256).digest())

    def make_challenge(self):
        """A signed, expiring challenge: expiry.nonce.signature. The page finds a counter that makes its hash start with zero bits."""
        body = f"{int(self.clock()) + POW_SECONDS}.{b64e(os.urandom(12))}"
        return f"{body}.{self._sign('pow|' + body)}"

    def challenge_expiry(self, token):
        """When this challenge expires, or None if it is not ours or has already expired."""
        parts = token.split(".") if isinstance(token, str) else []
        if len(parts) != 3 or not parts[0].isdigit():
            return None
        if not hmac.compare_digest(self._sign("pow|" + ".".join(parts[:2])), parts[2]) or int(parts[0]) < self.clock():
            return None
        return int(parts[0])

    def devices(self):
        try:
            data = json.loads(self.devices_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _mutate(self, change):
        self.devices_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.devices_path.parent / ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = self.devices()
            result = change(data)
            write_json(self.devices_path, data)
        return result

    def add_device(self, name, device):
        def change(data):
            device_id = b64e(os.urandom(9))
            data[device_id] = {"name": name, "device": device, "created": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
            return device_id
        return self._mutate(change)

    def revoke(self, device_id):
        def change(data):
            entry = data.get(device_id)
            if entry:
                entry["revoked"] = True
            return bool(entry)
        return self._mutate(change)

    def pending_token(self):
        expires = str(int(self.clock()) + PENDING_SECONDS)
        return f"{expires}.{self._sign('pending.' + expires)}"

    def pending_valid(self, token):
        if not self.enabled() or not isinstance(token, str) or token.count(".") != 1:
            return False
        expires, sig = token.split(".")
        return expires.isdigit() and int(expires) >= self.clock() and hmac.compare_digest(self._sign("pending." + expires), sig)

    def token(self, device_id):
        expires = str(int(self.clock()) + SESSION_SECONDS)
        return f"{device_id}.{expires}.{self._sign(f'{device_id}.{expires}')}"

    def session(self, token):
        """(device id, expiry time) for a good, unrevoked session cookie, else None."""
        if not self.enabled() or not isinstance(token, str) or token.count(".") != 2:
            return None
        device_id, expires, sig = token.split(".")
        if not DEVICE_ID.fullmatch(device_id) or not expires.isdigit() or int(expires) < self.clock():
            return None
        if not hmac.compare_digest(self._sign(f"{device_id}.{expires}"), sig):
            return None
        entry = self.devices().get(device_id)
        return (device_id, int(expires)) if entry and not entry.get("revoked") else None

    def valid(self, token):
        return self.session(token) is not None


def session_cookies(gate, device_id, entry):
    """The two cookies a device keeps: the signed session (HttpOnly) and a plain note of who and which device, which the
    page reads to say who is signed in and to fill the sign-in form again. The note is not used to let anyone in."""
    who = urllib.parse.quote(f"{entry.get('name', '')}|{entry.get('device', '')}", safe="")
    flags = f"Max-Age={SESSION_SECONDS}; Path=/; Secure; SameSite=Lax"
    return [f"{COOKIE}={gate.token(device_id)}; {flags}; HttpOnly", f"{WHO_COOKIE}={who}; {flags}"]


def cookie_value(header, wanted=COOKIE):
    for part in (header or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == wanted:
            return value
    return ""


def set_password_cli(conf=None):
    """Ask for the family password on the terminal (hidden, twice) and store its hash."""
    conf = Path(conf or CONF)
    first = getpass.getpass("New family password (at least 10 characters, typing is hidden): ")
    if getpass.getpass("Type it again: ") != first:
        print("The two did not match; nothing changed.", file=sys.stderr)
        return 1
    if not PASSWORD_MIN <= len(first) <= PASSWORD_MAX:
        print(f"Use {PASSWORD_MIN} to {PASSWORD_MAX} characters; nothing changed.", file=sys.stderr)
        return 1
    conf.mkdir(parents=True, exist_ok=True)
    for name, data in (("session-key", None), ("gate-password", hash_password(first).encode())):
        path = conf / name
        if data is None and path.exists():
            continue
        data = data if data is not None else b64e(os.urandom(32)).encode()
        fd, tmp = tempfile.mkstemp(dir=conf, prefix=f".{name}.")
        with os.fdopen(fd, "wb") as handle:
            handle.write(data + b"\n")
        os.chmod(tmp, 0o640)
        try:
            import grp
            os.chown(tmp, 0, grp.getgrnam("dvara-push").gr_gid)
        except (ImportError, KeyError, PermissionError, OSError):
            pass
        os.replace(tmp, path)
    print("Family password saved. Everyone is signed out and signs in again with the new one.")
    return 0


# ---------------------------------------------------------------- the API

# ---------------------------------------------------------------- tickets

class Tickets:
    """Reports from the family, kept in tickets.db (sqlite, standard library). Anyone signed in sees every ticket except account
    requests, which only the person who asked and the admin see. Names, contact details and device labels never leave this
    class in a family-facing document: an author shows as "You", "A family member" or "The admin"."""

    SCHEMA = """
    CREATE TABLE IF NOT EXISTS tickets (
        id INTEGER PRIMARY KEY, kind TEXT NOT NULL, app TEXT NOT NULL, reason TEXT NOT NULL, title TEXT NOT NULL,
        message TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'new', device_id TEXT, who TEXT NOT NULL DEFAULT '',
        device TEXT NOT NULL DEFAULT '', contact TEXT NOT NULL DEFAULT '', notes TEXT NOT NULL DEFAULT '',
        created INTEGER NOT NULL, updated INTEGER NOT NULL, changed INTEGER NOT NULL, closed INTEGER);
    CREATE TABLE IF NOT EXISTS comments (
        id INTEGER PRIMARY KEY, ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
        device_id TEXT, admin INTEGER NOT NULL DEFAULT 0, body TEXT NOT NULL, created INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS votes (
        ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE, device_id TEXT NOT NULL,
        PRIMARY KEY (ticket_id, device_id));
    CREATE TABLE IF NOT EXISTS seen (device_id TEXT PRIMARY KEY, at INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS tickets_app ON tickets(app, kind, status);
    """

    def __init__(self, folder, clock=time.time):
        self.path = Path(folder) / "tickets.db"
        self.clock = clock
        self.lock = threading.Lock()
        self.comment_log = {}

    @contextlib.contextmanager
    def db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fresh = not self.path.exists()
        con = sqlite3.connect(self.path, timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        if fresh:
            os.chmod(self.path, 0o600)
        con.executescript(self.SCHEMA)
        try:
            with con:
                yield con
        finally:
            con.close()

    def _now(self):
        return int(self.clock())

    def file_report(self, app, app_name, reason, message, who, device, contact, device_id, kind="report"):
        """Record a report. Returns (ticket id, "new" | "joined" | "reopened"). A report on an app that already has an open
        ticket joins it; a report on an app whose ticket was fixed in the last day reopens that ticket."""
        now = self._now()
        with self.db() as con:
            if kind == "report":
                row = con.execute("SELECT id FROM tickets WHERE kind='report' AND app=? AND status IN ('new','looking','planned') "
                                  "ORDER BY id DESC LIMIT 1", (app,)).fetchone()
                outcome = "joined"
                if not row:
                    row = con.execute("SELECT id FROM tickets WHERE kind='report' AND app=? AND status='fixed' AND closed>=? "
                                      "ORDER BY closed DESC LIMIT 1", (app, now - REOPEN_SECONDS)).fetchone()
                    outcome = "reopened"
                if row:
                    ticket_id = row["id"]
                    note = f"{HELP_KINDS[reason]}" + (f": {message}" if message else "")
                    con.execute("INSERT INTO comments (ticket_id, device_id, admin, body, created) VALUES (?,?,0,?,?)",
                                (ticket_id, device_id, note[:COMMENT_MAX], now))
                    if outcome == "reopened":
                        con.execute("UPDATE tickets SET status='new', closed=NULL, changed=?, updated=? WHERE id=?", (now, now, ticket_id))
                    else:
                        con.execute("UPDATE tickets SET updated=? WHERE id=?", (now, ticket_id))
                    if device_id:
                        con.execute("INSERT OR IGNORE INTO votes (ticket_id, device_id) VALUES (?,?)", (ticket_id, device_id))
                    return ticket_id, outcome
            title = f"{app_name}: {HELP_KINDS[reason]}" if kind == "report" else f"Account request ({app_name})"
            cursor = con.execute("INSERT INTO tickets (kind, app, reason, title, message, device_id, who, device, contact, created, updated, changed) "
                                 "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (kind, app, reason, title, message, device_id, who, device, contact, now, now, now))
            if device_id:
                con.execute("INSERT OR IGNORE INTO votes (ticket_id, device_id) VALUES (?,?)", (cursor.lastrowid, device_id))
            return cursor.lastrowid, "new"

    def _followers(self, con, ticket_id):
        rows = con.execute("SELECT device_id FROM votes WHERE ticket_id=? UNION SELECT device_id FROM tickets WHERE id=? AND device_id IS NOT NULL",
                           (ticket_id, ticket_id)).fetchall()
        return {r[0] for r in rows}

    def followers(self, ticket_id):
        with self.db() as con:
            return self._followers(con, ticket_id)

    @staticmethod
    def _iso(seconds):
        return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat(timespec="seconds") if seconds else None

    def listing(self, device_id):
        """What a signed-in family member sees: active tickets, recent closed ones, and which are theirs."""
        with self.db() as con:
            seen = con.execute("SELECT at FROM seen WHERE device_id=?", (device_id,)).fetchone()
            seen = seen["at"] if seen else 0
            marks = "'" + "','".join(TICKET_ACTIVE) + "'"
            rows = con.execute(f"SELECT * FROM tickets WHERE status IN ({marks}) ORDER BY changed DESC, id DESC").fetchall()
            rows += con.execute("SELECT * FROM tickets WHERE status IN ('fixed','wontfix') ORDER BY closed DESC, id DESC LIMIT ?", (ARCHIVE_SHOWN,)).fetchall()
            out = []
            for row in rows:
                mine = bool(device_id) and row["device_id"] == device_id
                if row["kind"] == "access" and not mine:
                    continue
                voted = bool(device_id) and con.execute("SELECT 1 FROM votes WHERE ticket_id=? AND device_id=?", (row["id"], device_id)).fetchone() is not None
                comments = [{"id": c["id"], "who": "The admin" if c["admin"] else ("You" if device_id and c["device_id"] == device_id else "A family member"),
                             "admin": bool(c["admin"]), "body": c["body"], "when": self._iso(c["created"])}
                            for c in con.execute("SELECT * FROM comments WHERE ticket_id=? ORDER BY id", (row["id"],))]
                votes = con.execute("SELECT COUNT(*) FROM votes WHERE ticket_id=?", (row["id"],)).fetchone()[0]
                out.append({"id": row["id"], "kind": row["kind"], "app": row["app"], "title": row["title"], "status": row["status"],
                            "label": TICKET_STATUSES[row["status"]], "message": row["message"] if mine else "",
                            "created": self._iso(row["created"]), "changed": self._iso(row["changed"]), "votes": votes,
                            "voted": voted, "mine": mine, "unread": (mine or voted) and row["changed"] > seen, "comments": comments})
        return {"tickets": out, "unread": sum(1 for t in out if t["unread"])}

    def unread(self, device_id):
        return self.listing(device_id)["unread"] if device_id else 0

    def mark_seen(self, device_id):
        with self.db() as con:
            con.execute("INSERT INTO seen (device_id, at) VALUES (?,?) ON CONFLICT(device_id) DO UPDATE SET at=excluded.at", (device_id, self._now()))

    def vote(self, ticket_id, device_id):
        """Toggle this device's "I have this too". Returns the new vote count, or None if the ticket is closed or missing."""
        with self.db() as con:
            row = con.execute("SELECT status, kind FROM tickets WHERE id=?", (ticket_id,)).fetchone()
            if not row or row["status"] not in TICKET_ACTIVE or row["kind"] != "report":
                return None
            if con.execute("DELETE FROM votes WHERE ticket_id=? AND device_id=?", (ticket_id, device_id)).rowcount == 0:
                con.execute("INSERT INTO votes (ticket_id, device_id) VALUES (?,?)", (ticket_id, device_id))
            return con.execute("SELECT COUNT(*) FROM votes WHERE ticket_id=?", (ticket_id,)).fetchone()[0]

    def comment(self, ticket_id, device_id, body):
        """A family comment on an open report. Returns False when the ticket is closed or missing."""
        now = self._now()
        with self.lock:
            recent = [t for t in self.comment_log.get(device_id, []) if now - t < 86400]
            if len(recent) >= COMMENTS_PER_DAY:
                raise Invalid("That is a lot of comments for one day. Try again tomorrow.")
            self.comment_log[device_id] = recent + [now]
        with self.db() as con:
            row = con.execute("SELECT status, kind FROM tickets WHERE id=?", (ticket_id,)).fetchone()
            if not row or row["status"] not in TICKET_ACTIVE or row["kind"] != "report":
                return False
            con.execute("INSERT INTO comments (ticket_id, device_id, admin, body, created) VALUES (?,?,0,?,?)", (ticket_id, device_id, body, now))
            con.execute("INSERT OR IGNORE INTO votes (ticket_id, device_id) VALUES (?,?)", (ticket_id, device_id))
            con.execute("UPDATE tickets SET updated=? WHERE id=?", (now, ticket_id))
            return True

    # -- the admin's side (the command line)
    def get(self, ticket_id):
        with self.db() as con:
            row = con.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone()
            return dict(row) if row else None

    def admin_list(self, status=None):
        with self.db() as con:
            if status:
                rows = con.execute("SELECT * FROM tickets WHERE status=? ORDER BY id", (status,)).fetchall()
            else:
                rows = con.execute("SELECT * FROM tickets WHERE status IN ('new','looking','planned') ORDER BY id").fetchall()
            return [dict(r) | {"votes": con.execute("SELECT COUNT(*) FROM votes WHERE ticket_id=?", (r["id"],)).fetchone()[0],
                               "comments": con.execute("SELECT COUNT(*) FROM comments WHERE ticket_id=?", (r["id"],)).fetchone()[0]} for r in rows]

    def set_status(self, ticket_id, status):
        if status not in TICKET_STATUSES:
            raise Invalid("Status must be one of: " + ", ".join(TICKET_STATUSES))
        now = self._now()
        with self.db() as con:
            closed = now if status in TICKET_ARCHIVED else None
            return con.execute("UPDATE tickets SET status=?, closed=?, changed=?, updated=? WHERE id=?", (status, closed, now, now, ticket_id)).rowcount == 1

    def reply(self, ticket_id, body):
        body = " ".join(body.split())
        if not body or len(body) > COMMENT_MAX:
            raise Invalid(f"A reply is 1 to {COMMENT_MAX} characters.")
        now = self._now()
        with self.db() as con:
            if not con.execute("SELECT 1 FROM tickets WHERE id=?", (ticket_id,)).fetchone():
                return False
            con.execute("INSERT INTO comments (ticket_id, device_id, admin, body, created) VALUES (?,NULL,1,?,?)", (ticket_id, body, now))
            con.execute("UPDATE tickets SET changed=?, updated=? WHERE id=?", (now, now, ticket_id))
            return True

    def set_notes(self, ticket_id, text):
        with self.db() as con:
            return con.execute("UPDATE tickets SET notes=? WHERE id=?", (text[:2000], ticket_id)).rowcount == 1

    def import_inbox(self, path, services):
        """One-time import of the old inbox.jsonl, so earlier reports show up as tickets. Safe to run again: it only runs on an empty table."""
        with self.db() as con:
            if con.execute("SELECT 1 FROM tickets LIMIT 1").fetchone():
                return 0
        count = 0
        try:
            lines = Path(path).read_text(encoding="utf-8").splitlines()
        except OSError:
            return 0
        for line in lines:
            try:
                item = json.loads(line)
                when = int(dt.datetime.fromisoformat(item["when"]).timestamp())
                app, reason = item["app"], item["kind"]
                if reason not in HELP_KINDS:
                    continue
                name = services.get(app, {}).get("name", app)
                kind = "access" if reason == "access" else "report"
                title = f"{name}: {HELP_KINDS[reason]}" if kind == "report" else f"Account request ({name})"
                with self.db() as con:
                    con.execute("INSERT INTO tickets (kind, app, reason, title, message, status, who, device, contact, created, updated, changed, closed) "
                                "VALUES (?,?,?,?,?,'dismissed',?,?,?,?,?,?,NULL)", (kind, app, reason, title, item.get("message", ""),
                                item.get("name", ""), item.get("device", ""), item.get("contact", ""), when, when, when))
                count += 1
            except (ValueError, KeyError, TypeError):
                continue
        return count


def tell_followers(tickets, ticket_id, title, body, store=None, sender=deliver, key=None, now=None):
    """Push a ticket change to the devices that reported or followed it and turned on "updates on my reports".
    Devices in quiet hours are skipped. Returns the number reached."""
    store = store or Store(STATE)
    key = key or load_key()
    now = now or dt.datetime.now(dt.timezone.utc)
    wanted = tickets.followers(ticket_id)
    payload = {"title": title[:80], "body": body[:200], "tag": f"ticket-{ticket_id}", "url": "tickets.html"}
    sent, gone = 0, []
    for sid, sub in store.read()["subs"].items():
        prefs = sub.get("prefs") or {}
        if not prefs.get("tickets") or sub.get("device_id") not in wanted or in_quiet(prefs.get("quiet"), now):
            continue
        try:
            sender(sub, payload, key)
            sent += 1
        except Gone:
            gone.append(sid)
        except DeliveryError:
            pass
    if gone:
        with store.transaction() as data:
            for sid in gone:
                data["subs"].pop(sid, None)
    return sent


class Api:
    def __init__(self, store, key, code, sender=deliver, services=load_services, clock=time.time, gate=None):
        self.store, self.key, self.code = store, key, code
        self.gate = gate or Gate(clock=clock, state=self.store.folder)
        self.sender, self.services, self.clock = sender, services, clock
        self.lock = threading.Lock()
        self.hits, self.misses, self.tests = {}, {}, {}
        self.helps, self.help_day = {}, []
        self.tickets = Tickets(self.store.folder, clock=clock)
        self.pow_bits, self.pow_used = POW_BITS, {}

    # -- rate limits (in memory; a restart resets them, which is fine for a family site)
    def _busy(self, ip):
        now = self.clock()
        with self.lock:
            recent = [t for t in self.hits.get(ip, []) if now - t < 60]
            recent.append(now)
            self.hits[ip] = recent
            return len(recent) > RATE_PER_MINUTE

    def _locked_out(self, ip):
        now = self.clock()
        with self.lock:
            recent = [t for t in self.misses.get(ip, []) if now - t < BAD_CODE_WINDOW]
            self.misses[ip] = recent
            return len(recent) >= BAD_CODE_LIMIT

    def _miss(self, ip):
        with self.lock:
            self.misses.setdefault(ip, []).append(self.clock())

    def _code_ok(self, given):
        if not isinstance(given, str) or not self.code:
            return False
        a, b = hashlib.sha256(given.strip().lower().encode()).digest(), hashlib.sha256(self.code.encode()).digest()
        return hmac.compare_digest(a, b)

    # -- routes
    def handle(self, method, path, body, ip, headers=None):
        if self._busy(ip):
            return 429, {"error": "Too many requests. Wait a minute and try again."}
        if method == "GET" and path == "/push/key":
            return 200, {"key": b64e(point_bytes(self.key.public_key()))}
        found = self.gate.session(cookie_value((headers or {}).get("Cookie"))) if headers else None
        device_id = found[0] if found else None
        if method == "GET" and path in ("/push/tickets", "/push/tickets/unread"):
            if not device_id:
                return 401, {"error": "Sign in to see reports."}
            if path.endswith("unread"):
                return 200, {"unread": self.tickets.unread(device_id)}
            return 200, self.tickets.listing(device_id)
        routes = {"/push/subscribe": self.subscribe, "/push/prefs": self.prefs, "/push/update": self.update,
                  "/push/test": self.test, "/push/unsubscribe": self.unsubscribe, "/push/help": self.help,
                  "/push/tickets/vote": self.ticket_vote, "/push/tickets/comment": self.ticket_comment,
                  "/push/tickets/seen": self.ticket_seen}
        if path not in routes:
            return 404, {"error": "Not found."}
        if method != "POST":
            return 405, {"error": "Use POST."}
        try:
            doc = json.loads(body)
            if not isinstance(doc, dict):
                raise ValueError("not an object")
        except (ValueError, UnicodeDecodeError):
            return 400, {"error": "That request was not understood."}
        try:
            return routes[path](doc, ip, device_id=device_id)
        except Invalid as error:
            return 400, {"error": str(error)}

    def auth(self, method, path, body, ip, headers):
        """Sign-in routes. Returns (status, document, extra response headers)."""
        if path == "/auth/check":
            if self.gate.valid(cookie_value(headers.get("Cookie"))):
                return 200, {"ok": True}, {}
            wants_page = "text/html" in (headers.get("Accept") or "") and headers.get("X-Forwarded-Method", "GET") == "GET"
            if wants_page:
                back = safe_next(headers.get("X-Forwarded-Uri", ""))
                where = "/login.html" + (f"?next={urllib.parse.quote(back, safe='/?&=%')}" if back else "")
                return 302, {}, {"Location": where}
            return 401, {"error": "Sign in first."}, {}
        if path == "/auth/challenge":
            if method != "GET":
                return 405, {"error": "Use GET."}, {}
            if self._busy(ip):
                return 429, {"error": "Too many tries. Wait a minute and try again."}, {}
            if not self.gate.enabled():
                return 404, {"error": "Sign-in is not turned on."}, {}
            return 200, {"token": self.gate.make_challenge(), "bits": self.pow_bits}, {}
        if path not in ("/auth/login", "/auth/logout", "/auth/device", "/auth/renew"):
            return 404, {"error": "Not found."}, {}
        if method != "POST":
            return 405, {"error": "Use POST."}, {}
        if path == "/auth/logout":
            return 200, {"ok": True}, {"Set-Cookie": [f"{COOKIE}=; Max-Age=0; Path=/; Secure; HttpOnly; SameSite=Lax",
                                                      f"{WHO_COOKIE}=; Max-Age=0; Path=/; Secure; SameSite=Lax",
                                                      f"{PENDING_COOKIE}=; Max-Age=0; Path=/auth; Secure; HttpOnly; SameSite=Lax"]}
        if path == "/auth/device":
            return self._device(body, ip, headers)
        if path == "/auth/renew":
            return self._renew(ip, headers)
        if self._busy(ip):
            return 429, {"error": "Too many tries. Wait a minute and try again."}, {}
        if self._locked_out(ip):
            return 429, {"error": "Too many wrong passwords. Wait ten minutes and try again."}, {}
        try:
            doc = json.loads(body)
            given = doc.get("password") if isinstance(doc, dict) else None
        except (ValueError, UnicodeDecodeError):
            given = None
        if not isinstance(given, str) or not given or len(given) > PASSWORD_MAX:
            return 400, {"error": "Type the family password."}, {}
        if not self.gate.enabled():
            return 404, {"error": "Sign-in is not turned on."}, {}
        proof = doc.get("proof") if isinstance(doc, dict) else None
        if not self._proof_accepted(proof):
            return 400, {"error": "The safety check did not finish. Try again.", "retry": True}, {}
        if not self.gate.check_password(given):
            self._miss(ip)
            return 403, {"error": "That password is not right."}, {}
        # The right password only opens the next step: naming this device. No session yet.
        cookie = f"{PENDING_COOKIE}={self.gate.pending_token()}; Max-Age={PENDING_SECONDS}; Path=/auth; Secure; HttpOnly; SameSite=Lax"
        return 200, {"ok": True, "next": "device"}, {"Set-Cookie": cookie}

    def _proof_accepted(self, proof):
        """One-use: a valid, unexpired challenge, a counter that solves it, and a challenge not seen before."""
        if not isinstance(proof, dict):
            return False
        token, counter = proof.get("token"), proof.get("counter")
        expires = self.gate.challenge_expiry(token)
        if expires is None or not proof_ok(token, counter, self.pow_bits):
            return False
        now = self.clock()
        with self.lock:
            self.pow_used = {k: v for k, v in self.pow_used.items() if v >= now}
            if token in self.pow_used:
                return False
            self.pow_used[token] = expires
        return True

    def _device(self, body, ip, headers):
        """Second step of signing in: who is this, and which device. Needs the pending cookie from a right password."""
        if self._busy(ip):
            return 429, {"error": "Too many tries. Wait a minute and try again."}, {}
        if not self.gate.pending_valid(cookie_value(headers.get("Cookie"), PENDING_COOKIE)):
            return 401, {"error": "That took too long. Type the password again."}, {}
        try:
            doc = json.loads(body)
            name, device = doc.get("name"), doc.get("device")
        except (ValueError, UnicodeDecodeError, AttributeError):
            name = device = None
        if not isinstance(name, str) or not isinstance(device, str):
            return 400, {"error": "Type your first name and a name for this device."}, {}
        name, device = " ".join(name.split()), " ".join(device.split())
        if not DEVICE_LABEL.fullmatch(name):
            return 400, {"error": "Use your first name: letters, numbers and simple punctuation, up to 30 characters."}, {}
        if not DEVICE_LABEL.fullmatch(device):
            return 400, {"error": "Name this device, such as Maria's phone: up to 30 characters."}, {}
        device_id = self.gate.add_device(name, device)
        self._tell_admins({"title": "New device signed in", "body": f"{name}: {device}", "tag": "new-device", "url": "./"})
        clear = f"{PENDING_COOKIE}=; Max-Age=0; Path=/auth; Secure; HttpOnly; SameSite=Lax"
        return 200, {"ok": True}, {"Set-Cookie": [*session_cookies(self.gate, device_id, {"name": name, "device": device}), clear]}

    def _renew(self, ip, headers):
        """Keep a device signed in while it keeps visiting: a cookie at least a day old is replaced by a fresh 180-day one."""
        if self._busy(ip):
            return 429, {"error": "Too many tries. Wait a minute and try again."}, {}
        found = self.gate.session(cookie_value(headers.get("Cookie")))
        if not found:
            return 401, {"error": "Sign in first."}, {}
        device_id, expires = found
        if expires - self.clock() > SESSION_SECONDS - RENEW_AFTER:
            return 200, {"ok": True, "renewed": False}, {}
        return 200, {"ok": True, "renewed": True}, {"Set-Cookie": session_cookies(self.gate, device_id, self.gate.devices()[device_id])}

    def _tell_admins(self, payload):
        """Push one notification to every device flagged admin. Returns how many it reached."""
        delivered, gone = 0, []
        for sid, sub in self.store.read()["subs"].items():
            if not sub.get("admin"):
                continue
            try:
                self.sender(sub, payload, self.key)
                delivered += 1
            except Gone:
                gone.append(sid)
            except DeliveryError:
                pass
        if gone:
            with self.store.transaction() as data:
                for sid in gone:
                    data["subs"].pop(sid, None)
        return delivered

    def _known(self):
        ids = set(self.services())
        return ids or None

    def _find(self, data, doc):
        endpoint, auth = doc.get("endpoint"), doc.get("auth")
        if not isinstance(endpoint, str) or not isinstance(auth, str):
            return None, None
        sid = sub_id(endpoint)
        found = data["subs"].get(sid)
        if not found or not hmac.compare_digest(found["auth"], auth):
            return None, None
        return sid, found

    def subscribe(self, doc, ip, device_id=None):
        if self._locked_out(ip):
            return 429, {"error": "Too many wrong codes. Wait ten minutes and try again."}
        if not self._code_ok(doc.get("code")):
            self._miss(ip)
            return 403, {"error": "That code is not right. Ask the admin for the alert code."}
        sub = check_subscription(doc.get("subscription"))
        prefs = check_prefs(doc.get("prefs"), self._known())
        sid = sub_id(sub["endpoint"])
        with self.store.transaction() as data:
            if sid not in data["subs"] and len(data["subs"]) >= MAX_SUBSCRIPTIONS:
                return 409, {"error": "Alerts are full. Ask the admin."}
            created = data["subs"].get(sid, {}).get("created") or dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
            admin = bool(data["subs"].get(sid, {}).get("admin"))
            data["subs"][sid] = {**sub, "prefs": prefs, "created": created, "held": False, "admin": admin}
            if device_id:
                data["subs"][sid]["device_id"] = device_id
        return 200, {"ok": True, "prefs": prefs}

    def prefs(self, doc, ip, device_id=None):
        sid, found = self._find(self.store.read(), doc)
        if not found:
            return 404, {"error": "Alerts are not turned on for this device."}
        return 200, {"ok": True, "prefs": found["prefs"]}

    def update(self, doc, ip, device_id=None):
        prefs = check_prefs(doc.get("prefs"), self._known())
        with self.store.transaction() as data:
            sid, found = self._find(data, doc)
            if not found:
                return 404, {"error": "Alerts are not turned on for this device."}
            found["prefs"], found["held"] = prefs, False
            if device_id:
                found["device_id"] = device_id
        return 200, {"ok": True, "prefs": prefs}

    def test(self, doc, ip, device_id=None):
        sid, found = self._find(self.store.read(), doc)
        if not found:
            return 404, {"error": "Alerts are not turned on for this device."}
        now = self.clock()
        with self.lock:
            if now - self.tests.get(sid, 0) < TEST_GAP:
                return 429, {"error": "Wait a few seconds before sending another test."}
            self.tests[sid] = now
        try:
            self.sender(found, {"title": "Test alert", "body": "Alerts are working on this device.",
                                "tag": "test", "url": "./alerts.html"}, self.key)
        except Gone:
            with self.store.transaction() as data:
                data["subs"].pop(sid, None)
            return 410, {"error": "This device's alert address has expired. Turn alerts on again."}
        except DeliveryError as error:
            return 502, {"error": f"The test could not be delivered ({error})."}
        return 200, {"ok": True}

    def help(self, doc, ip, device_id=None):
        """A person tells the admin about a problem. Stored for the admin and pushed to the admin's devices."""
        names = self.services()
        app, kind = doc.get("app"), doc.get("kind")
        if app not in names:
            raise Invalid("Choose which app has the problem.")
        if kind not in HELP_KINDS:
            raise Invalid("Choose what is happening.")
        message, who, contact = doc.get("message", ""), doc.get("name", ""), doc.get("contact", "")
        device = doc.get("device", "")
        if not isinstance(message, str) or not isinstance(who, str) or not isinstance(contact, str) or not isinstance(device, str):
            raise Invalid("That message was not understood.")
        device = " ".join(device.split())
        if device and not DEVICE_LABEL.fullmatch(device):
            device = ""                      # a note from the page, not something to refuse the message over
        message, who, contact = " ".join(message.split()), who.strip(), " ".join(contact.split())
        if len(contact) > CONTACT_MAX or not contact.isprintable():
            raise Invalid(f"Keep how to reach you under {CONTACT_MAX} characters.")
        if len(message) > HELP_MAX:
            raise Invalid(f"Keep the message under {HELP_MAX} characters.")
        if not LABEL.fullmatch(who):
            raise Invalid("Use letters, numbers and simple punctuation in your name, up to 30 characters.")
        now = self.clock()
        with self.lock:
            mine = [t for t in self.helps.get(ip, []) if now - t < 3600]
            day = [t for t in self.help_day if now - t < 86400]
            if len(mine) >= HELP_PER_IP or len(day) >= HELP_PER_DAY:
                self.helps[ip], self.help_day = mine, day
                return 429, {"error": "Too many messages just now. Try again in an hour."}
            mine.append(now)
            day.append(now)
            self.helps[ip], self.help_day = mine, day
        entry = {"when": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "app": app,
                 "kind": kind, "name": who, "device": device, "contact": contact, "message": message}
        self.store.folder.mkdir(parents=True, exist_ok=True)
        with open(self.store.folder / ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            fd = os.open(self.store.folder / "inbox.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")
        ticket_id, outcome = self.tickets.file_report(app, names[app]["name"], kind, message, who, device, contact, device_id,
                                                      kind="access" if kind == "access" else "report")
        body = f"{HELP_KINDS[kind]}" + (f" ({who}{', on ' + device if device else ''})" if who or device else "") + (f": {message[:120]}" if message else "") + (f" | Reach: {contact}" if contact else "")
        lead = {"new": "", "joined": "Another report on ticket ", "reopened": "Reopened ticket "}[outcome]
        payload = {"title": f"Help with {names[app]['name']}", "body": (f"{lead}#{ticket_id}. " if lead else f"#{ticket_id}. ") + body, "tag": f"help-{app}", "url": "./"}
        delivered = self._tell_admins(payload)
        return 200, {"ok": True, "delivered": delivered, "ticket": ticket_id, "outcome": outcome}

    def ticket_vote(self, doc, ip, device_id=None):
        if not device_id:
            return 401, {"error": "Sign in to follow a report."}
        ticket_id = doc.get("id")
        if not isinstance(ticket_id, int) or isinstance(ticket_id, bool):
            raise Invalid("Choose a report.")
        votes = self.tickets.vote(ticket_id, device_id)
        if votes is None:
            return 409, {"error": "That report is closed or no longer there."}
        return 200, {"ok": True, "votes": votes}

    def ticket_comment(self, doc, ip, device_id=None):
        if not device_id:
            return 401, {"error": "Sign in to comment."}
        ticket_id, body = doc.get("id"), doc.get("body")
        if not isinstance(ticket_id, int) or isinstance(ticket_id, bool) or not isinstance(body, str):
            raise Invalid("Choose a report and write a comment.")
        body = " ".join(body.split())
        if not body or len(body) > COMMENT_MAX or not body.isprintable():
            raise Invalid(f"A comment is 1 to {COMMENT_MAX} characters.")
        if not self.tickets.comment(ticket_id, device_id, body):
            return 409, {"error": "That report is closed or no longer there."}
        return 200, {"ok": True}

    def ticket_seen(self, doc, ip, device_id=None):
        if not device_id:
            return 401, {"error": "Sign in first."}
        self.tickets.mark_seen(device_id)
        return 200, {"ok": True}

    def unsubscribe(self, doc, ip, device_id=None):
        with self.store.transaction() as data:
            sid, found = self._find(data, doc)
            if found:
                del data["subs"][sid]
        return 200, {"ok": True}


# ---------------------------------------------------------------- the notifier

def read_status(now):
    """The current {id: state} from public.json, or None when the file is missing, unreadable or stale."""
    try:
        doc = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        when = dt.datetime.fromisoformat(doc["generated"].replace("Z", "+00:00"))
        cards = {c["id"]: c["state"] for c in doc["services"]}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if when > now + FUTURE_SLACK or now - when > STALE:
        return None
    return cards


def events_for(previous, current):
    """[(id, kind)] for cards whose state changed in a way worth telling someone about."""
    found = []
    for cid, state in current.items():
        before = previous.get(cid)
        if before is None or before == state:
            continue
        if state == "down":
            found.append((cid, "down"))
        elif state == "problems":
            found.append((cid, "problems"))
        elif state == "working" and before in ("down", "problems"):
            found.append((cid, "recovered"))
    return found


def wanted(prefs, cid, kind):
    return kind in prefs["states"] and (prefs["services"] == "all" or cid in prefs["services"])


def messages(events, names):
    """Notifications for one device: single alerts, or one summary when GROUP_FROM or more of a kind arrive together."""
    words = {"down": ("{} is down", "{} services are down", "Tap to see the page."),
             "problems": ("{} is having problems", "{} services are having problems", "Try it anyway. Tap for details."),
             "recovered": ("{} is back up", "{} services are back up", "It is working again.")}
    out = []
    for kind in STATE_CHOICES:
        ids = [cid for cid, k in events if k == kind]
        single, many, body = words[kind]
        label = lambda cid: names.get(cid, {}).get("name", cid)
        urgency = "high" if kind == "down" else "normal"
        if len(ids) >= GROUP_FROM:
            shown = ", ".join(label(c) for c in ids[:5]) + (" and more" if len(ids) > 5 else "")
            out.append(({"title": many.format(len(ids)), "body": shown, "tag": f"group-{kind}", "url": "./"}, urgency))
        else:
            for cid in ids:
                page = names.get(cid, {}).get("page") or "./"
                out.append(({"title": single.format(label(cid)), "body": body, "tag": cid, "url": page}, urgency))
    return out


def summary(prefs, current, names):
    """What is still wrong, for a device coming out of quiet hours; None when nothing is."""
    kinds = {"down": "down", "problems": "problems"}
    bad = [cid for cid, state in sorted(current.items())
           if state in kinds and wanted(prefs, cid, kinds[state])]
    if not bad:
        return None
    shown = ", ".join(names.get(c, {}).get("name", c) for c in bad[:5]) + (" and more" if len(bad) > 5 else "")
    return {"title": "Still not working", "body": shown, "tag": "summary", "url": "./"}


def notify(now=None, sender=deliver, key=None, store=None, state_dir=None):
    """One notifier run. Returns a short report for the journal."""
    now = now or dt.datetime.now(dt.timezone.utc)
    store, state_dir = store or Store(STATE), Path(state_dir or STATE)
    current = read_status(now)
    if current is None:
        return "status file missing or stale; nothing to do"
    names = load_services()
    state_file = state_dir / "state.json"
    try:
        previous = json.loads(state_file.read_text(encoding="utf-8")).get("cards", {})
        first_run = False
    except (OSError, ValueError):
        previous, first_run = {}, True
    seen = dict(previous)
    for cid, state in current.items():
        if state in ("working", "problems", "down"):   # maintenance and unknown never change what we believe
            seen[cid] = state
    changes = [] if first_run else events_for(previous, {c: s for c, s in current.items() if s in ("working", "problems", "down")})
    write_json(state_file, {"cards": seen, "updated": now.isoformat(timespec="seconds")})

    subs = store.read()["subs"]
    sent, gone, held_set, held_clear = 0, [], [], []
    for sid, sub in subs.items():
        prefs = sub["prefs"]
        mine = [(c, k) for c, k in changes if wanted(prefs, c, k)]
        quiet = in_quiet(prefs.get("quiet"), now)
        queue = []
        if quiet:
            if mine and not sub.get("held"):
                held_set.append(sid)
            continue
        if sub.get("held"):
            note = summary(prefs, seen, names)
            held_clear.append(sid)
            if note:
                queue.append((note, "normal"))
        queue += messages(mine, names)
        for message, urgency in queue:
            try:
                sender(sub, message, key, urgency=urgency)
                sent += 1
            except Gone:
                gone.append(sid)
                break
            except DeliveryError as error:
                print(f"delivery to {sid} failed: {error}")
    if gone or held_set or held_clear:
        with store.transaction() as data:
            for sid in gone:
                data["subs"].pop(sid, None)
            for sid in held_set:
                if sid in data["subs"]:
                    data["subs"][sid]["held"] = True
            for sid in held_clear:
                if sid in data["subs"]:
                    data["subs"][sid]["held"] = False
    return (f"{'first run, state recorded' if first_run else f'{len(changes)} change(s)'}; "
            f"{sent} notification(s) sent, {len(gone)} expired, {len(held_set)} held for quiet hours")


# ---------------------------------------------------------------- server and commands

class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def make_handler(api):
    class Handler(BaseHTTPRequestHandler):
        timeout = 10
        server_version = "home-push"
        sys_version = ""

        def log_message(self, *args):   # no addresses or bodies in the journal
            pass

        def _ip(self):
            return self.headers.get("X-Forwarded-For", "local").split(",")[-1].strip() or "local"

        def _answer(self, status, doc, extra=None):
            raw = json.dumps(doc).encode()
            self.send_response(status)
            for name, value in (extra or {}).items():
                for each in (value if isinstance(value, list) else [value]):
                    self.send_header(name, each)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(raw)

        def _run(self, method):
            body = b""
            if method == "POST":
                try:
                    size = int(self.headers.get("Content-Length", ""))
                except ValueError:
                    return self._answer(411, {"error": "Content-Length is required."})
                if size < 0 or size > MAX_BODY:
                    return self._answer(413, {"error": "That request is too large."})
                body = self.rfile.read(size)
            path = urllib.parse.urlsplit(self.path).path
            if path.startswith("/auth/"):
                return self._answer(*api.auth(method, path, body, self._ip(), self.headers))
            self._answer(*api.handle(method, path, body, self._ip(), self.headers))

        def do_GET(self):
            self._run("GET")

        def do_POST(self):
            self._run("POST")

    return Handler


def read_code(conf=None):
    try:
        return (conf or CONF).joinpath("code").read_text(encoding="utf-8").strip().lower()
    except OSError:
        return ""


def serve():
    code = read_code()
    if not code:
        print("no /etc/dvara-push/code; refusing to start", file=sys.stderr)
        return 1
    api = Api(Store(STATE), load_key(), code)
    try:
        api.tickets.import_inbox(STATE / "inbox.jsonl", api.services())   # earlier help messages become closed tickets, once
    except (OSError, sqlite3.Error):
        pass
    SOCKET.parent.mkdir(parents=True, exist_ok=True)
    SOCKET.unlink(missing_ok=True)
    with Server(str(SOCKET), make_handler(api)) as server:
        os.chmod(SOCKET, 0o666)   # reachable only through the folder; Caddy connects as root inside its container
        print(f"home-push {VERSION} listening on {SOCKET}", flush=True)
        server.serve_forever()
    return 0


def announce(kind, title, body, store=None, sender=deliver, key=None, now=None):
    """Send a message from the admin to every device that opted in to this kind. Devices in quiet hours are skipped,
    because a message from the admin is not urgent and is not held. Returns (sent, skipped for quiet hours, expired)."""
    if kind not in NOTICE_CHOICES:
        raise Invalid("Kind must be one of: " + ", ".join(NOTICE_CHOICES))
    store = store or Store(STATE)
    key = key or load_key()
    now = now or dt.datetime.now(dt.timezone.utc)
    payload = {"title": title[:80], "body": body[:200], "tag": f"notice-{kind}", "url": "./"}
    sent = quiet_skipped = 0
    gone = []
    for sid, sub in store.read()["subs"].items():
        prefs = sub.get("prefs") or {}
        if kind not in (prefs.get("notices") or []):
            continue
        if in_quiet(prefs.get("quiet"), now):
            quiet_skipped += 1
            continue
        try:
            sender(sub, payload, key)
            sent += 1
        except Gone:
            gone.append(sid)
        except DeliveryError:
            pass
    if gone:
        with store.transaction() as data:
            for sid in gone:
                data["subs"].pop(sid, None)
    return sent, quiet_skipped, len(gone)


NOTICE_FOR_TYPE = {"New": "service", "Planned maintenance": "service", "Removed": "service", "Changed": "software", "Fixed": "software"}
CHANGE_WINDOW_DAYS = 7


def read_changes(path=None):
    """Entries from the site's changelog (changes.json, written by the site build), each with the notice kind it belongs to."""
    path = Path(path) if path else SERVICES_FILE.parent / "changes.json"
    try:
        listed = json.loads(path.read_text(encoding="utf-8"))["changes"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [c for c in listed if isinstance(c, dict) and c.get("id") and c.get("date") and c.get("notice") in NOTICE_CHOICES]


def notify_changes(now=None, sender=deliver, key=None, store=None, state_dir=None, changes_file=None):
    """Tell opted-in devices about changelog entries. Each (entry, device) pair is sent once.
    A device in quiet hours gets it when quiet hours end. Entries older than a week, or dated before the device
    turned alerts on, are not sent. The first run only records what already exists, so nothing old is announced."""
    now = now or dt.datetime.now(dt.timezone.utc)
    store, state_dir = store or Store(STATE), Path(state_dir or STATE)
    changes = read_changes(changes_file)
    if not changes:
        return "no changelog entries to announce"
    names = load_services()
    state_file = state_dir / "announced.json"
    try:
        done = json.loads(state_file.read_text(encoding="utf-8")).get("sent", {})
        first_run = False
    except (OSError, ValueError):
        done, first_run = {}, True
    today = now.date()
    sent, gone = 0, []
    for entry in changes:
        try:
            when = dt.date.fromisoformat(entry["date"])
        except ValueError:
            continue
        if when > today:
            continue
        delivered = done.setdefault(entry["id"], [])
        if first_run:
            delivered.append("*")
            continue
        if "*" in delivered or (today - when).days > CHANGE_WINDOW_DAYS:
            continue
        service = names.get(entry.get("service"), {}).get("name") or ("Everything" if entry.get("service") in ("All", None) else entry["service"])
        action = entry.get("action") or ""
        body = str(entry.get("what", ""))[:160] + (f" {action}" if action and action.lower() != "nothing" else "")
        payload = {"title": f"{entry.get('type', 'Update')}: {service}"[:80], "body": body[:200], "tag": f"notice-{entry['notice']}", "url": "./#changes"}
        for sid, sub in store.read()["subs"].items():
            prefs = sub.get("prefs") or {}
            if sid in delivered or entry["notice"] not in (prefs.get("notices") or []) or in_quiet(prefs.get("quiet"), now):
                continue
            if (sub.get("created") or "")[:10] > entry["date"]:      # turned on after this happened
                delivered.append(sid)
                continue
            try:
                (sender)(sub, payload, key or load_key())
                delivered.append(sid)
                sent += 1
            except Gone:
                gone.append(sid)
                delivered.append(sid)
            except DeliveryError:
                pass
    for stale in [i for i in done if i not in {c["id"] for c in changes}]:
        del done[stale]
    write_json(state_file, {"sent": done, "updated": now.isoformat(timespec="seconds")})
    if gone:
        with store.transaction() as data:
            for sid in gone:
                data["subs"].pop(sid, None)
    return f"{sent} changelog notice(s) sent" + (" (first run: existing entries recorded, none sent)" if first_run else "")


def describe(sub):
    prefs = sub["prefs"]
    quiet = prefs.get("quiet")
    services = "all" if prefs["services"] == "all" else ",".join(prefs["services"])
    hours = f"quiet {quiet['start']}-{quiet['end']} {quiet['tz']}" if quiet else "no quiet hours"
    role = "ADMIN | " if sub.get("admin") else ""
    notices = f" | notices: {','.join(prefs['notices'])}" if prefs.get("notices") else ""
    return f"{role}{prefs.get('label') or '(no name)'} | {','.join(prefs['states']) or 'no status alerts'} | {services} | {hours}{notices}"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    command = argv[0] if argv else ""
    if command == "--version":
        print(f"home-push {VERSION}")
    elif command == "serve":
        return serve()
    elif command == "notify":
        print(notify(key=load_key()))
        print(notify_changes(key=load_key()))
    elif command == "set-password":
        return set_password_cli()
    elif command == "genkey":
        print("created" if genkey() else "already exists")
    elif command == "list":
        subs = Store(STATE).read()["subs"]
        for sid, sub in sorted(subs.items(), key=lambda kv: kv[1].get("created", "")):
            print(f"{sid}  {sub.get('created', '')[:10]}  {describe(sub)}")
        print(f"{len(subs)} subscription(s)")
    elif command == "admin" and len(argv) in (2, 3) and argv[-1] != "":
        turn_off = len(argv) == 3 and argv[2] == "off"
        if len(argv) == 3 and not turn_off:
            print(__doc__, file=sys.stderr)
            return 2
        with Store(STATE).transaction() as data:
            sub = data["subs"].get(argv[1])
            if sub:
                sub["admin"] = not turn_off
        print(("admin set" if not turn_off else "admin cleared") if sub else "no such id")
        return 0 if sub else 1
    elif command == "inbox":
        count = int(argv[1]) if len(argv) == 2 and argv[1].isdigit() else 20
        try:
            lines = (STATE / "inbox.jsonl").read_text(encoding="utf-8").splitlines()[-count:]
        except OSError:
            lines = []
        for line in lines:
            item = json.loads(line)
            who = f" ({item.get('name', '')}{', on ' + item['device'] if item.get('device') else ''})" if item.get("name") or item.get("device") else ""
            reach = f"  [reach: {item['contact']}]" if item.get("contact") else ""
            print(f"{item['when'][:16].replace('T', ' ')}Z  {item['app']}  {HELP_KINDS.get(item['kind'], item['kind'])}{who}  {item['message']}{reach}")
        print(f"{len(lines)} message(s)")
    elif command == "tickets":
        shown = Tickets(STATE).admin_list(argv[1] if len(argv) == 2 else None)
        for row in shown:
            who = f" ({row['who']}{', ' + row['device'] if row['device'] else ''})" if row["who"] or row["device"] else ""
            reach = f" [reach: {row['contact']}]" if row["contact"] else ""
            print(f"#{row['id']}  {TICKET_STATUSES[row['status']]:<16} {row['title']}{who}  +{row['votes']}, {row['comments']} comment(s){reach}")
            if row["message"]:
                print(f"      {row['message']}")
        print(f"{len(shown)} ticket(s)")
    elif command == "ticket" and len(argv) >= 3 and argv[1].isdigit() and argv[2] in ("status", "reply", "notes") and len(argv) >= 4:
        tickets, number = Tickets(STATE), int(argv[1])
        row = tickets.get(number)
        if not row:
            print("no such ticket", file=sys.stderr)
            return 1
        try:
            if argv[2] == "status":
                done = tickets.set_status(number, argv[3])
                title, text = f"{row['title']}", f"Status: {TICKET_STATUSES[argv[3]]}"
            elif argv[2] == "reply":
                done = tickets.reply(number, " ".join(argv[3:]))
                title, text = f"The admin replied: {row['title']}", " ".join(argv[3:])
            else:
                print("saved" if tickets.set_notes(number, " ".join(argv[3:])) else "no such ticket")
                return 0
        except Invalid as error:
            print(error, file=sys.stderr)
            return 2
        sent = tell_followers(tickets, number, title, text, key=load_key()) if done and not (argv[2] == "status" and argv[3] == "dismissed") else 0
        print(f"done; told {sent} device(s)")
    elif command == "announce" and len(argv) == 4:
        try:
            sent, quiet, gone = announce(argv[1], argv[2], argv[3])
        except Invalid as error:
            print(error, file=sys.stderr)
            return 2
        print(f"sent to {sent} device(s); {quiet} skipped for quiet hours; {gone} expired")
    elif command == "devices":
        found = Gate().devices()
        for did, d in sorted(found.items(), key=lambda kv: kv[1].get("created", "")):
            flag = "  REVOKED" if d.get("revoked") else ""
            print(f"{did}  {d.get('created', '')[:10]}  {d.get('name', '')} / {d.get('device', '')}{flag}")
        print(f"{len(found)} device(s)")
    elif command == "revoke" and len(argv) == 2:
        done = Gate().revoke(argv[1])
        print("revoked: that device must sign in again" if done else "no such id")
        return 0 if done else 1
    elif command == "remove" and len(argv) == 2:
        with Store(STATE).transaction() as data:
            removed = data["subs"].pop(argv[1], None)
        print("removed" if removed else "no such id")
        return 0 if removed else 1
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
