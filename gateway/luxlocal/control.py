"""Writing holding registers, with every guard in one place.

A write goes: policy check -> fresh read (must equal what the caller saw) -> preconditions ->
single FC6 write (library checks the ACK echoes our value) -> read back after a pause -> event.
The read-back decides: over a weak link the inverter may take a value while its answer gets lost.
Nothing is ever repeated here. An unclear outcome (nothing read back) is told to the caller as it is.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
import uuid

from . import editable

log = logging.getLogger("luxlocal.control")

# Never written by this app, whatever the config says.
DENY = {11, 12, 13, 14, 15, 112, 203, 205, 225, 260} | set(range(262, 367))
DENY_GROUPS = {"grid_code", "clock"}
# Registers of flags that hold dangerous bits next to harmless ones (H21 also has standby, EPS and anti-islanding):
# only these bits may ever change, and the rest must stay exactly as just read.
BITS = {21: 1 << 7 | 1 << 10 | 1 << 11,      # AC charge, forced discharge, charge first
        120: 0b111 << 1}                     # what starts the AC charge

SETTLE_S = 1.5                               # the inverter needs a moment before it shows the new value


class WriteRefused(Exception):
    """The write was not attempted (policy, stale view, precondition)."""


class WriteFailed(Exception):
    """The write was attempted, but its result is not confirmed. Check the read-back."""


def _mask(f) -> int:
    lo, hi = f.bits
    return ((1 << (hi - lo + 1)) - 1) << lo


def allowed(cfg, rmap) -> set[int]:
    """write_allow holds register numbers and names of groups from editable.py, e.g. ["ac_charge", 105]."""
    out = set()
    for x in cfg.write_allow:
        if isinstance(x, str) and x in editable.GROUPS:
            out |= {rmap.by_key[i.key].addr for i in editable.GROUPS[x][1] if i.key in rmap.by_key}
        elif type(x) is int:
            out.add(x)
    return out


def allowed_bits(cfg, rmap, addr: int) -> int:
    """Bits of a flag register that the config permits: all in BITS for its number, only the group's own for a group."""
    if any(type(x) is int and x == addr for x in cfg.write_allow):
        return BITS[addr]
    mask = 0
    for x in cfg.write_allow:
        if isinstance(x, str) and x in editable.GROUPS:
            for i in editable.GROUPS[x][1]:
                f = rmap.by_key.get(i.key)
                if f and f.addr == addr and f.bits:
                    mask |= _mask(f)
    return mask & BITS[addr]


def item_allowed(cfg, rmap, key: str) -> bool:
    """Whether the config permits changing this setting of editable.py."""
    f = rmap[key]
    return f.addr in allowed(cfg, rmap) and (f.addr not in BITS or bool(_mask(f) & allowed_bits(cfg, rmap, f.addr)))


def blocked(cfg, rmap, addr: int | None = None) -> str | None:
    """Why the owner's config does not permit writing (this register), or None."""
    if cfg.writes_enabled is not True:
        return "запис вимкнено (writes_enabled=false)"
    if cfg.write_model != rmap.model:
        return f"запис перевірено лише для {rmap.model}: вкажіть модель у write_model, якщо у вас саме вона"
    if addr is not None and addr not in allowed(cfg, rmap):
        return f"H{addr} немає в списку дозволених (write_allow)"
    return None


def blocked_on(gw, addr: int | None = None) -> str | None:
    """The same for the inverter that is connected now: one that did not prove to be the checked model is only read."""
    if not gw.recognised:
        return "для цієї моделі інвертора карту регістрів не перевірено, запис заборонено"
    if not gw.proven:
        return "інвертор ще не назвав свою модель після з'єднання"
    if gw.storage:                                   # a change nobody could trace or take back
        return "шлюз зараз не може вести журнал, запис заборонено"
    return blocked(gw.cfg, gw.map, addr)


def check_policy(cfg, rmap, addr: int, value: int, expect: int | None = None, limits: bool = True) -> list:
    """limits=False: the narrower limits of editable.py do not count, so that an undo can bring back what was there before."""
    why = blocked(cfg, rmap, addr)
    if why:
        raise WriteRefused(why)
    if addr in DENY:
        raise WriteRefused(f"H{addr} заборонено для запису")
    if not (isinstance(value, int) and 0 <= value <= 0xFFFF):
        raise WriteRefused("значення поза 0..65535")
    fields = [f for f in rmap.space("holding") if addr in f.addresses]
    if not fields:
        raise WriteRefused(f"H{addr} відсутній у мапі")
    items = {f.key: editable.BY_KEY[f.key] for f in fields if f.key in editable.BY_KEY}
    if not items:                                    # a number in write_allow opens nothing that editable.py does not list
        raise WriteRefused(f"H{addr} заборонено для запису")
    if addr in BITS:
        if expect is None:
            raise WriteRefused(f"H{addr}: для бітового регістра потрібне поточне значення")
        may = allowed_bits(cfg, rmap, addr)
        if (value ^ expect) & ~may & 0xFFFF:
            raise WriteRefused(f"H{addr}: змінюються заборонені біти ({(value ^ expect) & ~may & 0xFFFF:#06x})")
        fields = [f for f in fields if f.bits and _mask(f) & BITS[addr]]
    for f in fields:
        if f.group in DENY_GROUPS or f.risk == "high" or f.rw != "RW":
            raise WriteRefused(f"H{addr} ({f.name_uk}): група {f.group}, ризик {f.risk}, доступ {f.rw}")
        if f.count != 1 or f.kind not in ("u16", "s16", "bool", "bitfield", "time_hm"):
            raise WriteRefused(f"{f.name_uk}: тип {f.kind} ({f.count} регістри) одним записом не змінюється")
        if f.bits is None and f.kind in ("u16", "s16"):
            v = f.decode({addr: value})
            if f.min is not None and f.max is not None and not (f.min <= v <= f.max):
                raise WriteRefused(f"{f.name_uk}: {v} поза межами {f.min}..{f.max}")
            item = items.get(f.key)
            if limits and item and item.lo is not None and not item.lo <= v <= item.hi:
                raise WriteRefused(f"{f.name_uk}: {v} поза межами {item.lo:g}..{item.hi:g}")
        if f.kind == "bitfield" and f.enum and f.decode({addr: value}) not in f.enum:
            raise WriteRefused(f"{f.name_uk}: немає варіанта {f.decode({addr: value})}")
        if f.kind == "time_hm" and not (value & 0xFF <= 23 and value >> 8 <= 59):
            raise WriteRefused(f"{f.name_uk}: {value & 0xFF:02d}:{value >> 8:02d} — не час")
    # a register of bit flags: only the mapped bits may change, every other bit must stay as it is
    bit_fields = [f for f in fields if f.bits is not None]
    if bit_fields:
        if expect is None:
            raise WriteRefused(f"H{addr}: для бітового регістра потрібне поточне значення")
        mask = 0
        for f in bit_fields:
            mask |= _mask(f)
        if (value ^ expect) & ~mask & 0xFFFF:
            raise WriteRefused(f"H{addr}: змінюються біти поза описаними ({(value ^ expect) & ~mask & 0xFFFF:#06x})")
    return fields


async def write_register(gw, addr: int, value: int, expect: int, preconditions=(), reason: str = "",
                         source: str = "app", batch: str | None = None, undo_of: str | None = None, *, guard=None) -> dict:
    """preconditions: list of (addr, mask, required) checked on a fresh read of those registers.
    source: "app" or "auto"; batch joins the writes of one action, so that they are undone together."""
    why = blocked_on(gw, addr)
    if why:
        raise WriteRefused(why)
    fields = check_policy(gw.cfg, gw.map, addr, value, expect, limits=undo_of is None)

    async def fresh(a: int) -> int:
        try:
            return (await link.read("holding", a, 1))[0]
        except Exception as e:                       # nothing has been written yet
            raise WriteRefused(f"не вдалося перечитати H{a} перед записом ({type(e).__name__})") from e

    def check_current():
        if guard is not None and not guard():
            raise WriteRefused("Автоматичну команду скасовано")

    link = gw.link
    async with gw.write_lock:
        check_current()
        if gw.link is not link:                      # the setup page connected another one while this write waited
            raise WriteRefused("з'єднання з інвертором щойно змінили, перечитайте налаштування")
        if not link.connected or not hasattr(link, "write_single"):
            raise WriteRefused("немає з'єднання з донглом")
        why = blocked_on(gw, addr)                   # a reconnect while this write waited may have found another inverter
        if why:
            raise WriteRefused(why)
        cur = await fresh(addr)
        if cur != expect:
            gw.reread_settings()
            raise WriteRefused(f"H{addr} зараз {cur}, а очікувалось {expect}: дані застаріли, перечитайте")
        for paddr, mask, req in preconditions:
            w = await fresh(paddr)
            if w & mask != req:
                raise WriteRefused(f"передумова не виконана: H{paddr} & {mask:#06x} = {w & mask:#06x}, треба {req:#06x}")
        def before_send():
            check_current()
            why = blocked_on(gw, addr)
            if why or gw.link is not link:
                raise WriteRefused(why or "немає з'єднання з донглом")
            log.warning("WRITE H%d: %d -> %d (%s)", addr, cur, value, reason)
            gw.store.link_event(gw.store.clock.now(), "write", f"H{addr}: {cur} -> {value} ({reason})")

        guarded = getattr(link, "guarded_send", False)
        if not guarded:
            before_send()
        try:
            if guarded:
                await link.write_single(addr, value, before_send=before_send)
            else:
                await link.write_single(addr, value)
        except WriteRefused:
            raise
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
        else:
            err = None
        await asyncio.sleep(SETTLE_S)
        try:
            back = (await link.read("holding", addr, 1))[0]
        except Exception as e:
            back, err = None, (err or "") + f"; read-back: {type(e).__name__}: {e}"
    ok = back == value
    if ok and err:
        log.warning("H%d: the answer got lost, but the inverter holds the new value (%s)", addr, err)
    gw.written[addr] = time.monotonic()           # a poll that began earlier must not bring the old value back
    names = "; ".join(f"{f.name_uk}: {editable.say(f, {addr: cur})} → {editable.say(f, {addr: value})}" for f in fields
                      if f.raw({addr: cur}) != f.raw({addr: value})) or f"H{addr}: {value}"
    t = gw.store.clock.now()
    if back is not None:
        gw.words["holding"][addr] = back
        gw.word_time["holding"][addr] = t
    if source == "auto":
        who = "Автоматика повернула" if undo_of else "Автоматика змінила"
    else:
        who = "Повернуто попереднє" if undo_of else "Записано з застосунку"
    text = (f"{who}: {names} (перевірено зчитуванням)" if ok else
            f"ЗАПИС НЕ ПІДТВЕРДЖЕНО H{addr}: хотіли {value}, зчитано {back}; {err or ''}")
    try:
        if back is not None:
            gw.store.update_settings(t, {addr: back})
        gw.store.add_event(t, "setting", f"write_H{addr}", text,
                           {"addr": addr, "old": cur, "new": value, "readback": back, "ok": ok, "reason": reason,
                            "error": err, "source": source, "batch": batch or uuid.uuid4().hex[:12], "undo_of": undo_of})
        gw.store.link_event(t, "write_ok" if ok else "write_fail", f"H{addr} read-back {back} {err or ''}")
    except sqlite3.Error as e:                       # the inverter has been changed: whoever asked must learn how it ended
        log.error("not recorded (%s): %s", e, text)
    gw.settings_changed()
    result = {"ok": ok, "addr": addr, "before": cur, "written": value, "readback": back, "error": err, "t": t}
    if not ok:
        raise WriteFailed(result)
    return result


async def _write_all(gw, words: list[tuple[int, int, int]], reason: str, undo_of: str | None = None) -> dict:
    """[(addr, value, expect)] one after another. Stops at the first that is not confirmed; says what was already written."""
    for addr, value, expect in words:                  # all are checked before the first is written
        check_policy(gw.cfg, gw.map, addr, value, expect, limits=undo_of is None)
    batch, done = uuid.uuid4().hex[:12], []
    for addr, value, expect in words:
        try:
            await write_register(gw, addr, value, expect, reason=reason, batch=batch, undo_of=undo_of)
        except (WriteRefused, WriteFailed) as e:
            if not done:
                raise
            why = str(e) if isinstance(e, WriteRefused) else f"запис H{addr} не підтверджено"
            raise WriteFailed({"ok": False, "batch": batch, "done": done, "error": f"Записано лише частину змін ({len(done)} з {len(words)}): {why}"})
        done.append(addr)
    return {"ok": True, "batch": batch, "done": done}


async def set_settings(gw, changes: list[dict]) -> dict:
    """Changes from the page: [{key, value, was}], `was` is what the page showed. Bits of one register go in one write."""
    regs: dict[int, list[int]] = {}
    for c in changes:
        item = editable.BY_KEY.get(c.get("key"))
        if item is None or item.key not in gw.map.by_key:
            raise WriteRefused("цей параметр звідси не змінюється")
        f = gw.map[item.key]
        cur = gw.words["holding"].get(f.addr)
        if cur is None:
            raise WriteRefused("налаштування ще не прочитані з інвертора")
        if f.decode({f.addr: cur}) != c.get("was"):
            raise WriteRefused(f"{item.label or f.name_uk}: значення вже інше, оновіть сторінку")
        r = regs.setdefault(f.addr, [cur, cur])
        try:
            r[0] = editable.to_word(f, item, c.get("value"), r[0])
        except ValueError as e:
            raise WriteRefused(str(e)) from None
    words = [(a, new, cur) for a, (new, cur) in sorted(regs.items()) if new != cur]
    if not words:
        raise WriteRefused("нічого не змінено")
    # numbers and windows first, the switches (H21, H120) last: nothing starts with half of its settings
    return await _write_all(gw, sorted(words, key=lambda w: w[0] in BITS), "з дашборда")


def journal(gw, limit: int = 30) -> list[dict]:
    """Latest confirmed and unconfirmed writes, grouped by action, newest first. `undo` = can be taken back right now."""
    out: dict[str, dict] = {}
    restored, uncertain = {}, {}
    events = gw.store.write_events(401)
    for e in events[:400]:
        d = e["data"] or {}
        b = d.get("batch") or f"event-{e['id']}"
        if d.get("undo_of"):
            result = restored if d.get("ok") else uncertain
            result.setdefault(d["undo_of"], set()).add(d["addr"])
        g = out.setdefault(b, {"batch": b, "t": e["t"], "source": d.get("source", "app"), "back": bool(d.get("undo_of")), "ok": True, "texts": [], "regs": []})
        g["ok"] = g["ok"] and bool(d.get("ok"))
        g["texts"].insert(0, e["text"])
        g["regs"].insert(0, (d["addr"], d["old"], d["new"]))
    rows = list(out.values())[:limit]
    for g in rows:
        batch = g["batch"]
        done = restored.get(batch, set())
        remaining = {a for a, _, _ in g["regs"]} - done
        # Never offer a retry for an uncertain result, or undo a truncated batch.
        truncated = len(events) > 400 and (events[400]["data"] or {}).get("batch") == batch
        g["undone"] = not remaining and not truncated
        g["partial"] = bool((done or uncertain.get(batch)) and not g["undone"])
        g["remaining"] = sorted(remaining) if g["partial"] else []
        g["undo"] = (g["ok"] and not g["back"] and g["source"] == "app" and not truncated
                     and not done and batch not in uncertain and _undo_words(gw, g["regs"]) is not None)
    return rows


def _undo_words(gw, regs) -> list[tuple[int, int, int]] | None:
    """What to write to take the change back; None when a value has been changed again since."""
    out = []
    for addr, old, new in reversed(regs):
        cur = gw.words["holding"].get(addr)
        touched = (old ^ new) if addr in BITS else 0xFFFF
        if cur is None or (cur ^ new) & touched:
            return None
        out.append((addr, (cur & ~touched) | (old & touched), cur))
    return out


async def undo(gw, batch: str) -> dict:
    g = next((g for g in journal(gw, 400) if g["batch"] == batch), None)
    if g is None or not g["undo"]:
        raise WriteRefused("цю зміну вже не повернути: значення відтоді змінилося або запис не був підтверджений")
    return await _write_all(gw, _undo_words(gw, g["regs"]), "повернення попередніх значень", undo_of=batch)
