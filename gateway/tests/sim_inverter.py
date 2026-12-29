"""An inverter in memory for tests: a weak grid that sags under the charge, a battery that fills, registers that can be written.

It has the calls of link.DongleLink, so the gateway and control.py run unchanged. Nothing here can reach a real dongle.
"""
from datetime import datetime

FLAGS = 1 << 15 | 1 << 9 | 1 << 8 | 1 << 7 | 1 << 4 | 1             # H21: on, EPS, anti-islanding, AC charge ...


def hm(text: str) -> int:
    h, m = map(int, text.split(":"))
    return h | m << 8


class SimInverter:
    def __init__(self, volts=230.0, sag=2.5, load_w=900, soc=40, window=("23:00", "07:00"), power_kw=8.0):
        self.volts, self.sag, self.load_w, self.soc = volts, sag, load_w, soc      # sag: volts lost on each phase per kW of charge
        self.now = datetime.now()
        self.connected, self.keep, self.writes = True, True, []       # keep=False: takes a write and forgets it
        self.lose = None                              # "ack": the value is taken, its answer is lost; "link": and nothing can be read right after
        self.deaf = 0                                 # that many reads fail
        self.charging = True
        self.h = {a: 0 for a in range(367)}
        self.h.update({21: FLAGS, 25: 1850, 26: 2640, 64: 120, 65: 120, 66: round(power_kw * 10), 67: 100, 68: hm(window[0]), 69: hm(window[1]),
                       74: 50, 75: 100, 82: 50, 83: 20, 101: 140, 102: 140, 105: 20, 120: 1 << 1 | 1 << 6, 125: 10, 160: 30, 227: 100})
        self.pv_day_kwh = 0.0

    @property
    def charge_kw(self) -> float:
        on = self.charging and self.h[21] >> 7 & 1 and self.soc < self.h[67]
        return self.h[66] / 10 if on else 0.0

    @property
    def grid_v(self) -> float:
        return self.volts - self.sag * self.charge_kw

    def _input(self) -> dict:
        w = {a: 0 for a in range(233)}
        rect, v = round(self.charge_kw * 1000 / 3), round(self.grid_v * 10)
        w.update({0: 32 if rect else 16, 4: 520, 5: int(self.soc) | 100 << 8, 10: rect * 3, 12: v, 13: v + 20, 14: v + 30, 15: 5000,
                  17: rect, 182: rect, 183: rect, 20: 2300, 21: 2300, 22: 2300, 23: 5000, 28: round(self.pv_day_kwh * 10)})
        for a in (27, 186, 187):
            w[a] = rect + self.load_w // 3
        w[97] = 300                                                  # battery capacity, Ah
        return w

    async def connect(self):
        self.connected = True

    async def close(self):
        self.connected = False

    async def read(self, space, addr, count):
        if self.deaf:
            self.deaf -= 1
            raise TimeoutError
        n = self.now
        self.h.update({12: n.year - 2000 | n.month << 8, 13: n.day | n.hour << 8, 14: n.minute | n.second << 8})
        src = self._input() if space == "input" else self.h
        if addr not in src:
            raise ValueError(f"no data for {space}{addr}")
        return [src.get(a, 0) for a in range(addr, addr + count)]

    async def write_single(self, addr, value):
        self.writes.append((addr, value))
        if self.keep:
            self.h[addr] = value
        if self.lose:
            self.deaf = int(self.lose == "link")
            raise TimeoutError
