"""Web Push without a third-party service: message encryption (RFC 8291, aes128gcm) and the sender's signature (VAPID, RFC 8292).

The push service (Google for Chrome) only carries an encrypted packet; the text is readable on the phone alone.
"""
from __future__ import annotations

import base64
import json
import os
import struct
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# The endpoint comes from a browser: only real push services are ever called.
PUSH_HOSTS = ("fcm.googleapis.com", "android.googleapis.com", "updates.push.services.mozilla.com")
PUSH_SUFFIXES = (".push.apple.com", ".notify.windows.com", ".push.services.mozilla.com")
CONTACT = "mailto:noreply@example.com"      # VAPID wants a contact; no personal address is given away


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def public_bytes(key) -> bytes:
    pub = key.public_key() if hasattr(key, "public_key") else key
    return pub.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def allowed_endpoint(url: str) -> bool:
    try:
        u = urlsplit(url)
        port = u.port
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return u.scheme == "https" and port in (None, 443) and not u.username and (host in PUSH_HOSTS or host.endswith(PUSH_SUFFIXES))


def check_subscription(sub) -> dict:
    """The parts of a browser subscription we use, validated. Raises ValueError."""
    if not isinstance(sub, dict) or not isinstance(sub.get("keys"), dict):
        raise ValueError("subscription")
    url, p256dh, auth = sub.get("endpoint"), sub["keys"].get("p256dh"), sub["keys"].get("auth")
    if not all(isinstance(x, str) for x in (url, p256dh, auth)) or len(url) > 2000 or not allowed_endpoint(url):
        raise ValueError("endpoint")
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(p256dh))
        ok = len(unb64(auth)) == 16
    except Exception:
        ok = False
    if not ok:
        raise ValueError("keys")
    return {"endpoint": url, "p256dh": p256dh, "auth": auth}


def _hkdf(salt, ikm, info, n):
    return HKDF(algorithm=hashes.SHA256(), length=n, salt=salt, info=info).derive(ikm)


def encrypt(payload: bytes, p256dh: str, auth: str, *, _key=None, _salt=None) -> bytes:
    ua = unb64(p256dh)
    key = _key or ec.generate_private_key(ec.SECP256R1())
    salt = _salt or os.urandom(16)
    me = public_bytes(key)
    shared = key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua))
    ikm = _hkdf(unb64(auth), shared, b"WebPush: info\0" + ua + me, 32)
    cek, nonce = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\0", 16), _hkdf(salt, ikm, b"Content-Encoding: nonce\0", 12)
    return salt + struct.pack(">IB", 4096, len(me)) + me + AESGCM(cek).encrypt(nonce, payload + b"\x02", None)


def vapid_header(endpoint: str, key, now: float | None = None) -> str:
    u = urlsplit(endpoint)
    claims = {"aud": f"{u.scheme}://{u.netloc}", "exp": int((now or time.time()) + 12 * 3600), "sub": CONTACT}
    head = b64(b'{"typ":"JWT","alg":"ES256"}') + "." + b64(json.dumps(claims, separators=(",", ":")).encode())
    r, s = decode_dss_signature(key.sign(head.encode(), ec.ECDSA(hashes.SHA256())))
    return f"vapid t={head}.{b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}, k={b64(public_bytes(key))}"


def new_key_pem() -> str:
    return ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()


def load_key(pem: str):
    return serialization.load_pem_private_key(pem.encode(), None)
