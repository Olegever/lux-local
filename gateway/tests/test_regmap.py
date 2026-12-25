"""Register map tests. Run: python -m unittest discover -s tests"""
import sys, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from luxlocal.regmap import default_map

M = default_map()


class Decode(unittest.TestCase):
    def test_keys_unique_and_core_present(self):
        keys = [f.key for f in M.fields]
        self.assertEqual(len(keys), len(set(keys)))
        for k in ("mode", "soc", "grid_v_r", "grid_v_s", "grid_v_t", "load_w", "e_import_total", "serial",
                  "chg_power_kw", "forced_dischg_stop_soc", "fault_bits", "warning_bits"):
            self.assertIn(k, M.by_key)

    def test_scaling_and_sign(self):
        self.assertEqual(M["grid_v_r"].decode({12: 2232}), 223.2)
        self.assertEqual(M["grid_hz"].decode({15: 5007}), 50.07)
        self.assertEqual(M["bat_a"].decode({98: 0xFF71}), -14.3)       # s16, 0.1 A
        self.assertIsNone(M["grid_v_r"].decode({}))                    # missing word -> no value

    def test_u32_and_packed(self):
        self.assertEqual(M["e_import_total"].decode({58: 32809, 59: 0}), 3280.9)
        self.assertEqual(M["e_pv1_total"].decode({40: 0x0001, 41: 0x0001}), round(65537 * 0.1, 6))
        self.assertEqual(M["soc"].decode({5: 25422}), 78)               # 0x634E: SOH 99, SOC 78
        self.assertEqual(M["soh"].decode({5: 25422}), 99)
        self.assertEqual(M["i5018_module_1_firmware_version"].decode({5018: 0x0608}), "6.8")

    def test_time_window_packing(self):
        f = M["h68_ac_charge_window_1_start"]
        self.assertEqual(f.decode({68: 23}), "23:00")                  # low byte hour
        self.assertEqual(f.decode({68: 7 | 30 << 8}), "07:30")         # high byte minute
        self.assertEqual(f.encode("07:30"), 7 | 30 << 8)
        with self.assertRaises(ValueError):
            f.encode("24:00")

    def test_tenth_kw_power_limits(self):
        f = M["ac_chg_power_kw"]                                       # H66 is 0.1 kW on TriP2
        self.assertEqual(f.decode({66: 90}), 9.0)
        self.assertEqual(f.encode(9), 90)

    def test_bits(self):
        h21 = {21: 0x73D5}
        self.assertTrue(M["h21_b0_eps_enable"].decode(h21))
        self.assertFalse(M["h21_b10_forced_discharge_enable"].decode(h21))
        self.assertTrue(M["h21_b7_ac_charge_enable"].decode(h21))

    def test_serial_and_alarms(self):
        w = {115: 12336, 116: 12336, 117: 12353, 118: 12336, 119: 12336}
        self.assertEqual(M["serial"].decode(w), "0000A00000")
        a = M.alarms({60: 0, 61: 0, 62: 0, 63: 0x0003})
        self.assertEqual([x["code"] for x in a], ["W016", "W017"])

    def test_bms_module_blocks(self):
        self.assertEqual(M["i5040_module_2_soc"].decode({5040: 0x6425}), 37)
        self.assertEqual(M["i5038_module_2_voltage"].unit, "V")


if __name__ == "__main__":
    unittest.main()
