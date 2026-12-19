import datetime as dt
import http.client
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ops" / "droplet"))
import home_push as push  # noqa: E402

try:
    import http_ece
except ImportError:  # the reference decryptor is optional; the independent check below is skipped without it
    http_ece = None

NOW = dt.datetime(2026, 12, 19, 18, 0, tzinfo=dt.timezone.utc)   # 13:00 in Toronto
ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc123"
SERVICES = {"services": [{"id": "jellyfin", "name": "Jellyfin", "page": "app-jellyfin.html"},
                         {"id": "navidrome", "name": "Navidrome", "page": "app-navidrome.html"},
                         {"id": "seerr", "name": "Seerr", "page": "app-seerr.html"},
                         {"id": "immich", "name": "Immich", "page": "app-immich.html"}]}


def device(endpoint=ENDPOINT):
    """A browser's side of a push subscription: its private key and the JSON the page would send."""
    private = ec.generate_private_key(ec.SECP256R1())
    auth = os.urandom(16)
    sub = {"endpoint": endpoint, "keys": {"p256dh": push.b64e(push.point_bytes(private.public_key())),
                                          "auth": push.b64e(auth)}}
    return private, auth, sub


def decrypt(body, private, auth):
    """Browser-side decryption of an aes128gcm push body (RFC 8291), written separately from encrypt()."""
    salt, idlen = body[:16], body[20]
    as_public, sealed = body[21:21 + idlen], body[21 + idlen:]
    ua_public = push.point_bytes(private.public_key())
    shared = private.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public))
    ikm = HKDF(hashes.SHA256(), 32, auth, b"WebPush: info\x00" + ua_public + as_public).derive(shared)
    cek = HKDF(hashes.SHA256(), 16, salt, b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(hashes.SHA256(), 12, salt, b"Content-Encoding: nonce\x00").derive(ikm)
    plain = AESGCM(cek).decrypt(nonce, sealed, None)
    assert plain.endswith(b"\x02")
    return plain[:-1]


class CryptoTest(unittest.TestCase):
    def test_encrypt_round_trip(self):
        private, auth, sub = device()
        body = push.encrypt(b'{"title":"Hi"}', push.b64d(sub["keys"]["p256dh"]), auth)
        self.assertEqual(decrypt(body, private, auth), b'{"title":"Hi"}')

    @unittest.skipIf(http_ece is None, "http_ece not installed")
    def test_reference_library_can_read_our_message(self):
        private, auth, sub = device()
        body = push.encrypt("Down: Jellyfin".encode(), push.b64d(sub["keys"]["p256dh"]), auth)
        plain = http_ece.decrypt(body, private_key=private, auth_secret=auth, version="aes128gcm")
        self.assertEqual(plain, b"Down: Jellyfin")

    def test_message_has_the_standard_header(self):
        _, auth, sub = device()
        body = push.encrypt(b"x", push.b64d(sub["keys"]["p256dh"]), auth)
        self.assertEqual(int.from_bytes(body[16:20], "big"), 4096)
        self.assertEqual(body[20], 65)
        self.assertEqual(body[21], 4)   # uncompressed point

    def test_vapid_token_verifies(self):
        key = ec.generate_private_key(ec.SECP256R1())
        header = push.vapid_authorization(key, "https://fcm.googleapis.com/fcm/send/abc", now=1_800_000_000)
        token, pub = header[len("vapid t="):].split(", k=")
        head, claims, sig = token.split(".")
        self.assertEqual(json.loads(push.b64d(head)), {"typ": "JWT", "alg": "ES256"})
        body = json.loads(push.b64d(claims))
        self.assertEqual(body["aud"], "https://fcm.googleapis.com")
        self.assertEqual(body["sub"], push.SUBJECT)
        self.assertLessEqual(body["exp"] - 1_800_000_000, 24 * 3600)
        raw = push.b64d(sig)
        self.assertEqual(len(raw), 64)
        der = utils.encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
        key.public_key().verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
        self.assertEqual(push.b64d(pub), push.point_bytes(key.public_key()))

    def test_deliver_maps_push_service_answers(self):
        key = ec.generate_private_key(ec.SECP256R1())
        _, _, raw = device()
        sub = push.check_subscription(raw)

        class Opener:
            def __init__(self, code):
                self.code = code
                self.request = None

            def open(self, request, timeout=None):
                self.request = request
                if self.code >= 300:
                    import urllib.error
                    raise urllib.error.HTTPError(request.full_url, self.code, "x", {}, None)
                return type("R", (), {"close": lambda s: None})()

        ok = Opener(201)
        push.deliver(sub, {"title": "x"}, key, opener=ok)
        self.assertEqual(ok.request.get_header("Content-encoding"), "aes128gcm")
        self.assertTrue(ok.request.get_header("Authorization").startswith("vapid t="))
        for code in (404, 410):
            with self.assertRaises(push.Gone):
                push.deliver(sub, {"title": "x"}, key, opener=Opener(code))
        for code in (429, 500, 302):
            with self.assertRaises(push.DeliveryError):
                push.deliver(sub, {"title": "x"}, key, opener=Opener(code))


class ValidationTest(unittest.TestCase):
    def sub(self, **changes):
        _, _, raw = device()
        raw.update(changes)
        return raw

    def test_accepts_the_real_push_services(self):
        for endpoint in ("https://fcm.googleapis.com/fcm/send/x", "https://updates.push.services.mozilla.com/wpush/v2/x",
                         "https://web.push.apple.com/QAbC", "https://wns2-par02p.notify.windows.com/w/?token=x"):
            push.check_subscription(self.sub(endpoint=endpoint))

    def test_rejects_other_hosts_and_odd_urls(self):
        for endpoint in ("https://evil.example/x", "http://fcm.googleapis.com/x", "https://fcm.googleapis.com:8443/x",
                         "https://user:pw@fcm.googleapis.com/x", "https://fcm.googleapis.com.evil.example/x",
                         "https://127.0.0.1/x", "https://fcm.googleapis.com", "ftp://fcm.googleapis.com/x",
                         "https://fcm.googleapis.com/" + "a" * 900, 5, None):
            with self.assertRaises(push.Invalid, msg=str(endpoint)):
                push.check_subscription(self.sub(endpoint=endpoint))

    def test_rejects_bad_keys(self):
        good = self.sub()
        for keys in ({}, {"p256dh": "AAAA", "auth": good["keys"]["auth"]},
                     {"p256dh": good["keys"]["p256dh"], "auth": "AAAA"},
                     {"p256dh": push.b64e(b"\x04" + b"\x01" * 64), "auth": good["keys"]["auth"]},   # not on the curve
                     {"p256dh": "not base64 !!", "auth": good["keys"]["auth"]}):
            with self.assertRaises(push.Invalid):
                push.check_subscription({"endpoint": ENDPOINT, "keys": keys})
        with self.assertRaises(push.Invalid):
            push.check_subscription("nope")

    def test_prefs(self):
        ok = push.check_prefs({"states": ["recovered", "down"], "services": ["seerr", "jellyfin", "seerr"],
                               "quiet": {"start": "22:00", "end": "07:00", "tz": "America/Toronto"}, "label": " My phone "},
                              {"seerr", "jellyfin"})
        self.assertEqual(ok["states"], ["down", "recovered"])
        self.assertEqual(ok["services"], ["jellyfin", "seerr"])
        self.assertEqual(ok["label"], "My phone")
        self.assertEqual(push.check_prefs({"states": ["down"], "services": "all"})["quiet"], None)
        bad = [{"states": [], "services": "all"}, {"states": ["nope"], "services": "all"}, {"states": "down", "services": "all"},
               {"states": ["down"], "services": []}, {"states": ["down"], "services": ["../x"]},
               {"states": ["down"], "services": "all", "quiet": {"start": "22:00", "end": "22:00", "tz": "UTC"}},
               {"states": ["down"], "services": "all", "quiet": {"start": "25:00", "end": "07:00", "tz": "UTC"}},
               {"states": ["down"], "services": "all", "quiet": {"start": "22:00", "end": "07:00", "tz": "Mars/Base"}},
               {"states": ["down"], "services": "all", "label": "<script>"}, {"states": ["down"], "services": "all", "label": "x" * 31},
               None]
        for raw in bad:
            with self.assertRaises(push.Invalid, msg=str(raw)):
                push.check_prefs(raw, {"seerr"})
        with self.assertRaises(push.Invalid):
            push.check_prefs({"states": ["down"], "services": ["unknown"]}, {"seerr"})

    def test_quiet_hours_overnight_and_daytime_in_the_devices_zone(self):
        night = {"start": "22:00", "end": "07:00", "tz": "America/Toronto"}
        for utc_hour, expect in ((3, True), (11, True), (12, False), (18, False), (2, False), (4, True)):
            when = dt.datetime(2026, 12, 19, utc_hour, 30, tzinfo=dt.timezone.utc)
            local = when.astimezone(push.ZoneInfo("America/Toronto")).strftime("%H:%M")
            self.assertEqual(push.in_quiet(night, when), expect, f"{utc_hour}:30 UTC is {local} in Toronto")
        day = {"start": "09:00", "end": "17:00", "tz": "UTC"}
        self.assertTrue(push.in_quiet(day, dt.datetime(2026, 12, 19, 9, 0, tzinfo=dt.timezone.utc)))
        self.assertFalse(push.in_quiet(day, dt.datetime(2026, 12, 19, 17, 0, tzinfo=dt.timezone.utc)))
        self.assertFalse(push.in_quiet(None, NOW))


class EventTest(unittest.TestCase):
    def test_events(self):
        before = {"a": "working", "b": "working", "c": "down", "d": "problems", "e": "working", "f": "down"}
        after = {"a": "down", "b": "problems", "c": "working", "d": "working", "e": "working", "f": "problems", "g": "down"}
        self.assertEqual(sorted(push.events_for(before, after)),
                         [("a", "down"), ("b", "problems"), ("c", "recovered"), ("d", "recovered"), ("f", "problems")])

    def test_messages_group_three_or_more(self):
        names = {c: {"name": c.title(), "page": f"app-{c}.html"} for c in "abcdef"}
        one = push.messages([("a", "down")], names)
        self.assertEqual(one[0][0]["title"], "A is down")
        self.assertEqual(one[0][0]["url"], "app-a.html")
        self.assertEqual(one[0][1], "high")
        many = push.messages([(c, "down") for c in "abcdef"], names)
        self.assertEqual(len(many), 1)
        self.assertEqual(many[0][0]["title"], "6 services are down")
        self.assertIn("and more", many[0][0]["body"])
        mixed = push.messages([("a", "down"), ("b", "down"), ("c", "recovered")], names)
        self.assertEqual(len(mixed), 3)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.state = self.tmp / "state"
        self.store = push.Store(self.state)
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.sent = []
        self.fail = {}
        self.services_file = self.tmp / "services.json"
        self.services_file.write_text(json.dumps(SERVICES))
        self.status_file = self.tmp / "public.json"
        old = (push.STATUS_FILE, push.SERVICES_FILE)
        push.STATUS_FILE, push.SERVICES_FILE = self.status_file, self.services_file
        self.addCleanup(lambda: setattr(push, "STATUS_FILE", old[0]) or setattr(push, "SERVICES_FILE", old[1]))
        self.clock = [1000.0]
        self.api = push.Api(self.store, self.key, "maple tree", sender=self.sender, clock=lambda: self.clock[0])

    def sender(self, sub, message, key, urgency="normal"):
        error = self.fail.get(sub["endpoint"])
        if error:
            raise error
        self.sent.append((sub["endpoint"], message, urgency))

    def post(self, path, doc, ip="1.2.3.4"):
        return self.api.handle("POST", path, json.dumps(doc).encode(), ip)

    def add(self, endpoint, states=("down", "recovered"), services="all", quiet=None, label="", code="maple tree"):
        _, auth, sub = device(endpoint)
        prefs = {"states": list(states), "services": services, "quiet": quiet, "label": label}
        status, doc = self.post("/push/subscribe", {"code": code, "subscription": sub, "prefs": prefs})
        self.assertEqual(status, 200, doc)
        return {"endpoint": endpoint, "auth": sub["keys"]["auth"]}

    def write_status(self, cards, when=NOW):
        self.status_file.write_text(json.dumps({
            "version": 1, "generated": when.isoformat().replace("+00:00", "Z"), "maintenance": False,
            "services": [{"id": c, "state": s, "cause": ""} for c, s in cards.items()]}))

    def run_notify(self, when=NOW):
        return push.notify(now=when, sender=self.sender, key=self.key, store=self.store, state_dir=self.state)


class ApiTest(Fixture):
    def test_key_endpoint(self):
        status, doc = self.api.handle("GET", "/push/key", b"", "1.1.1.1")
        self.assertEqual(status, 200)
        self.assertEqual(push.b64d(doc["key"]), push.point_bytes(self.key.public_key()))

    def test_wrong_code_is_refused_and_locks_out_after_five(self):
        _, _, sub = device()
        prefs = {"states": ["down"], "services": "all"}
        for _ in range(5):
            self.assertEqual(self.post("/push/subscribe", {"code": "nope", "subscription": sub, "prefs": prefs})[0], 403)
        self.assertEqual(self.post("/push/subscribe", {"code": "maple tree", "subscription": sub, "prefs": prefs})[0], 429)
        self.assertEqual(self.post("/push/subscribe", {"code": "maple tree", "subscription": sub, "prefs": prefs}, ip="9.9.9.9")[0], 200)
        self.clock[0] += push.BAD_CODE_WINDOW + 1
        self.assertEqual(self.post("/push/subscribe", {"code": "maple tree", "subscription": sub, "prefs": prefs})[0], 200)

    def test_code_ignores_case_and_edge_spaces(self):
        self.add("https://fcm.googleapis.com/fcm/send/one", code="  Maple Tree ")

    def test_subscribe_stores_only_what_is_needed(self):
        self.add("https://fcm.googleapis.com/fcm/send/one", label="Hall tablet")
        saved = json.loads((self.state / "subscriptions.json").read_text())
        (entry,) = saved["subs"].values()
        self.assertEqual(set(entry), {"endpoint", "p256dh", "auth", "prefs", "created", "held", "admin"})
        self.assertEqual(entry["prefs"]["label"], "Hall tablet")
        self.assertEqual(oct((self.state / "subscriptions.json").stat().st_mode & 0o777), oct(0o600))

    def test_prefs_update_test_and_unsubscribe_need_the_devices_own_secret(self):
        me = self.add("https://fcm.googleapis.com/fcm/send/one")
        self.assertEqual(self.post("/push/prefs", me)[1]["prefs"]["states"], ["down", "recovered"])
        stranger = {**me, "auth": push.b64e(b"x" * 16)}
        for path in ("/push/prefs", "/push/test", "/push/unsubscribe"):
            status = self.post(path, stranger)[0]
            self.assertEqual(status, 404 if path != "/push/unsubscribe" else 200)
        self.assertEqual(len(self.store.read()["subs"]), 1)   # the stranger's unsubscribe did nothing
        self.assertEqual(self.post("/push/update", {**stranger, "prefs": {"states": ["down"], "services": "all"}})[0], 404)
        status, doc = self.post("/push/update", {**me, "prefs": {"states": ["problems"], "services": ["seerr"], "quiet": None}})
        self.assertEqual((status, doc["prefs"]["services"]), (200, ["seerr"]))
        self.assertEqual(self.post("/push/unsubscribe", me)[0], 200)
        self.assertEqual(self.store.read()["subs"], {})

    def test_test_notification_is_sent_and_rate_limited(self):
        me = self.add("https://fcm.googleapis.com/fcm/send/one")
        self.assertEqual(self.post("/push/test", me)[0], 200)
        self.assertEqual(self.sent[-1][1]["title"], "Test alert")
        self.assertEqual(self.post("/push/test", me)[0], 429)
        self.clock[0] += push.TEST_GAP + 1
        self.fail[me["endpoint"]] = push.DeliveryError("503")
        self.assertEqual(self.post("/push/test", me)[0], 502)
        self.clock[0] += push.TEST_GAP + 1
        self.fail[me["endpoint"]] = push.Gone("410")
        self.assertEqual(self.post("/push/test", me)[0], 410)
        self.assertEqual(self.store.read()["subs"], {})

    def test_cap_on_subscriptions_but_existing_device_can_resubscribe(self):
        for n in range(push.MAX_SUBSCRIPTIONS):
            self.add(f"https://fcm.googleapis.com/fcm/send/d{n}")
        _, _, extra = device("https://fcm.googleapis.com/fcm/send/extra")
        prefs = {"states": ["down"], "services": "all"}
        self.assertEqual(self.post("/push/subscribe", {"code": "maple tree", "subscription": extra, "prefs": prefs})[0], 409)
        self.add("https://fcm.googleapis.com/fcm/send/d0")   # same device again: allowed
        self.assertEqual(len(self.store.read()["subs"]), push.MAX_SUBSCRIPTIONS)

    def test_unknown_service_and_bad_requests(self):
        _, _, sub = device()
        bad = {"code": "maple tree", "subscription": sub, "prefs": {"states": ["down"], "services": ["ghost"]}}
        self.assertEqual(self.post("/push/subscribe", bad)[0], 400)
        self.assertEqual(self.api.handle("POST", "/push/subscribe", b"not json", "1.1.1.1")[0], 400)
        self.assertEqual(self.api.handle("POST", "/push/subscribe", b"[1]", "1.1.1.1")[0], 400)
        self.assertEqual(self.api.handle("GET", "/push/subscribe", b"", "1.1.1.1")[0], 405)
        self.assertEqual(self.api.handle("POST", "/push/nothing", b"{}", "1.1.1.1")[0], 404)

    def test_general_rate_limit(self):
        for _ in range(push.RATE_PER_MINUTE):
            self.assertEqual(self.api.handle("GET", "/push/key", b"", "5.5.5.5")[0], 200)
        self.assertEqual(self.api.handle("GET", "/push/key", b"", "5.5.5.5")[0], 429)
        self.clock[0] += 61
        self.assertEqual(self.api.handle("GET", "/push/key", b"", "5.5.5.5")[0], 200)


class NotifyTest(Fixture):
    def test_first_run_records_state_and_sends_nothing(self):
        self.add("https://fcm.googleapis.com/fcm/send/one")
        self.write_status({"jellyfin": "down", "seerr": "working"})
        self.assertIn("first run", self.run_notify())
        self.assertEqual(self.sent, [])

    def test_down_and_back_up_reach_only_the_devices_that_asked(self):
        self.add("https://fcm.googleapis.com/fcm/send/all")                                   # down + recovered, everything
        self.add("https://fcm.googleapis.com/fcm/send/downonly", states=("down",))
        self.add("https://fcm.googleapis.com/fcm/send/seerronly", services=["seerr"])
        self.add("https://fcm.googleapis.com/fcm/send/problems", states=("problems",))
        self.write_status({"jellyfin": "working", "seerr": "working"})
        self.run_notify()
        self.write_status({"jellyfin": "down", "seerr": "working"}, NOW + dt.timedelta(minutes=5))
        self.run_notify(NOW + dt.timedelta(minutes=5))
        who = sorted(e.rsplit("/", 1)[1] for e, _, _ in self.sent)
        self.assertEqual(who, ["all", "downonly"])
        title = self.sent[0][1]
        self.assertEqual((title["title"], title["url"], self.sent[0][2]), ("Jellyfin is down", "app-jellyfin.html", "high"))
        self.sent.clear()
        self.run_notify(NOW + dt.timedelta(minutes=6))         # same state again: silence
        self.assertEqual(self.sent, [])
        self.write_status({"jellyfin": "working", "seerr": "working"}, NOW + dt.timedelta(minutes=10))
        self.run_notify(NOW + dt.timedelta(minutes=10))
        self.assertEqual([m["title"] for _, m, _ in self.sent], ["Jellyfin is back up"])
        self.assertEqual(self.sent[0][0].rsplit("/", 1)[1], "all")

    def test_having_problems_is_only_sent_to_those_who_chose_it(self):
        self.add("https://fcm.googleapis.com/fcm/send/p", states=("problems",))
        self.add("https://fcm.googleapis.com/fcm/send/d", states=("down",))
        self.write_status({"seerr": "working"})
        self.run_notify()
        self.write_status({"seerr": "problems"}, NOW + dt.timedelta(minutes=5))
        self.run_notify(NOW + dt.timedelta(minutes=5))
        self.assertEqual([e.rsplit("/", 1)[1] for e, _, _ in self.sent], ["p"])
        self.assertEqual(self.sent[0][1]["title"], "Seerr is having problems")

    def test_unknown_and_maintenance_never_trigger_or_clear_alerts(self):
        self.add("https://fcm.googleapis.com/fcm/send/one")
        self.write_status({"seerr": "down"})
        self.run_notify()
        for state in ("unknown", "maintenance"):
            self.write_status({"seerr": state}, NOW + dt.timedelta(minutes=5))
            self.run_notify(NOW + dt.timedelta(minutes=5))
        self.write_status({"seerr": "working"}, NOW + dt.timedelta(minutes=10))
        self.run_notify(NOW + dt.timedelta(minutes=10))
        self.assertEqual([m["title"] for _, m, _ in self.sent], ["Seerr is back up"])   # still known as down through the gap

    def test_stale_or_missing_status_does_nothing(self):
        self.add("https://fcm.googleapis.com/fcm/send/one")
        self.assertIn("nothing to do", self.run_notify())
        self.write_status({"seerr": "working"}, NOW - dt.timedelta(minutes=30))
        self.assertIn("nothing to do", self.run_notify())
        self.assertFalse((self.state / "state.json").exists())

    def test_several_failures_at_once_become_one_notification(self):
        self.add("https://fcm.googleapis.com/fcm/send/one")
        up = {c: "working" for c in ("jellyfin", "navidrome", "seerr", "immich")}
        self.write_status(up)
        self.run_notify()
        self.write_status({**up, "jellyfin": "down", "navidrome": "down", "seerr": "down"}, NOW + dt.timedelta(minutes=5))
        self.run_notify(NOW + dt.timedelta(minutes=5))
        self.assertEqual([m["title"] for _, m, _ in self.sent], ["3 services are down"])
        self.assertEqual(self.sent[0][1]["body"], "Jellyfin, Navidrome, Seerr")

    def test_quiet_hours_hold_alerts_then_summarise_what_is_still_wrong(self):
        night = {"start": "22:00", "end": "07:00", "tz": "America/Toronto"}
        self.add("https://fcm.googleapis.com/fcm/send/q", quiet=night)
        self.add("https://fcm.googleapis.com/fcm/send/awake")
        t0 = dt.datetime(2026, 12, 20, 4, 0, tzinfo=dt.timezone.utc)     # 23:00 Toronto, quiet
        self.write_status({"jellyfin": "working", "seerr": "working"}, t0)
        self.run_notify(t0)
        t1 = t0 + dt.timedelta(minutes=5)
        self.write_status({"jellyfin": "down", "seerr": "working"}, t1)
        self.run_notify(t1)
        self.assertEqual([e.rsplit("/", 1)[1] for e, _, _ in self.sent], ["awake"])
        self.assertTrue(list(self.store.read()["subs"].values())[0]["held"] or any(s["held"] for s in self.store.read()["subs"].values()))
        self.sent.clear()
        t2 = dt.datetime(2026, 12, 20, 12, 5, tzinfo=dt.timezone.utc)    # 07:05 Toronto, quiet is over
        self.write_status({"jellyfin": "down", "seerr": "working"}, t2)
        self.run_notify(t2)
        self.assertEqual([(e.rsplit("/", 1)[1], m["title"], m["body"]) for e, m, _ in self.sent],
                         [("q", "Still not working", "Jellyfin")])
        self.assertFalse(any(s["held"] for s in self.store.read()["subs"].values()))
        self.sent.clear()
        self.run_notify(t2 + dt.timedelta(minutes=1))
        self.assertEqual(self.sent, [])

    def test_quiet_hours_that_fixed_themselves_send_nothing_afterwards(self):
        night = {"start": "22:00", "end": "07:00", "tz": "America/Toronto"}
        self.add("https://fcm.googleapis.com/fcm/send/q", quiet=night)
        t0 = dt.datetime(2026, 12, 20, 4, 0, tzinfo=dt.timezone.utc)
        self.write_status({"jellyfin": "working"}, t0)
        self.run_notify(t0)
        for minutes, state in ((5, "down"), (10, "working")):
            self.write_status({"jellyfin": state}, t0 + dt.timedelta(minutes=minutes))
            self.run_notify(t0 + dt.timedelta(minutes=minutes))
        t2 = dt.datetime(2026, 12, 20, 12, 5, tzinfo=dt.timezone.utc)
        self.write_status({"jellyfin": "working"}, t2)
        self.run_notify(t2)
        self.assertEqual(self.sent, [])
        self.assertFalse(any(s["held"] for s in self.store.read()["subs"].values()))

    def test_expired_subscriptions_are_removed_and_other_failures_kept(self):
        self.add("https://fcm.googleapis.com/fcm/send/dead")
        self.add("https://fcm.googleapis.com/fcm/send/flaky")
        self.add("https://fcm.googleapis.com/fcm/send/fine")
        self.write_status({"seerr": "working"})
        self.run_notify()
        self.fail["https://fcm.googleapis.com/fcm/send/dead"] = push.Gone("410")
        self.fail["https://fcm.googleapis.com/fcm/send/flaky"] = push.DeliveryError("500")
        self.write_status({"seerr": "down"}, NOW + dt.timedelta(minutes=5))
        self.run_notify(NOW + dt.timedelta(minutes=5))
        left = sorted(s["endpoint"].rsplit("/", 1)[1] for s in self.store.read()["subs"].values())
        self.assertEqual(left, ["fine", "flaky"])


class NoticeTest(Fixture):
    def add_notices(self, endpoint, notices, states=("down",), quiet=None):
        _, auth, sub = device(endpoint)
        prefs = {"states": list(states), "notices": list(notices), "services": "all", "quiet": quiet, "label": ""}
        status, doc = self.post("/push/subscribe", {"code": "maple tree", "subscription": sub, "prefs": prefs})
        self.assertEqual(status, 200, doc)
        return doc

    def test_notices_are_opt_in_and_a_device_may_want_only_notices(self):
        doc = self.add_notices("https://fcm.googleapis.com/fcm/send/a", ["software"], states=())
        self.assertEqual(doc["prefs"]["notices"], ["software"])
        self.assertEqual(doc["prefs"]["states"], [])
        self.assertEqual(push.check_prefs({"states": ["down"], "services": "all"})["notices"], [])   # none unless chosen

    def test_a_device_with_nothing_chosen_or_an_unknown_kind_is_refused(self):
        for raw in ({"states": [], "notices": [], "services": "all"}, {"states": ["down"], "notices": ["spam"], "services": "all"},
                    {"states": ["down"], "notices": "software", "services": "all"}):
            with self.assertRaises(push.Invalid):
                push.check_prefs(raw)

    def announce(self, kind, **kw):
        return push.announce(kind, "Title", "Body text", store=self.store, sender=self.sender, key=self.key, **kw)

    def test_announce_reaches_only_devices_that_chose_that_kind(self):
        self.add_notices("https://fcm.googleapis.com/fcm/send/a", ["service", "software"])
        self.add_notices("https://fcm.googleapis.com/fcm/send/b", ["other"])
        self.add_notices("https://fcm.googleapis.com/fcm/send/c", [])
        self.assertEqual(self.announce("software")[0], 1)
        self.assertEqual([s[0] for s in self.sent], ["https://fcm.googleapis.com/fcm/send/a"])
        self.assertEqual(self.sent[0][1]["title"], "Title")
        self.assertEqual(self.announce("other")[0], 1)
        with self.assertRaises(push.Invalid):
            self.announce("everything")

    def test_announce_skips_quiet_hours_and_drops_expired_devices(self):
        quiet = {"start": "22:00", "end": "07:00", "tz": "UTC"}
        self.add_notices("https://fcm.googleapis.com/fcm/send/a", ["other"], quiet=quiet)
        self.add_notices("https://fcm.googleapis.com/fcm/send/b", ["other"])
        night = dt.datetime(2026, 12, 18, 23, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(self.announce("other", now=night), (1, 1, 0))
        self.fail["https://fcm.googleapis.com/fcm/send/b"] = push.Gone("gone")
        self.assertEqual(self.announce("other", now=night.replace(hour=12)), (1, 0, 1))
        self.assertEqual(len(self.store.read()["subs"]), 1)

    def test_describe_lists_notices(self):
        self.add_notices("https://fcm.googleapis.com/fcm/send/a", ["service"], states=())
        sub = next(iter(self.store.read()["subs"].values()))
        self.assertIn("notices: service", push.describe(sub))
        self.assertIn("no status alerts", push.describe(sub))


class ChangelogNoticeTest(NoticeTest):
    DAY = dt.datetime(2026, 12, 20, 14, 0, tzinfo=dt.timezone.utc)

    def setUp(self):
        super().setUp()
        self.changes = self.tmp / "changes.json"
        self.state.mkdir(parents=True, exist_ok=True)

    def write(self, *rows):
        self.changes.write_text(json.dumps({"changes": list(rows)}))

    def row(self, id, notice="software", date="2026-12-20", service="jellyfin", type="Changed", what="Jellyfin updated.", action="Nothing"):
        return {"id": id, "date": date, "service": service, "type": type, "what": what, "action": action, "notice": notice}

    def run_changes(self, now=None):
        return push.notify_changes(now=now or self.DAY, sender=self.sender, key=self.key, store=self.store,
                                   state_dir=self.state, changes_file=self.changes)

    def test_first_run_records_old_entries_without_sending(self):
        self.add_notices("https://fcm.googleapis.com/fcm/send/a", ["software"])
        self.write(self.row("old1"))
        self.assertIn("first run", self.run_changes())
        self.assertEqual(self.sent, [])
        self.run_changes()
        self.assertEqual(self.sent, [])                      # still nothing: it was recorded as already announced

    def test_a_new_entry_goes_once_to_devices_that_chose_its_kind(self):
        self.add_notices("https://fcm.googleapis.com/fcm/send/a", ["software"])
        self.add_notices("https://fcm.googleapis.com/fcm/send/b", ["service"])
        self.write()
        self.write(self.row("seed", date="2026-12-01"))
        self.run_changes()                                   # first run seeds
        self.write(self.row("seed", date="2026-12-01"), self.row("new1"), self.row("new2", notice="service", type="Planned maintenance", what="Off at night.", action="Nothing needed."))
        self.assertIn("2 changelog", self.run_changes())
        by_device = {s[0][-1]: s[1] for s in self.sent}
        self.assertEqual(by_device["a"]["title"], "Changed: Jellyfin")
        self.assertEqual(by_device["a"]["body"], "Jellyfin updated.")
        self.assertIn("Nothing needed.", by_device["b"]["body"])
        self.run_changes()
        self.assertEqual(len(self.sent), 2)                  # never twice

    def test_quiet_hours_delay_it_and_future_dates_wait(self):
        quiet = {"start": "09:00", "end": "17:00", "tz": "UTC"}
        self.add_notices("https://fcm.googleapis.com/fcm/send/a", ["software"], quiet=quiet)
        self.write(self.row("seed", date="2026-12-01"))
        self.run_changes()
        self.write(self.row("seed", date="2026-12-01"), self.row("now1"), self.row("later", date="2026-12-25"))
        self.run_changes()
        self.assertEqual(self.sent, [])                      # 14:00 is inside quiet hours
        self.run_changes(now=self.DAY.replace(hour=18))
        self.assertEqual(len(self.sent), 1)                  # delivered once quiet hours end; the future one still waits
        self.run_changes(now=self.DAY.replace(day=25, hour=18))
        self.assertEqual(len(self.sent), 2)

    def test_entries_older_than_a_week_or_before_the_device_joined_are_not_sent(self):
        self.add_notices("https://fcm.googleapis.com/fcm/send/a", ["software"])
        self.write(self.row("seed", date="2026-12-01"))
        self.run_changes()
        self.write(self.row("seed", date="2026-12-01"), self.row("stale", date="2026-12-05"), self.row("early", date="2020-01-01"))
        self.run_changes()
        self.assertEqual(self.sent, [])

    def test_no_changes_file_is_harmless(self):
        self.assertIn("no changelog", self.run_changes())


class HelpTest(Fixture):
    GOOD = {"app": "jellyfin", "kind": "wont_open", "message": "Spins forever", "name": "Sam"}

    def make_admin(self, endpoint=ENDPOINT):
        ident = self.add(endpoint)
        with self.store.transaction() as data:
            data["subs"][push.sub_id(endpoint)]["admin"] = True
        return ident

    def test_the_signed_in_device_is_named_to_the_admin(self):
        self.make_admin()
        self.sent.clear()
        status, doc = self.post("/push/help", {**self.GOOD, "device": "Sam's phone"})
        self.assertEqual(status, 200, doc)
        self.assertIn("(Sam, on Sam's phone)", self.sent[0][1]["body"])
        stored = json.loads((self.state / "inbox.jsonl").read_text().splitlines()[-1])
        self.assertEqual(stored["device"], "Sam's phone")

    def test_an_odd_device_note_is_dropped_not_refused(self):
        status, doc = self.post("/push/help", {**self.GOOD, "device": "<script>" * 5})
        self.assertEqual(status, 200, doc)
        self.assertEqual(json.loads((self.state / "inbox.jsonl").read_text().splitlines()[-1])["device"], "")

    def test_help_is_pushed_to_admin_devices_only_and_stored(self):
        self.make_admin("https://fcm.googleapis.com/fcm/send/admin1")
        self.add("https://fcm.googleapis.com/fcm/send/family1")
        status, doc = self.post("/push/help", self.GOOD)
        self.assertEqual((status, doc["delivered"]), (200, 1))
        self.assertEqual([s[0] for s in self.sent], ["https://fcm.googleapis.com/fcm/send/admin1"])
        message = self.sent[0][1]
        self.assertEqual(message["title"], "Help with Jellyfin")
        self.assertIn("Sam", message["body"])
        self.assertIn("Spins forever", message["body"])
        line = json.loads((self.state / "inbox.jsonl").read_text().splitlines()[0])
        self.assertEqual((line["app"], line["kind"], line["name"]), ("jellyfin", "wont_open", "Sam"))
        self.assertEqual(oct((self.state / "inbox.jsonl").stat().st_mode & 0o777), "0o600")

    def test_how_to_reach_me_is_optional_stored_and_shown_to_the_admin(self):
        self.make_admin()
        self.assertEqual(self.post("/push/help", {**self.GOOD, "contact": "  555 0100  "})[0], 200)
        self.assertIn("Reach: 555 0100", self.sent[-1][1]["body"])
        self.assertEqual(json.loads((self.state / "inbox.jsonl").read_text().splitlines()[-1])["contact"], "555 0100")
        self.assertEqual(self.post("/push/help", self.GOOD)[0], 200)   # leaving it out is fine
        self.assertNotIn("Reach:", self.sent[-1][1]["body"])
        for bad in ("x" * 61, "a\x00b", 5):
            self.assertEqual(self.post("/push/help", {**self.GOOD, "contact": bad}, ip="7.7.7.7")[0], 400, bad)

    def test_help_with_no_admin_device_is_saved_and_says_so(self):
        status, doc = self.post("/push/help", self.GOOD)
        self.assertEqual((status, doc["delivered"]), (200, 0))
        self.assertEqual(len((self.state / "inbox.jsonl").read_text().splitlines()), 1)

    def test_help_validation(self):
        for bad in ({**self.GOOD, "app": "nope"}, {**self.GOOD, "kind": "nope"}, {**self.GOOD, "message": "x" * 301},
                    {**self.GOOD, "name": "<script>"}, {**self.GOOD, "message": 5}):
            self.assertEqual(self.post("/push/help", bad)[0], 400, bad)
        self.assertFalse((self.state / "inbox.jsonl").exists())

    def test_help_is_rate_limited_per_address_and_per_day(self):
        for _ in range(3):
            self.assertEqual(self.post("/push/help", self.GOOD)[0], 200)
        self.assertEqual(self.post("/push/help", self.GOOD)[0], 429)
        self.clock[0] += 3601
        self.assertEqual(self.post("/push/help", self.GOOD)[0], 200)
        for n in range(40):
            self.post("/push/help", self.GOOD, ip=f"10.0.0.{n}")
        self.assertEqual(self.post("/push/help", self.GOOD, ip="10.9.9.9")[0], 429)
        self.assertLessEqual(len((self.state / "inbox.jsonl").read_text().splitlines()), push.HELP_PER_DAY + 4)

    def test_expired_admin_device_is_removed(self):
        self.make_admin()
        self.fail[ENDPOINT] = push.Gone("410")
        self.assertEqual(self.post("/push/help", self.GOOD)[1]["delivered"], 0)
        self.assertEqual(self.store.read()["subs"], {})

    def test_resubscribing_keeps_the_admin_flag_and_admin_command_toggles_it(self):
        self.make_admin()
        self.add(ENDPOINT)
        sid = push.sub_id(ENDPOINT)
        self.assertTrue(self.store.read()["subs"][sid]["admin"])
        old = push.STATE
        push.STATE = self.state
        try:
            self.assertEqual(push.main(["admin", sid, "off"]), 0)
            self.assertFalse(self.store.read()["subs"][sid]["admin"])
            self.assertEqual(push.main(["admin", sid]), 0)
            self.assertTrue(self.store.read()["subs"][sid]["admin"])
            self.assertEqual(push.main(["admin", "nosuchid"]), 1)
        finally:
            push.STATE = old


class GateTest(Fixture):
    PASSWORD = "correct horse battery"

    def setUp(self):
        super().setUp()
        self.conf = self.tmp / "conf"
        self.conf.mkdir()
        self.set_password(self.PASSWORD)
        (self.conf / "session-key").write_text(push.b64e(os.urandom(32)) + "\n")
        self.gate = push.Gate(self.conf, clock=lambda: self.clock[0], state=self.store.folder)
        self.api = push.Api(self.store, self.key, "maple tree", sender=self.sender, clock=lambda: self.clock[0], gate=self.gate)
        self.api.pow_bits = 8       # quick to solve in a test; the real number is push.POW_BITS

    def set_password(self, password):
        (self.conf / "gate-password").write_text(push.hash_password(password) + "\n")

    def prove(self, ip="1.2.3.4"):
        """What the page does: fetch a challenge and find a counter for it."""
        status, doc, _ = self.api.auth("GET", "/auth/challenge", b"", ip, {})
        self.assertEqual(status, 200)
        counter = 0
        while not push.proof_ok(doc["token"], counter, doc["bits"]):
            counter += 1
        return {"token": doc["token"], "counter": counter}

    def login(self, password, ip="1.2.3.4", proof=True):
        doc = {"password": password}
        if proof:
            doc["proof"] = self.prove(ip) if proof is True else proof
        return self.api.auth("POST", "/auth/login", json.dumps(doc).encode(), ip, {})

    def device(self, pending, name="Maria", device="Maria's phone", ip="1.2.3.4"):
        body = json.dumps({"name": name, "device": device}).encode()
        return self.api.auth("POST", "/auth/device", body, ip, {"Cookie": pending} if pending is not None else {})

    def sign_in(self, **kwargs):
        """Password, then naming the device. Returns the session cookie as name=value."""
        status, doc, headers = self.login(self.PASSWORD)
        self.assertEqual((status, doc.get("next")), (200, "device"))
        status, doc, headers = self.device(self.cookie_of(headers["Set-Cookie"]), **kwargs)
        self.assertEqual(status, 200, doc)
        return self.cookie_of(headers["Set-Cookie"])

    def check(self, cookie=None, accept="text/html", method="GET", uri="/fix.html?app=seerr"):
        headers = {"Accept": accept, "X-Forwarded-Method": method, "X-Forwarded-Uri": uri}
        if cookie is not None:
            headers["Cookie"] = cookie
        return self.api.auth("GET", "/auth/check", b"", "1.2.3.4", headers)

    def cookie_of(self, set_cookie):
        """The session cookie from a Set-Cookie header value or list (the one that is not being cleared)."""
        for each in ([set_cookie] if isinstance(set_cookie, str) else set_cookie):
            if "Max-Age=0" not in each:
                return each.split(";", 1)[0]
        raise AssertionError("no cookie set")

    def test_login_needs_a_solved_one_use_challenge(self):
        status, doc, _ = self.login(self.PASSWORD, proof=False)
        self.assertEqual((status, doc.get("retry")), (400, True))
        proof = self.prove()
        self.assertEqual(self.login(self.PASSWORD, proof=proof)[0], 200)
        self.assertEqual(self.login(self.PASSWORD, proof=proof)[0], 400)             # used once
        self.assertEqual(self.login(self.PASSWORD, proof={"token": proof["token"], "counter": "x"})[0], 400)
        forged = proof["token"].rsplit(".", 1)[0] + ".AAAA"
        self.assertEqual(self.login(self.PASSWORD, proof={"token": forged, "counter": proof["counter"]})[0], 400)

    def test_a_wrong_counter_or_an_old_challenge_is_refused(self):
        _, doc, _ = self.api.auth("GET", "/auth/challenge", b"", "1.2.3.4", {})
        bad = 0
        while push.proof_ok(doc["token"], bad, doc["bits"]):
            bad += 1
        self.assertEqual(self.login(self.PASSWORD, proof={"token": doc["token"], "counter": bad})[0], 400)
        proof = self.prove()
        self.clock[0] += push.POW_SECONDS + 1
        self.assertEqual(self.login(self.PASSWORD, proof=proof)[0], 400)

    def test_the_challenge_route_is_get_only_and_off_when_the_gate_is_off(self):
        self.assertEqual(self.api.auth("POST", "/auth/challenge", b"", "1.2.3.4", {})[0], 405)
        (self.conf / "gate-password").write_text("")
        self.assertEqual(self.api.auth("GET", "/auth/challenge", b"", "1.2.3.4", {})[0], 404)

    def test_right_password_alone_gives_no_session_only_the_naming_step(self):
        status, doc, headers = self.login(self.PASSWORD)
        self.assertEqual((status, doc["next"]), (200, "device"))
        flags = headers["Set-Cookie"]
        self.assertTrue(flags.startswith(push.PENDING_COOKIE + "="))
        for needed in ("HttpOnly", "Secure", "SameSite=Lax", "Path=/auth", f"Max-Age={push.PENDING_SECONDS}"):
            self.assertIn(needed, flags)
        self.assertEqual(self.check(self.cookie_of(flags))[0], 302)      # the pending cookie opens nothing

    def test_naming_the_device_issues_the_session_and_records_it(self):
        cookie = self.sign_in(name="Maria", device="Maria's phone")
        self.assertEqual(self.check(cookie)[0], 200)
        entries = list(self.gate.devices().values())
        self.assertEqual([(d["name"], d["device"]) for d in entries], [("Maria", "Maria's phone")])
        status, doc, headers = self.login(self.PASSWORD)
        _, _, session = self.device(self.cookie_of(headers["Set-Cookie"]))
        for needed in ("HttpOnly", "Secure", "SameSite=Lax", "Path=/", f"Max-Age={push.SESSION_SECONDS}"):
            self.assertIn(needed, session["Set-Cookie"][0])
        self.assertIn("Max-Age=0", session["Set-Cookie"][-1])            # the pending cookie is cleared

    def test_device_step_needs_the_pending_cookie_and_valid_names(self):
        self.assertEqual(self.device(None)[0], 401)
        self.assertEqual(self.device("home_pending=1.AAAA")[0], 401)
        pending = self.cookie_of(self.login(self.PASSWORD)[2]["Set-Cookie"])
        for name, device in (("", "Phone"), ("Maria", ""), ("<b>", "Phone"), ("Maria", "x" * 31), ("  ", "Phone")):
            self.assertEqual(self.device(pending, name=name, device=device)[0], 400, (name, device))
        self.assertEqual(self.api.auth("POST", "/auth/device", b"nope", "1.2.3.4", {"Cookie": pending})[0], 400)
        self.assertEqual(self.gate.devices(), {})
        self.clock[0] += push.PENDING_SECONDS + 1
        self.assertEqual(self.device(pending)[0], 401)                    # the naming step times out

    def test_a_new_device_is_pushed_to_the_admin(self):
        with self.store.transaction() as data:
            data["subs"]["abc"] = {"endpoint": "https://push.example/a", "admin": True, "p256dh": "x", "auth": "y"}
        self.sent.clear()
        self.sign_in(name="Maria", device="Maria's phone")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][1]["title"], "New device signed in")
        self.assertIn("Maria", self.sent[0][1]["body"])

    def test_wrong_password_is_refused_and_locks_out_after_five(self):
        for _ in range(5):
            status, doc, headers = self.login("nope nope nope")
            self.assertEqual(status, 403)
            self.assertNotIn("Set-Cookie", headers)
        self.assertEqual(self.login(self.PASSWORD)[0], 429)
        self.assertEqual(self.login(self.PASSWORD, ip="8.8.8.8")[0], 200)
        self.clock[0] += push.BAD_CODE_WINDOW + 1
        self.assertEqual(self.login(self.PASSWORD)[0], 200)

    def test_signed_out_page_requests_are_sent_to_the_sign_in_page_and_data_requests_get_401(self):
        status, _, headers = self.check()
        self.assertEqual(status, 302)
        self.assertEqual(headers["Location"], "/login.html?next=/fix.html?app=seerr")
        self.assertEqual(self.check(accept="application/json")[0], 401)
        self.assertEqual(self.check(method="POST")[0], 401)

    def test_next_address_is_only_ever_a_safe_path_on_this_site(self):
        for bad in ("//evil.example/x", "https://evil.example/", "/a\\b", "javascript:alert(1)", "/login.html", "/auth/check", "/x" * 200):
            self.assertEqual(self.check(uri=bad)[2]["Location"], "/login.html", bad)

    def test_tampered_expired_or_foreign_cookies_do_not_pass(self):
        cookie = self.sign_in()
        name, token = cookie.split("=", 1)
        device_id, expires, sig = token.split(".")
        for bad in (f"{name}={device_id}.{int(expires) + 99}.{sig}", f"{name}={device_id}.{expires}.{sig[:-2]}AA",
                    f"{name}=other123.{expires}.{sig}", f"{name}={expires}.{sig}", f"{name}=", f"{name}=abc", "other=" + token, ""):
            self.assertEqual(self.check(bad)[0], 302, bad)
        self.clock[0] += push.SESSION_SECONDS + 1
        self.assertEqual(self.check(cookie)[0], 302)

    def test_the_device_keeps_a_plain_note_of_who_and_which_device(self):
        status, doc, headers = self.login(self.PASSWORD)
        _, _, out = self.device(self.cookie_of(headers["Set-Cookie"]), name="Maria", device="Maria's phone")
        who = [c for c in out["Set-Cookie"] if c.startswith("home_who=")][0]
        self.assertNotIn("HttpOnly", who)                  # the page reads it
        self.assertIn(f"Max-Age={push.SESSION_SECONDS}", who)
        value = who.split(";", 1)[0].split("=", 1)[1]
        self.assertEqual(urllib.parse.unquote(value), "Maria|Maria's phone")
        session = [c for c in out["Set-Cookie"] if c.startswith("home_session=")][0]
        self.assertIn("HttpOnly", session)                 # the real key stays out of reach of page scripts

    def test_sessions_last_six_months_and_renew_while_the_device_keeps_visiting(self):
        self.assertEqual(push.SESSION_SECONDS, 180 * 86400)
        cookie = self.sign_in()
        renew = lambda c: self.api.auth("POST", "/auth/renew", b"", "1.2.3.4", {"Cookie": c})
        status, doc, headers = renew(cookie)
        self.assertEqual((status, doc["renewed"]), (200, False))        # brand new: nothing to do
        self.clock[0] += 2 * 86400
        status, doc, headers = renew(cookie)
        self.assertTrue(doc["renewed"])
        fresh = self.cookie_of(headers["Set-Cookie"])
        self.assertTrue(any(c.startswith("home_who=") for c in headers["Set-Cookie"]))
        self.clock[0] += 179 * 86400                                    # past the old cookie's 180 days
        self.assertEqual(self.check(cookie)[0], 302)
        self.assertEqual(self.check(fresh)[0], 200)                     # the renewed one is still good

    def test_a_device_that_stays_away_past_the_limit_signs_in_again(self):
        cookie = self.sign_in()
        self.clock[0] += push.SESSION_SECONDS + 1
        self.assertEqual(self.api.auth("POST", "/auth/renew", b"", "1.2.3.4", {"Cookie": cookie})[0], 401)

    def test_renew_needs_a_live_session_and_refuses_revoked_devices(self):
        self.assertEqual(self.api.auth("POST", "/auth/renew", b"", "1.2.3.4", {})[0], 401)
        cookie = self.sign_in()
        self.gate.revoke(next(iter(self.gate.devices())))
        self.clock[0] += 2 * 86400
        self.assertEqual(self.api.auth("POST", "/auth/renew", b"", "1.2.3.4", {"Cookie": cookie})[0], 401)

    def test_revoking_a_device_cuts_only_that_device_off(self):
        first = self.sign_in(device="Phone")
        second = self.sign_in(device="Laptop")
        ids = {d["device"]: i for i, d in self.gate.devices().items()}
        self.assertTrue(self.gate.revoke(ids["Phone"]))
        self.assertEqual(self.check(first)[0], 302)
        self.assertEqual(self.check(second)[0], 200)
        self.assertFalse(self.gate.revoke("nosuchid"))

    def test_changing_the_password_signs_everyone_out(self):
        cookie = self.sign_in()
        self.assertEqual(self.check(cookie)[0], 200)
        self.set_password("a different password")
        self.assertEqual(self.check(cookie)[0], 302)
        self.assertEqual(self.login(self.PASSWORD)[0], 403)
        self.assertEqual(self.login("a different password")[0], 200)

    def test_cookie_is_found_among_other_cookies_and_logout_clears_both(self):
        cookie = self.sign_in()
        self.assertEqual(self.check(f"theme=dark; {cookie}; x=1")[0], 200)
        status, _, headers = self.api.auth("POST", "/auth/logout", b"", "1.2.3.4", {})
        self.assertEqual(status, 200)
        self.assertEqual(len(headers["Set-Cookie"]), 3)
        self.assertTrue(all("Max-Age=0" in c for c in headers["Set-Cookie"]))

    def test_nothing_passes_when_the_sign_in_is_not_set_up(self):
        (self.conf / "gate-password").unlink()
        self.assertEqual(self.check("home_session=abcdefgh.1.AAAA")[0], 302)
        self.assertEqual(self.login("anything at all", proof={"token": "x", "counter": 0})[0], 404)

    def test_bad_requests(self):
        self.assertEqual(self.api.auth("POST", "/auth/login", b"not json", "1.2.3.4", {})[0], 400)
        self.assertEqual(self.login("x" * 300)[0], 400)
        self.assertEqual(self.api.auth("GET", "/auth/login", b"", "1.2.3.4", {})[0], 405)
        self.assertEqual(self.api.auth("GET", "/auth/nope", b"", "1.2.3.4", {})[0], 404)

    def test_only_a_hash_is_stored_and_the_hash_checks_the_password(self):
        record = (self.conf / "gate-password").read_text()
        self.assertTrue(record.startswith("scrypt$"))
        self.assertNotIn(self.PASSWORD, record)
        self.assertTrue(push.password_matches(record, self.PASSWORD))
        self.assertFalse(push.password_matches(record, "wrong"))
        self.assertFalse(push.password_matches("garbage", "x"))
        self.assertNotEqual(push.hash_password("same"), push.hash_password("same"))   # a fresh salt each time


class ServerTest(Fixture):
    def test_real_socket_round_trip(self):
        sock = Path(tempfile.mkdtemp()) / "p.sock"
        self.addCleanup(shutil.rmtree, sock.parent)
        server = push.Server(str(sock), push.make_handler(self.api))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        class Conn(http.client.HTTPConnection):
            def connect(self):
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.connect(str(sock))

        def call(method, path, body=None, headers=None):
            conn = Conn("localhost")
            conn.request(method, path, body=body, headers=headers or {})
            answer = conn.getresponse()
            return answer.status, answer.read(), dict(answer.getheaders())

        status, raw, headers = call("GET", "/push/key", headers={"X-Forwarded-For": "8.8.8.8"})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("key", json.loads(raw))
        big = b"{" + b" " * (push.MAX_BODY + 10) + b"}"
        self.assertEqual(call("POST", "/push/test", big, {"Content-Length": str(len(big))})[0], 413)
        _, _, sub = device()
        body = json.dumps({"code": "maple tree", "subscription": sub, "prefs": {"states": ["down"], "services": "all"}}).encode()
        status, raw, _ = call("POST", "/push/subscribe", body, {"Content-Length": str(len(body)), "X-Forwarded-For": "8.8.8.8"})
        self.assertEqual((status, json.loads(raw)["ok"]), (200, True))
        self.assertEqual(len(self.store.read()["subs"]), 1)



class TicketTest(Fixture):
    """Reports as tickets: merging, reopening, who sees what, and telling the people who follow a ticket."""
    PASSWORD = GateTest.PASSWORD
    set_password, prove, login, device_step, sign_in, cookie_of = GateTest.set_password, GateTest.prove, GateTest.login, GateTest.device, GateTest.sign_in, GateTest.cookie_of

    def device(self, pending, name="Maria", device="Maria's phone", ip="1.2.3.4"):
        return GateTest.device(self, pending, name, device, ip)

    def setUp(self):
        super().setUp()
        self.conf = self.tmp / "conf"
        self.conf.mkdir()
        self.set_password(self.PASSWORD)
        (self.conf / "session-key").write_text(push.b64e(os.urandom(32)) + "\n")
        self.gate = push.Gate(self.conf, clock=lambda: self.clock[0], state=self.store.folder)
        self.api = push.Api(self.store, self.key, "maple tree", sender=self.sender, clock=lambda: self.clock[0], gate=self.gate)
        self.api.pow_bits = 8
        self.maria = self.sign_in(name="Maria", device="Maria's phone")
        self.tom = self.sign_in(name="Tom", device="Tom's laptop")

    def call(self, method, path, doc=None, cookie=None):
        headers = {"Cookie": cookie} if cookie else {}
        body = json.dumps(doc).encode() if doc is not None else b""
        return self.api.handle(method, path, body, "1.2.3.4", headers)

    def report(self, cookie, app="jellyfin", kind="wont_open", message="It will not open"):
        status, doc = self.call("POST", "/push/help", {"app": app, "kind": kind, "message": message, "name": "Maria"}, cookie)
        self.assertEqual(status, 200, doc)
        return doc

    def listing(self, cookie):
        status, doc = self.call("GET", "/push/tickets", cookie=cookie)
        self.assertEqual(status, 200, doc)
        return doc["tickets"]

    def follow(self, cookie, endpoint, tickets=True, states=()):
        _, auth, sub = device(endpoint)
        prefs = {"states": list(states), "services": "all", "quiet": None, "label": "", "tickets": tickets}
        status, doc = self.call("POST", "/push/subscribe", {"code": "maple tree", "subscription": sub, "prefs": prefs}, cookie)
        self.assertEqual(status, 200, doc)

    def test_a_report_becomes_a_ticket_everyone_signed_in_can_see(self):
        doc = self.report(self.maria)
        self.assertEqual((doc["outcome"], doc["ticket"]), ("new", 1))
        seen = self.listing(self.tom)
        self.assertEqual([(t["title"], t["status"], t["mine"], t["votes"]) for t in seen], [("Jellyfin: Won't open", "new", False, 1)])
        self.assertEqual(seen[0]["message"], "")          # the reporter's own words stay with the reporter
        self.assertTrue(self.listing(self.maria)[0]["mine"])

    def test_nothing_about_who_reported_reaches_the_family(self):
        self.report(self.maria)
        self.call("POST", "/push/tickets/comment", {"id": 1, "body": "Same here"}, self.tom)
        text = json.dumps(self.listing(self.tom))
        for secret in ("Maria", "Tom", "phone", "laptop"):
            self.assertNotIn(secret, text)

    def test_signing_in_is_required(self):
        self.assertEqual(self.call("GET", "/push/tickets")[0], 401)
        self.assertEqual(self.call("POST", "/push/tickets/vote", {"id": 1})[0], 401)

    def test_a_second_report_on_the_same_app_joins_the_open_ticket(self):
        self.report(self.maria)
        doc = self.report(self.tom, kind="slow", message="Very slow")
        self.assertEqual((doc["outcome"], doc["ticket"]), ("joined", 1))
        ticket = self.listing(self.tom)[0]
        self.assertEqual(ticket["votes"], 2)
        self.assertEqual(ticket["comments"][-1]["body"], "Slow or stops: Very slow")
        self.assertEqual(ticket["comments"][-1]["who"], "You")
        self.assertEqual(len(self.listing(self.tom)), 1)

    def test_different_apps_get_different_tickets(self):
        self.report(self.maria)
        self.assertEqual(self.report(self.maria, app="seerr")["outcome"], "new")

    def test_a_fixed_ticket_reopens_when_the_app_is_reported_again_the_same_day(self):
        self.report(self.maria)
        self.api.tickets.set_status(1, "fixed")
        self.clock[0] += 3600
        doc = self.report(self.tom)
        self.assertEqual((doc["outcome"], doc["ticket"]), ("reopened", 1))
        self.assertEqual(self.listing(self.tom)[0]["status"], "new")

    def test_a_ticket_fixed_yesterday_stays_closed_and_a_new_one_opens(self):
        self.report(self.maria)
        self.api.tickets.set_status(1, "fixed")
        self.clock[0] += push.REOPEN_SECONDS + 60
        doc = self.report(self.tom)
        self.assertEqual((doc["outcome"], doc["ticket"]), ("new", 2))

    def test_won_t_fix_does_not_reopen(self):
        self.report(self.maria)
        self.api.tickets.set_status(1, "wontfix")
        self.assertEqual(self.report(self.tom)["outcome"], "new")

    def test_me_too_toggles_and_closed_tickets_refuse_it(self):
        self.report(self.maria)
        self.assertEqual(self.call("POST", "/push/tickets/vote", {"id": 1}, self.tom), (200, {"ok": True, "votes": 2}))
        self.assertEqual(self.call("POST", "/push/tickets/vote", {"id": 1}, self.tom)[1]["votes"], 1)
        self.api.tickets.set_status(1, "fixed")
        self.assertEqual(self.call("POST", "/push/tickets/vote", {"id": 1}, self.tom)[0], 409)
        self.assertEqual(self.call("POST", "/push/tickets/comment", {"id": 1, "body": "hi"}, self.tom)[0], 409)

    def test_account_requests_are_visible_only_to_the_person_who_asked(self):
        self.report(self.maria, kind="access", message="Please add my friend")
        self.assertEqual(self.listing(self.tom), [])
        self.assertEqual(len(self.listing(self.maria)), 1)
        self.assertEqual(self.call("POST", "/push/tickets/vote", {"id": 1}, self.tom)[0], 409)

    def test_replies_show_as_the_admin_and_comments_are_validated(self):
        self.report(self.maria)
        self.assertTrue(self.api.tickets.reply(1, "Restarting it now"))
        comment = self.listing(self.tom)[0]["comments"][0]
        self.assertEqual((comment["who"], comment["admin"], comment["body"]), ("The admin", True, "Restarting it now"))
        for bad in ("", "x" * (push.COMMENT_MAX + 1), "a\x00b"):
            self.assertEqual(self.call("POST", "/push/tickets/comment", {"id": 1, "body": bad}, self.tom)[0], 400)
        with self.assertRaises(push.Invalid):
            self.api.tickets.reply(1, "")

    def test_comments_are_limited_per_device_per_day(self):
        self.report(self.maria)
        for n in range(push.COMMENTS_PER_DAY):
            self.assertEqual(self.call("POST", "/push/tickets/comment", {"id": 1, "body": f"c{n}"}, self.tom)[0], 200)
        self.assertEqual(self.call("POST", "/push/tickets/comment", {"id": 1, "body": "one more"}, self.tom)[0], 400)

    def test_unread_counts_changes_by_the_admin_until_the_device_looks(self):
        self.report(self.maria)
        self.assertEqual(self.listing(self.maria)[0]["unread"], True)      # new to a device that has never looked
        self.call("POST", "/push/tickets/seen", {}, self.maria)
        self.assertEqual(self.call("GET", "/push/tickets/unread", cookie=self.maria)[1], {"unread": 0})
        self.clock[0] += 60
        self.api.tickets.set_status(1, "looking")
        self.assertEqual(self.call("GET", "/push/tickets/unread", cookie=self.maria)[1], {"unread": 1})
        self.assertEqual(self.call("GET", "/push/tickets/unread", cookie=self.tom)[1], {"unread": 0})   # tom is not following it
        self.call("POST", "/push/tickets/seen", {}, self.maria)
        self.assertEqual(self.call("GET", "/push/tickets/unread", cookie=self.maria)[1], {"unread": 0})

    def test_a_report_by_someone_else_does_not_make_followers_unread(self):
        self.report(self.maria)
        self.call("POST", "/push/tickets/seen", {}, self.maria)
        self.clock[0] += 60
        self.report(self.tom)
        self.assertEqual(self.call("GET", "/push/tickets/unread", cookie=self.maria)[1], {"unread": 0})

    def test_followers_are_told_when_the_admin_changes_or_replies_and_only_if_they_chose_it(self):
        self.follow(self.maria, "https://fcm.googleapis.com/fcm/send/maria")
        self.follow(self.tom, "https://fcm.googleapis.com/fcm/send/tom", tickets=False, states=["down"])
        self.report(self.maria)
        self.report(self.tom)
        self.sent.clear()
        sent = push.tell_followers(self.api.tickets, 1, "Jellyfin: Won't open", "Status: Fixed", store=self.store, sender=self.sender, key=self.key)
        self.assertEqual(sent, 1)
        self.assertEqual([m[0] for m in self.sent], ["https://fcm.googleapis.com/fcm/send/maria"])
        self.assertEqual(self.sent[0][1]["url"], "tickets.html")

    def test_followers_in_quiet_hours_are_skipped(self):
        _, auth, sub = device("https://fcm.googleapis.com/fcm/send/maria")
        prefs = {"states": [], "services": "all", "label": "", "tickets": True, "quiet": {"start": "09:00", "end": "17:00", "tz": "America/Toronto"}}
        self.call("POST", "/push/subscribe", {"code": "maple tree", "subscription": sub, "prefs": prefs}, self.maria)
        self.report(self.maria)
        self.sent.clear()
        self.assertEqual(push.tell_followers(self.api.tickets, 1, "t", "b", store=self.store, sender=self.sender, key=self.key, now=NOW), 0)

    def test_a_device_with_only_ticket_updates_is_a_valid_subscription(self):
        self.follow(self.maria, "https://fcm.googleapis.com/fcm/send/maria")
        bad = self.call("POST", "/push/update", {"endpoint": "x", "auth": "y", "prefs": {"states": [], "services": "all", "tickets": "yes"}}, self.maria)
        self.assertEqual(bad[0], 400)

    def test_old_inbox_lines_are_imported_once_as_closed_tickets(self):
        inbox = self.tmp / "inbox.jsonl"
        inbox.write_text(json.dumps({"when": "2026-12-10T10:00:00+00:00", "app": "seerr", "kind": "slow", "name": "Tom", "device": "", "contact": "", "message": "slow"}) + "\n")
        self.assertEqual(self.api.tickets.import_inbox(inbox, self.api.services()), 1)
        self.assertEqual(self.api.tickets.import_inbox(inbox, self.api.services()), 0)
        self.assertEqual(self.listing(self.tom), [])         # imported as dismissed: history for the admin, not news for the family
        self.assertEqual(self.api.tickets.admin_list("dismissed")[0]["title"], "Seerr: Slow or stops")

    def test_cli_status_reply_and_list(self):
        self.report(self.maria)
        old = push.STATE
        push.STATE = self.state
        try:
            tickets = push.Tickets(self.state)
            self.assertEqual(tickets.admin_list()[0]["id"], 1)
            self.assertTrue(tickets.set_status(1, "looking"))
            self.assertFalse(tickets.set_status(99, "looking"))
            with self.assertRaises(push.Invalid):
                tickets.set_status(1, "bogus")
        finally:
            push.STATE = old

if __name__ == "__main__":
    unittest.main()
