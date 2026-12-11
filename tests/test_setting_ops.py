"""Numerical, read-back and framing guards for the settings editor."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import unittest

root = Path(__file__).resolve().parents[1]
def load(name):
    spec = importlib.util.spec_from_file_location(name, root / f"custom_components/10bn_eq3btsmart/{name}.py")
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m

ops = load("setting_ops")
wire = load("sealed_protocol")


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.payload = bytes((42, 34, 7, 24, 3, 5, 80, 21, 3, 4, 1, 1, 1))
        self.current = ops.unpack_settings(b"\x01\x16" + self.payload)

    def test_paired_fields_preserved(self):
        cmd, expected = ops.write_setting(self.current, "eco_temperature", 18.5)
        self.assertEqual((cmd, expected), (bytes((0x11, 42, 37)), 37))
        cmd, expected = ops.write_setting(self.current, "window_minutes", 20)
        self.assertEqual((cmd, expected), (bytes((0x14, 24, 4)), 4))

    def test_screen_toggle_preserves_bar(self):
        cmd, expected = ops.write_setting(self.current, "screen_mask", False, 4)
        self.assertEqual((cmd, expected), (bytes((0x15, 17, 3)), 17))

    def test_descaling_retains_battery_preference(self):
        self.assertEqual(ops.write_setting(self.current, "descale", 2), (bytes((0x17, 2, 1)), 2))

    def test_invalid_values_rejected(self):
        for key, value in (("window_minutes", 17), ("boost_valve", 101), ("temperature_offset", float("nan"))):
            with self.assertRaises(ValueError):
                ops.write_setting(self.current, key, value)

    def test_week_schedule_round_trip_and_padding(self):
        text = "06:00=17; 22:00=21; 24:00=17"
        frame = ops.encode_schedule(2, text)
        self.assertEqual(len(frame), 16)
        self.assertEqual(frame[6:], bytes((34,144)) * 5)
        self.assertEqual(ops.decode_schedule(bytes((0x21,2)) + frame[2:], 2), text)
        for invalid in ("06:01=21; 24:00=18", "06:00=21", "25:00=17", "24:10=20", "12:00=31; 24:00=17", "06:00=19; 05:00=20; 24:00=18"):
            with self.assertRaises(ValueError):
                ops.encode_schedule(2, invalid)

    @unittest.skipUnless(os.environ.get("EQIVA_UPSTREAM_FIXTURES"), "public upstream fixtures not supplied")
    def test_staged_encryption_matches_upstream_firmware(self):
        d = Path(os.environ["EQIVA_UPSTREAM_FIXTURES"])
        data = json.loads((d / "sealed_fixture.json").read_text())
        key, session = map(bytes.fromhex, (data["key"], data["session"]))
        for case in data["staged"]:
            actual = tuple(v.hex() for v in wire.command_frames(key, session, case["seq"], bytes.fromhex(case["inner"])))
            self.assertEqual(actual, tuple(case["writes"]))


if __name__ == "__main__":
    unittest.main()
