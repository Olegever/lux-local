import asyncio, json, sys, tempfile, time, types, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from luxlocal import notify, webpush
from luxlocal.current import CurrentWatch, phase_amps
from luxlocal.webpush import b64, unb64


def phone():
    key = ec.generate_private_key(ec.SECP256R1())
    return key, {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": {"p256dh": b64(webpush.public_bytes(key)), "auth": b64(b"0123456789abcdef")}}


def decrypt(body, key, auth):
    salt, n = body[:16], body[20]
    pub, ct = body[21:21 + n], body[21 + n:]
    shared = key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pub))
    ikm = webpush._hkdf(auth, shared, b"WebPush: info\0" + webpush.public_bytes(key) + pub, 32)
    out = AESGCM(webpush._hkdf(salt, ikm, b"Content-Encoding: aes128gcm\0", 16)).decrypt(webpush._hkdf(salt, ikm, b"Content-Encoding: nonce\0", 12), ct, None)
    return out.rstrip(b"\0")[:-1]


class WebPushTest(unittest.TestCase):
    def test_rfc8291_example(self):
        d = int.from_bytes(unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big")
        body = webpush.encrypt(b"When I grow up, I want to be a watermelon",
                               "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4", "BTBZMqHH6r4Tts7J_aSIgg",
                               _key=ec.derive_private_key(d, ec.SECP256R1()), _salt=unb64("DGv6ra1nlYgDCS1FRnbzlw"))
        self.assertEqual(b64(body), "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_"
                                    "yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")

    def test_vapid_signature(self):
        key = webpush.load_key(webpush.new_key_pem())
        h = webpush.vapid_header("https://fcm.googleapis.com/fcm/send/abc", key, 1000)
        jwt = h.split("t=")[1].split(",")[0]
        head, claims, sig = jwt.split(".")
        s = unb64(sig)
        key.public_key().verify(encode_dss_signature(int.from_bytes(s[:32], "big"), int.from_bytes(s[32:], "big")), f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
        self.assertEqual(json.loads(unb64(claims))["aud"], "https://fcm.googleapis.com")

    def test_only_push_services_are_called(self):
        for bad in ("http://fcm.googleapis.com/x", "https://192.168.1.50/x", "https://fcm.googleapis.com.evil.test/x", "https://fcm.googleapis.com:8000/x",
                    "https://a@fcm.googleapis.com/x", "file:///c:/x", "https://evilpush.apple.com/x"):
            self.assertFalse(webpush.allowed_endpoint(bad), bad)
        self.assertTrue(webpush.allowed_endpoint("https://fcm.googleapis.com/fcm/send/x"))


class CurrentTest(unittest.TestCase):
    def v(self, s, volts=200):
        return {"grid_v_r": 210, "grid_v_s": volts, "grid_v_t": 210, "import_w_r": 500, "import_w_s": s * volts, "import_w_t": 500}

    def test_sustained_only_and_hysteresis(self):
        w = CurrentWatch()
        self.assertEqual(w.update(0, self.v(55), 50), [])
        self.assertEqual(w.update(30, self.v(20), 50), [])                     # a spike
        self.assertEqual(w.update(60, self.v(46), 50), [])
        self.assertEqual([e[1] for e in w.update(110, self.v(46), 50)], ["current_S_high"])
        self.assertEqual([w.update(t, self.v(42), 50) for t in (120, 180, 240)], [[], [], []])   # between 80 and 90 %
        w.update(300, self.v(52), 50)
        self.assertEqual([e[1] for e in w.update(350, self.v(52), 50)], ["current_S_over"])
        w.update(400, self.v(30), 50)
        self.assertEqual([e[1] for e in w.update(450, self.v(30), 50)], ["current_S_ok"])

    def test_no_rating_no_grid(self):
        self.assertEqual(CurrentWatch().update(0, self.v(90), None), [])
        self.assertIsNone(phase_amps(self.v(10, 0) | {"import_w_s": 0})["s"])


class NotifyTest(unittest.TestCase):
    V = {"soc": 54, "bat_v": 52.0, "bat_capacity_ah": 636, "eps_w_r": 600, "eps_w_s": 0, "eps_w_t": 160}

    def make(self, d, statuses=(201,)):
        n = notify.Notifier(Path(d) / "notify.json", Path(d) / "sec" / "push.json")
        n.calls, it = [], iter(statuses)
        async def post(url, body, headers):
            n.calls.append((url, body, headers))
            r = next(it, 201)
            if isinstance(r, Exception):
                raise r
            return r
        n._post = post
        return n

    def drive(self, n, *events, start=1_000_000.0):
        async def go():
            for dt, kind, code, text, data in events:
                n.on_event(start + dt, kind, code, text, data, self.V, {"eps_eod_soc": 10})
            await asyncio.gather(*list(n._tasks))
        asyncio.run(go())

    def test_outage_and_return_reach_the_phone_encrypted(self):
        with tempfile.TemporaryDirectory() as d:
            n = self.make(d)
            key, sub = phone()
            n.add_phone(sub, "тест")
            self.drive(n, (0, "grid", "grid_lost", "x", {}))
            m = json.loads(decrypt(n.calls[0][1], key, b"0123456789abcdef"))
            self.assertEqual(m["title"], "Мережі немає")
            self.assertIn("при 760 Вт вистачить приблизно на 19 год", m["body"])
            self.assertEqual(n.calls[0][2]["Urgency"], "high")
            self.drive(n, (3700, "grid", "grid_back", "x", {}))
            self.assertIn("Не було 1 год 2 хв", json.loads(decrypt(n.calls[1][1], key, b"0123456789abcdef"))["body"])

    def test_noise_is_not_sent(self):
        with tempfile.TemporaryDirectory() as d:
            n = self.make(d)
            n.add_phone(phone()[1], "")
            self.drive(n, (0, "phase", "phase_R_low", "", {}), (1, "phase", "phase_R_ok", "", {}), (2, "warning", "W016", "", {"state": "on"}),
                       (3, "mode", "mode_0", "", {}), (4, "setting", "H64", "", {}), (5, "backup", "backup_on", "", {}), (6, "soc", "soc_below_30", "", {"soc": 30}))
            self.assertEqual(n.calls, [])

    def test_rules_quiet_and_cooldown(self):
        with tempfile.TemporaryDirectory() as d:
            n = self.make(d)
            n.add_phone(phone()[1], "")
            on, off = ("grid", "switching_on", "Часті", {"state": "on"}), ("grid", "switching_off", "", {"state": "off"})
            for dt, e in ((0, on), (100, off), (200, on), (300, off)):               # the second round within 30 min stays silent, both ways
                self.drive(n, (dt, *e))
            self.assertEqual(len(n.calls), 2)
            n.update_settings({"rules": {"grid": False}})
            self.drive(n, (0, "grid", "grid_lost", "", {}))
            self.assertEqual(len(n.calls), 2)
            n.update_settings({"rules": {"grid": True}, "quiet": True})
            night = time.mktime((2026, 12, 21, 3, 0, 0, 0, 0, -1))
            self.drive(n, (9000, *on), start=night - 9000)
            self.assertEqual(len(n.calls), 2)
            self.drive(n, (0, "grid", "grid_lost", "", {}), start=night)
            self.assertEqual(len(n.calls), 3)

    def test_worse_current_is_news_the_same_is_not(self):
        with tempfile.TemporaryDirectory() as d:
            n = self.make(d)
            n.add_phone(phone()[1], "")
            ev = lambda s: ("current", f"current_S_{s}", "Фаза S", {"phase": "S", "state": "off" if s == "ok" else "on"})
            for dt, s in ((0, "high"), (60, "over"), (120, "high"), (180, "over")):
                self.drive(n, (dt, *ev(s)))
            self.assertEqual(len(n.calls), 2)

    def test_retry_until_internet_returns_and_dead_phone_removed(self):
        with tempfile.TemporaryDirectory() as d:
            old, notify.RETRY_S = notify.RETRY_S, (0,)
            try:
                n = self.make(d, (OSError("no route"), 503, 201))
                n.add_phone(phone()[1], "")
                self.drive(n, (0, "grid", "grid_lost", "", {}))
                self.assertEqual(len(n.calls), 3)
                n = self.make(d, (410,))
                self.assertEqual(len(n.phones), 1)                               # kept across a restart
                self.drive(n, (0, "grid", "grid_lost", "", {}))
                self.assertEqual(len(n.phones), 0)
            finally:
                notify.RETRY_S = old

    def test_link_lost_only_when_long(self):
        with tempfile.TemporaryDirectory() as d:
            n = self.make(d)
            sent = []
            n.push = lambda m, t: sent.append(m.title)
            for t in (100, 500, 700, 800, 1500):
                n.check_link(0.001 if t < 1500 else 1499, 0, t)
            self.assertEqual(sent, ["Немає зв'язку з інвертором", "Зв'язок з інвертором відновлено"])

    def test_settings_validated_and_page_sees_no_secrets(self):
        with tempfile.TemporaryDirectory() as d:
            n = self.make(d)
            for bad in ({"breaker_a": "50"}, {"breaker_a": 500}, {"breaker_a": True}, {"rules": {"x": True}}, {"quiet": 1}):
                with self.assertRaises(ValueError):
                    n.update_settings(bad)
            n.update_settings({"breaker_a": 50})
            n.add_phone(phone()[1], "тел")
            self.assertEqual(self.make(d).breaker_a, 50)
            text = json.dumps(n.public())
            for secret in ("endpoint", "auth", "PRIVATE", "fcm.googleapis"):
                self.assertNotIn(secret, text)


if __name__ == "__main__":
    unittest.main()
