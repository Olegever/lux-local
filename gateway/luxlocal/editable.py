"""Settings of the inverter that the dashboard may change, with limits of its own.

The register map describes everything the inverter has; this list is much shorter on purpose. A setting is here only when it is
confirmed on a TriP2-LB-3P 15K, a wrong value cannot cut the home off at once, and it is stored in one register.
Limits are in the units people see (kW, %, A) and are narrower than what the register accepts.
"""
from __future__ import annotations

from dataclasses import dataclass

MAX_KW = 15.0                         # the tested model; the register itself would accept 6553.5


@dataclass(frozen=True)
class Item:
    key: str                          # key in the register map
    lo: float | None = None
    hi: float | None = None
    step: float = 1
    label: str = ""                   # when the name in the map is too technical


# group id (also usable in write_allow) -> (title, items)
GROUPS: dict[str, tuple[str, list[Item]]] = {
    "ac_charge": ("Заряд від мережі", [
        Item("h21_b7_ac_charge_enable", label="Заряджати від мережі"),
        Item("ac_chg_power_kw", 0.5, MAX_KW, 0.1, "Потужність"),
        Item("h120_b1_ac_charge_type", label="За чим починати"),
        Item("ac_chg_start_soc", 0, 90, 1, "Починати, коли заряд нижче"),
        Item("ac_chg_stop_soc", 10, 100, 1, "Заряджати до"),
        Item("h68_ac_charge_window_1_start", label="Вікно 1, початок"), Item("h69_ac_charge_window_1_end", label="Вікно 1, кінець"),
        Item("h70_ac_charge_window_2_start", label="Вікно 2, початок"), Item("h71_ac_charge_window_2_end", label="Вікно 2, кінець"),
        Item("h72_ac_charge_window_3_start", label="Вікно 3, початок"), Item("h73_ac_charge_window_3_end", label="Вікно 3, кінець")]),
    "limits": ("Межі батареї", [
        Item("chg_power_kw", 1, MAX_KW, 0.1, "Потужність заряду, найбільше"),
        Item("dischg_power_kw", 1, MAX_KW, 0.1, "Потужність розряду, найбільше"),
        Item("chg_current_a", 5, 140, 1, "Струм заряду, найбільше"),
        Item("dischg_current_a", 20, 140, 1, "Струм розряду, найбільше"),
        Item("eod_soc", 10, 90, 1, "Розряджати до, коли мережа є"),
        Item("eps_eod_soc", 5, 50, 1, "Розряджати до, коли мережі немає"),
        Item("stop_chg_soc", 50, 101, 1, "Зупиняти будь-який заряд на")]),
    "charge_first": ("Спершу батарея (Charge first)", [
        Item("h21_b11_charge_priority_enable", label="Сонце спершу в батарею"),
        Item("chg_first_power_kw", 0.5, MAX_KW, 0.1, "Потужність"),
        Item("chg_first_stop_soc", 10, 100, 1, "Заряджати до"),
        Item("h76_time", label="Вікно 1, початок"), Item("h77_time", label="Вікно 1, кінець"),
        Item("h78_time", label="Вікно 2, початок"), Item("h79_time", label="Вікно 2, кінець"),
        Item("h80_time", label="Вікно 3, початок"), Item("h81_time", label="Вікно 3, кінець")]),
    "forced_discharge": ("Примусовий розряд", [
        Item("h21_b10_forced_discharge_enable", label="Розряджати примусово"),
        Item("forced_dischg_power_kw", 0.5, MAX_KW, 0.1, "Потужність"),
        Item("forced_dischg_stop_soc", 10, 100, 1, "Розряджати до"),
        Item("h84_time", label="Вікно 1, початок"), Item("h85_time", label="Вікно 1, кінець"),
        Item("h86_time", label="Вікно 2, початок"), Item("h87_time", label="Вікно 2, кінець"),
        Item("h88_time", label="Вікно 3, початок"), Item("h89_time", label="Вікно 3, кінець")]),
}
AC_CHARGE_TYPE = {0: "лише вікно часу", 1: "за часом", 2: "за напругою батареї", 3: "за зарядом батареї"}
BY_KEY = {i.key: i for _, items in GROUPS.values() for i in items}


def say(field, words: dict) -> str:
    """The value as the journal shows it."""
    v = field.decode(words)
    if isinstance(v, bool):
        return "так" if v else "ні"
    return AC_CHARGE_TYPE.get(v, str(v)) if field.key == "h120_b1_ac_charge_type" else str(v)


def to_word(field, item: Item, value, current: int) -> int:
    """The register word with this setting changed. ValueError with a text for the page when the value is not acceptable."""
    name = item.label or field.name_uk
    if field.kind == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"{name}: потрібно так або ні")
        bit = 1 << field.bits[0]
        return current | bit if value else current & ~bit
    if field.kind == "bitfield":
        if type(value) is not int or value not in field.enum:
            raise ValueError(f"{name}: немає такого варіанта")
        lo, hi = field.bits
        mask = ((1 << (hi - lo + 1)) - 1) << lo
        return (current & ~mask) | (value << lo)
    if field.kind == "time_hm":
        try:
            if not isinstance(value, str) or len(value) != 5:
                raise ValueError
            return field.encode(value)
        except ValueError:
            raise ValueError(f"{name}: потрібен час, як-от 23:30") from None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not item.lo <= value <= item.hi:
        raise ValueError(f"{name}: від {item.lo:g} до {item.hi:g} {field.unit}".replace(".", ",").replace("kW", "кВт").rstrip())
    word = field.encode(value)
    if abs(word * field.scale - value) > 1e-6:
        raise ValueError(f"{name}: крок {item.step:g}".replace(".", ","))
    return word
