"""Build luxlocal/maps/trip2.json from the human-edited register catalog.

Source of truth: luxlocal/maps/catalog.csv (edited by hand).
Run: python tools/build_map.py
"""
import csv, json, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAPS = ROOT / "luxlocal" / "maps"

# Stable keys for fields the UI and logic depend on. Everything else gets a slug.
KEYS = {
    ("input", 0, None): "mode", ("input", 1, None): "pv1_v", ("input", 2, None): "pv2_v", ("input", 3, None): "pv3_v",
    ("input", 4, None): "bat_v", ("input", 5, (0, 7)): "soc", ("input", 5, (8, 15)): "soh",
    ("input", 6, (8, 15)): "state_step", ("input", 7, None): "pv1_w", ("input", 8, None): "pv2_w", ("input", 9, None): "pv3_w",
    ("input", 10, None): "bat_charge_w", ("input", 11, None): "bat_discharge_w",
    ("input", 12, None): "grid_v_r", ("input", 13, None): "grid_v_s", ("input", 14, None): "grid_v_t", ("input", 15, None): "grid_hz",
    ("input", 16, None): "inv_w_r", ("input", 17, None): "rect_w_r", ("input", 18, None): "inv_a_r", ("input", 19, None): "pf_r",
    ("input", 20, None): "eps_v_r", ("input", 21, None): "eps_v_s", ("input", 22, None): "eps_v_t", ("input", 23, None): "eps_hz",
    ("input", 24, None): "eps_w_r", ("input", 25, None): "eps_va_r", ("input", 26, None): "export_w_r", ("input", 27, None): "import_w_r",
    ("input", 28, None): "e_pv1_day", ("input", 29, None): "e_pv2_day", ("input", 30, None): "e_pv3_day",
    ("input", 31, None): "e_inv_day", ("input", 32, None): "e_acchg_day", ("input", 33, None): "e_chg_day", ("input", 34, None): "e_dischg_day",
    ("input", 35, None): "e_eps_day", ("input", 36, None): "e_export_day", ("input", 37, None): "e_import_day",
    ("input", 38, None): "bus1_v", ("input", 39, None): "bus2_v",
    ("input", 40, None): "e_pv1_total", ("input", 42, None): "e_pv2_total", ("input", 44, None): "e_pv3_total",
    ("input", 46, None): "e_inv_total", ("input", 48, None): "e_acchg_total", ("input", 50, None): "e_chg_total",
    ("input", 52, None): "e_dischg_total", ("input", 54, None): "e_eps_total", ("input", 56, None): "e_export_total",
    ("input", 58, None): "e_import_total", ("input", 60, None): "fault_bits", ("input", 62, None): "warning_bits",
    ("input", 64, None): "t_internal", ("input", 65, None): "t_radiator1", ("input", 66, None): "t_radiator2",
    ("input", 67, None): "t_battery", ("input", 69, None): "run_time",
    ("input", 81, None): "bms_max_chg_a", ("input", 82, None): "bms_max_dischg_a", ("input", 83, None): "bms_chg_v_ref",
    ("input", 84, None): "bms_dischg_cutoff_v", ("input", 96, None): "bat_count", ("input", 97, None): "bat_capacity_ah",
    ("input", 98, None): "bat_a", ("input", 99, None): "bms_fault", ("input", 100, None): "bms_warning",
    ("input", 101, None): "cell_v_max", ("input", 102, None): "cell_v_min", ("input", 103, None): "cell_t_max",
    ("input", 104, None): "cell_t_min", ("input", 106, None): "bms_cycles", ("input", 107, None): "bat_v_inv",
    ("input", 120, None): "bus_half_v", ("input", 121, None): "gen_v_r", ("input", 122, None): "gen_hz", ("input", 123, None): "gen_w_r",
    ("input", 124, None): "e_gen_day", ("input", 125, None): "e_gen_total", ("input", 127, None): "gen_v_s", ("input", 128, None): "gen_v_t",
    ("input", 129, None): "eps_w_s", ("input", 130, None): "eps_w_t", ("input", 131, None): "eps_va_s", ("input", 132, None): "eps_va_t",
    ("input", 151, None): "grid_relay_digits", ("input", 153, None): "accouple_w_r",
    ("input", 170, None): "load_w", ("input", 171, None): "e_load_day", ("input", 172, None): "e_load_total",
    ("input", 180, None): "inv_w_s", ("input", 181, None): "inv_w_t", ("input", 182, None): "rect_w_s", ("input", 183, None): "rect_w_t",
    ("input", 184, None): "export_w_s", ("input", 185, None): "export_w_t", ("input", 186, None): "import_w_s", ("input", 187, None): "import_w_t",
    ("input", 188, None): "gen_w_s", ("input", 189, None): "gen_w_t", ("input", 190, None): "inv_a_s", ("input", 191, None): "inv_a_t",
    ("input", 192, None): "pf_s", ("input", 205, None): "pf_t", ("input", 206, None): "accouple_w_s", ("input", 207, None): "accouple_w_t",
    ("input", 114, None): "load_w_r", ("input", 208, None): "load_w_s", ("input", 209, None): "load_w_t", ("input", 232, None): "smartload_w",
    ("holding", 21, None): "func_21", ("holding", 110, None): "func_110", ("holding", 120, None): "func_120",
    ("holding", 179, None): "func_179", ("holding", 233, None): "func_233",
    ("holding", 64, None): "chg_power_kw", ("holding", 65, None): "dischg_power_kw", ("holding", 66, None): "ac_chg_power_kw",
    ("holding", 67, None): "ac_chg_stop_soc", ("holding", 74, None): "chg_first_power_kw", ("holding", 75, None): "chg_first_stop_soc",
    ("holding", 82, None): "forced_dischg_power_kw", ("holding", 83, None): "forced_dischg_stop_soc",
    ("holding", 101, None): "chg_current_a", ("holding", 102, None): "dischg_current_a", ("holding", 103, None): "export_limit",
    ("holding", 105, None): "eod_soc", ("holding", 125, None): "eps_eod_soc", ("holding", 160, None): "ac_chg_start_soc",
    ("holding", 227, None): "stop_chg_soc", ("holding", 225, None): "lcd_password",
}

ENUM_RE = re.compile(r"(-?\d+)\s*=\s*([^;]+)")


def slug(text):
    text = re.sub(r"\(.*?\)", "", text).lower()
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")[:40] or "field"


def parse_bits(b):
    if not b:
        return None
    lo, _, hi = b.partition("-")
    return (int(lo), int(hi or lo))


def num(v):
    try:
        return float(v) if "." in v else int(v)
    except ValueError:
        return None


def group_of(space, addr, name, unit):
    n = name.lower()
    if space == "holding":
        if unit == "hh:mm" or "window" in n or "schedule" in n or addr in (12, 13, 14):
            return "schedule" if addr not in (12, 13, 14) else "clock"
        if any(w in n for w in ("grid connect", "grid reconnect", "neutral", "drms", "anti-island", "lvrt", "gfci", "dci ", "iso ", "insulation", "derating", "q(v)", "pf(p)", "volt-watt", "watt-volt", "trip time", "soft start", "soft-start", "n-pe", "g100", "nec ", "regulation", "grid type")):
            return "grid_code"
        if any(w in n for w in ("generator", "gen ")):
            return "generator"
        if "smart load" in n or "ac couple" in n:
            return "smartload"
        if "eps" in n:
            return "eps"
        if any(w in n for w in ("soc", "charge", "discharge", "battery", "current limit", "float", "equaliz", "lead-acid", "cell")):
            return "battery"
        if any(w in n for w in ("feed-in", "export", "peak shaving", "ct ", "meter")):
            return "grid_export"
        if any(w in n for w in ("grid", "frequency", "q(v)", "pf(p)", "reactive", "power factor", "derating", "volt-watt", "active power", "anti-islanding", "lvrt", "dci", "gfci", "iso")):
            return "grid_code"
        return "system"
    if "energy" in n:
        return "energy"
    if "fault" in n or "warning" in n:
        return "alarms"
    if "module" in n:
        return "bms_modules"
    if any(w in n for w in ("bms", "battery", "cell", "soc", "soh")):
        return "battery"
    if "eps" in n:
        return "eps"
    if "generator" in n:
        return "generator"
    if "pv" in n:
        return "pv"
    if any(w in n for w in ("grid", "import", "export", "inverter", "rectifier", "power factor", "load", "ac couple")):
        return "grid"
    if "temperature" in n or "ntc" in n:
        return "temperature"
    return "system"


CONF = {"yes": "ok", "likely": "likely", "unknown": "unknown", "no": "n/a"}


MODE_UK = {0: "очікування", 1: "аварія", 2: "програмування", 4: "PV з мережею", 8: "заряд від PV", 12: "PV заряджає, з мережею",
           16: "батарея з мережею", 20: "PV і батарея з мережею", 32: "заряд від мережі", 40: "заряд від PV і мережі",
           64: "резерв від батареї", 96: "резерв, батарея заряджається", 128: "резерв від PV", 136: "резерв від PV і заряд",
           192: "резерв від PV і батареї"}


def build():
    rows = list(csv.DictReader((MAPS / "catalog.csv").open(encoding="utf-8-sig"), delimiter=";"))
    fields, used = [], set()
    skip_high = set()
    for i, r in enumerate(rows):
        space, a = r["space"], r["address"]
        if (space, a) in skip_high:
            continue
        name = r["name_en"]
        rng = re.fullmatch(r"(\d+)-(\d+)", a)
        f = {
            "space": space, "name_uk": r["name_uk"], "name_en": name, "unit": r["unit"],
            "scale": num(r["scale"]) if r["scale"] not in ("", "1") else 1,
            "signed": r["signed"] == "yes", "rw": r["rw"] or "R",
            "min": num(r["range_min"]), "max": num(r["range_max"]),
            "risk": r["risk"] or ("none" if r["rw"] != "RW" else "medium"),
            "confidence": CONF.get(r["applies_to_trip2"], "unknown"),
        }
        if isinstance(f["scale"], str) or f["scale"] is None:
            f["scale"] = 1
        if rng:
            lo, hi = int(rng[1]), int(rng[2])
            f.update(addr=lo, count=hi - lo + 1, kind="block")
            if "serial" in name.lower() and "ascii" in name.lower():
                f["kind"] = "ascii"
            if r["unit"] == "hh:mm":
                # expand packed time windows into one field per register
                for k in range(lo, hi + 1):
                    g = dict(f, addr=k, count=1, kind="time_hm",
                             name_uk=f"{r['name_uk']} — слово {k - lo + 1}", name_en=f"{name} word {k - lo + 1}")
                    g["key"] = f"h{k}_time"
                    g["group"] = "schedule"
                    fields.append(g)
                continue
        else:
            f.update(addr=int(a), count=1)
            bits = parse_bits(r["bits"])
            if bits:
                f["bits"] = bits
                f["kind"] = "bool" if bits[0] == bits[1] else "bitfield"
            elif r["unit"] == "hh:mm":
                f["kind"] = "time_hm"
            elif re.search(r"\(low( word)?\)\s*$", name, re.I):
                nxt = rows[i + 1] if i + 1 < len(rows) else None
                if nxt and nxt["space"] == space and nxt["address"] == str(int(a) + 1) and re.search(r"\(high", nxt["name_en"], re.I):
                    f.update(kind="u32", count=2)
                    f["name_en"] = re.sub(r"\s*\(low( word)?\)", "", name, flags=re.I)
                    f["name_uk"] = re.sub(r"\s*\((мол\.?|молодше слово|молодший)\)", "", r["name_uk"])
                    skip_high.add((space, nxt["address"]))
                else:
                    f["kind"] = "s16" if f["signed"] else "u16"
            else:
                f["kind"] = "s16" if f["signed"] else "u16"
        enum = dict(ENUM_RE.findall(r["enum_or_bits"])) if f["kind"] in ("u16", "bitfield") else {}
        if enum and len(enum) >= 2:
            f["enum"] = {int(k): v.strip() for k, v in enum.items()}
        key = KEYS.get((space, f["addr"], f.get("bits")))
        if key is None:
            key = f"{space[0]}{f['addr']}" + (f"_b{f['bits'][0]}" if f.get("bits") else "") + "_" + slug(name)
        if key in used:
            key = f"{key}_{space[0]}{f['addr']}"
        used.add(key)
        f["key"] = key
        f["group"] = "bms_modules" if f["addr"] >= 5000 else ("clock" if space == "holding" and f["addr"] in (12, 13, 14) else group_of(space, f["addr"], name, r["unit"]))
        fields.append(f)

    # Packed byte pairs the catalog lists as one row: split into low/high byte fields.
    SPLIT = {5010: (("soc", "SOC", "%"), ("soh", "SOH", "%")),
             5016: (("cell_no_t_max", "№ комірки з макс. температурою", ""), ("cell_no_t_min", "№ комірки з мін. температурою", "")),
             5017: (("cell_no_v_max", "№ комірки з макс. напругою", ""), ("cell_no_v_min", "№ комірки з мін. напругою", ""))}
    extra = []
    for f in fields:
        if f["space"] == "input" and f["addr"] in SPLIT and not f.get("bits"):
            for (suffix, uk, unit), bits in zip(SPLIT[f["addr"]], ((0, 7), (8, 15))):
                extra.append(dict(f, key=f"i{f['addr']}_module_1_{suffix}", kind="bitfield", bits=bits, unit=unit, scale=1,
                                  name_uk=f"Модуль 1: {uk}", name_en=f"Module 1 {suffix}"))
        if f["space"] == "input" and f["addr"] == 5018:
            f["kind"] = "version"
    fields = [f for f in fields if not (f["space"] == "input" and f["addr"] in SPLIT and not f.get("bits"))] + extra
    fields = [f for f in fields if not (f["space"] == "input" and 115 <= f["addr"] <= 119)]
    fields.append({"space": "input", "addr": 115, "count": 5, "kind": "ascii", "key": "serial", "group": "system",
                   "name_uk": "Серійний номер інвертора", "name_en": "Inverter serial number", "unit": "", "scale": 1,
                   "signed": False, "rw": "R", "min": None, "max": None, "risk": "none", "confidence": "ok",
                   "note": "ASCII, 2 chars per word, low byte first"})

    # BMS module 1 layout (5002..5031) repeats for modules 2..4 at +30 each.
    mod1 = [f for f in fields if f["space"] == "input" and 5002 <= f["addr"] <= 5031 and f["kind"] != "block"]
    fields = [f for f in fields if not (f["space"] == "input" and f["addr"] >= 5032 and f["kind"] == "block" and "Module" in f["name_en"])]
    for f in mod1:
        f["module"] = 1
    for m in (2, 3, 4):
        for f in mod1:
            g = dict(f, addr=f["addr"] + 30 * (m - 1), module=m,
                     name_uk=f["name_uk"].replace("Модуль 1", f"Модуль {m}"),
                     name_en=f["name_en"].replace("Module 1", f"Module {m}"),
                     key=f["key"].replace(str(f["addr"]), str(f["addr"] + 30 * (m - 1))).replace("module_1", f"module_{m}"))
            fields.append(g)

    # Ukrainian operating-mode names (the catalog has English only).
    for f in fields:
        if f["key"] == "mode":
            f["enum"] = {str(k): v for k, v in MODE_UK.items()}

    # Codes text for fault/warning bitmasks.
    codes = {}
    for name in ("fault", "warning"):
        txt = (MAPS / f"{name}_codes.txt").read_text(encoding="utf-8")
        codes[name] = {int(k): v for k, v in re.findall(r"(\d+):\s*\"([^\"]+)\"", txt)}
    out = {"model": "TriP2-LB-3P", "source": "catalog.csv", "codes": codes,
           "fields": sorted(fields, key=lambda f: (f["space"], f["addr"], (f.get("bits") or (0,))[0]))}
    (MAPS / "trip2.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    from collections import Counter
    print(len(out["fields"]), "fields;", Counter((f["space"], f["kind"]) for f in out["fields"]))
    print(Counter((f["space"], f["group"]) for f in out["fields"]))


if __name__ == "__main__":
    build()
