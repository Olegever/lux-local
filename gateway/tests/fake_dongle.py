"""A stand-in for the Wi-Fi dongle: TLS-PSK, one client at a time, every register reads zero.

For tests of the link and of the packages (Docker, Windows installer), never for real data.

    python fake_dongle.py [port]      prints "open" and "closed" for every session
"""
import asyncio
import hashlib
import hmac
import ssl
import struct
import sys
import tempfile
from pathlib import Path

from pylxpweb.transports.dongle import compute_crc16

DONGLE, INVERTER = "XX00000000", "0000A00000"        # the same as in config.example.json

DH_PARAMS = """-----BEGIN X9.42 DH PARAMETERS-----
MIICKQKCAQEAuxOEAGxm+lfDNS/K/IJYDsbU3l68iE34m+crNr+6UMsZsv9P2UE2
1g6sA4OTZZhi8qf9hligyj+3tviay1I9UYBDCoXDcBZBNNFN3ICTDrZPGjMB1jOT
DZbGGsM/Qyx45ga3U8NOWMCKHDYSTlPUMWeqhbCBKxJXjmBVooc0H6DZnhpFoQSx
unr1T8dxCBsEWm62L/gbbOFYVIUxJl/EnvsrbSB0iWh+jK37JhCcTV63gDIa24Tt
Uw35br80SrWCplNe8Nl1PWs9TBxPl7sKVWL8sm1yqA0cToLJnthrk//iLAmXRlJj
FFkzt/I2jGQUDzwCiVjpweOVzukyex6r8QKCAQEAhU6A247Mqx3KmEn/tAyaKMPu
jDdJ+Op9szMMH/l3Wm9D73dDHRxiLhzDtU+2o54NN4oOVmyhszRBw9QT3YntfE7D
pgE8G2vAPBLfKUFycRNCYqssEqUxiqTnpa17zU8wzeHSj3dVx0lUCkmnhCmvQJ4K
QDDXqkDzlXtlNoHiR11U0ytiNKvon+vrC3GMp+fEFJLaRz4q+OQ8AbZX1dHXkK+S
y/pWstI8R3HX0jMvKCNwb9aMgQ2aR0tCm6ODWwScmlUKAYn7F6kTPI04JeT/ufsW
CwEks9W5WnjaLCA1dQNitjiF4KQyF0P92fi2dPXf4lk4FF9RX/VfkKj4ZKX7rwId
AKhTKyKJH/1sRgTuS3ULglLhkFPdBBW/9NnETpE=
-----END X9.42 DH PARAMETERS-----
"""                                                   # public numbers for the key exchange, not a key


def tls() -> ssl.SSLContext:
    psk = hmac.digest(bytes.fromhex("4c7578506f77657254656b21"), DONGLE.encode(), hashlib.sha256)[:16]
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_ciphers("DHE-PSK-AES128-GCM-SHA256")
    ctx.set_psk_server_callback(lambda _identity: psk)
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "dh.pem"
        p.write_text(DH_PARAMS, encoding="ascii")
        ctx.load_dh_params(str(p))
    return ctx


def answer(request: bytes) -> bytes:
    frame = request[20:-2]
    func = frame[1]
    addr, count = struct.unpack("<HH", frame[12:16])
    words = [0] * count
    if func == 4:                                     # the inverter's serial number is in I115..119
        for i, w in enumerate(struct.unpack("<5H", INVERTER.encode())):
            if addr <= 115 + i < addr + count:
                words[115 + i - addr] = w
    data = bytes([1, func]) + INVERTER.encode() + struct.pack("<HB", addr, count * 2) + struct.pack(f"<{count}H", *words)
    body = bytes([1, 0xC2]) + DONGLE.encode() + struct.pack("<H", len(data) + 2) + data + struct.pack("<H", compute_crc16(data))
    return b"\xa1\x1a" + struct.pack("<HH", 1, len(body)) + body


class FakeDongle:
    def __init__(self):
        self.log, self.reads, self.busy = [], 0, False

    def note(self, what: str):
        self.log.append(what)
        print(what, flush=True)

    async def client(self, reader, writer):
        if self.busy:                                 # the real one has a single slot
            writer.close()
            return
        self.busy = True
        self.note("open")
        try:
            while True:
                head = await reader.readexactly(6)
                rest = await reader.readexactly(struct.unpack("<H", head[4:6])[0])
                writer.write(answer(head + rest))
                await writer.drain()
                self.reads += 1
        except (asyncio.IncompleteReadError, OSError):
            pass
        finally:
            self.busy = False
            self.note("closed")
            writer.close()

    async def start(self, port: int = 0) -> int:
        self.server = await asyncio.start_server(self.client, "127.0.0.1", port, ssl=tls())
        return self.server.sockets[0].getsockname()[1]


async def main():
    dongle = FakeDongle()
    print("port", await dongle.start(int(sys.argv[1]) if len(sys.argv) > 1 else 8000), flush=True)
    await dongle.server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
