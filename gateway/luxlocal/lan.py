"""Access from the home network: a second listener, HTTPS with the gateway's own certificate.

The plain http listener stays on 127.0.0.1. Nobody vouches for our certificate, so a browser warns once per device;
the app for the phone can pin the key instead (fingerprint). The key is therefore kept for good, only the certificate is renewed.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import ipaddress
import logging
import os
import socket
import ssl
from pathlib import Path

from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

log = logging.getLogger("luxlocal.lan")

DAYS = 820                            # phones refuse a certificate for longer than 825 days, even one the owner trusts
RENEW_DAYS = 30


def home_ip(text) -> bool:
    """An address of a home network, IPv4: 10/8, 172.16/12, 192.168/16."""
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return False
    return ip.version == 4 and ip.is_private and not (ip.is_loopback or ip.is_link_local or ip.is_unspecified)


def addresses() -> list[str]:
    """Home-network addresses of this computer; the one it reaches other networks with comes first."""
    got = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))           # sends nothing: only asks the system which address it would use
            got.append(s.getsockname()[0])
        except OSError:
            pass
    try:
        got += [i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    return [a for a in dict.fromkeys(got) if home_ip(a)]


# ---- certificate ----------------------------------------------------------------------
def _write_private(path: Path, data: bytes):
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def certificate(folder: Path, ips: list[str], now: dt.datetime | None = None) -> tuple[Path, Path, str]:
    """(certificate file, key file, fingerprint of the key). Made when missing, near its end, or for a new address."""
    now = now or dt.datetime.now(dt.timezone.utc)
    folder.mkdir(parents=True, exist_ok=True)
    cert_file, key_file = folder / "lan-cert.pem", folder / "lan-key.pem"
    if key_file.exists():
        key = serialization.load_pem_private_key(key_file.read_bytes(), None)
    else:
        key = ec.generate_private_key(ec.SECP256R1())
        _write_private(key_file, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                   serialization.NoEncryption()))
    spki = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if not _still_good(cert_file, spki, ips, now):
        host = socket.gethostname().lower()
        names = [x509.DNSName(n) for n in dict.fromkeys((host, host.split(".")[0] + ".local", "localhost")) if n.isascii() and n]
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "lux-local")])
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=DAYS))
                .add_extension(x509.SubjectAlternativeName(names + [x509.IPAddress(ipaddress.ip_address(i)) for i in ips]), False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
                .sign(key, hashes.SHA256()))
        _write_private(cert_file, cert.public_bytes(serialization.Encoding.PEM))
        log.info("new certificate for the home network")
    return cert_file, key_file, base64.b64encode(hashlib.sha256(spki).digest()).decode()


def _still_good(cert_file: Path, spki: bytes, ips: list[str], now) -> bool:
    try:
        cert = x509.load_pem_x509_certificate(cert_file.read_bytes())
        same = cert.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) == spki
        known = {str(i) for i in cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.IPAddress)}
        # only the main address counts: a virtual network adapter that comes and goes must not bring the warning back
        return same and cert.not_valid_after_utc - now > dt.timedelta(days=RENEW_DAYS) and (not ips or ips[0] in known)
    except (OSError, ValueError, x509.ExtensionNotFound):
        return False


# ---- the listener ----------------------------------------------------------------------
class LanSite:
    def __init__(self, port: int, secrets: Path, host: str = "0.0.0.0"):
        self.port, self.secrets, self.host = port, secrets, host
        self.runner: web.AppRunner | None = None      # set by __main__ once the web server is up
        self.site, self.fingerprint, self.error = None, None, None

    @property
    def on(self) -> bool:
        return self.site is not None

    def urls(self) -> list[str]:
        return [f"https://{a}:{self.port}" for a in addresses()]

    async def start(self) -> bool:
        if self.on:
            return True
        self.error = None
        try:
            cert, key, self.fingerprint = certificate(self.secrets, addresses())
            ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
            ctx.load_cert_chain(cert, key)
            site = web.TCPSite(self.runner, self.host, self.port, ssl_context=ctx)
            await site.start()
        except (OSError, ValueError) as e:            # port taken, damaged key: the page on this PC must keep working
            self.error = f"{type(e).__name__}: {e}"
            log.error("home network access did not start: %s", self.error)
            return False
        self.site = site
        log.info("home network: %s", ", ".join(self.urls()) or f"https port {self.port}")
        return True

    async def stop(self):
        site, self.site = self.site, None
        if site:
            await site.stop()
            log.info("home network access is off")
