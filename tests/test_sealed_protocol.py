"""Public and synthetic test vectors only; no installation credentials."""

import importlib.util
import json
import os
from pathlib import Path
import unittest

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESCCM

root = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "sealed_protocol",
    root / "custom_components/dbuezas_eq3btsmart/sealed_protocol.py",
)
protocol = importlib.util.module_from_spec(spec)
spec.loader.exec_module(protocol)


class ProtocolTest(unittest.TestCase):
    key = bytes(range(16))
    mac = "02:00:00:00:00:01"
    session = bytes(range(8))

    def test_numeric_fields_preserve_both_temperatures(self):
        group, data = protocol.decode_payload(bytes.fromhex("02a80702a4060cd70c2f32"))
        self.assertEqual(group, "numbers")
        self.assertEqual(data, {"temperature": 19.6, "target": 17, "voltage": 3.287, "valve": 50})

    def test_flags_invert_lock_and_support_old_layout(self):
        group, values = protocol.decode_payload(bytes.fromhex("09010f01150019011f012d01"))
        self.assertEqual(group, "flags")
        self.assertEqual(values, {"mode": 1, "boost": True, "low_battery": False,
                                  "connected": True, "child_lock": False, "window_open": True})
        group, values = protocol.decode_payload(bytes.fromhex("2d001f000f0015010900"))
        self.assertEqual(group, "flags")
        self.assertTrue(values["child_lock"])
        self.assertTrue(values["low_battery"])
        self.assertNotIn("connected", values)

    def test_tampered_packets_and_wrong_key_fail_closed(self):
        counter = (12).to_bytes(4, "little")
        clear = bytes.fromhex("02a80702a4060cd70c2f32")
        cipher = AESCCM(self.key, tag_length=4).encrypt(
            bytes.fromhex("020000000001d2fc41") + counter, clear, None
        )
        frame = b"\x41" + cipher[:-4] + counter + cipher[-4:]
        self.assertEqual(protocol.advertisement(self.key, self.mac, frame)[:2], (12, "numbers"))
        with self.assertRaises(InvalidTag):
            protocol.advertisement(bytes(16), self.mac, frame)
        with self.assertRaises(InvalidTag):
            protocol.advertisement(self.key, self.mac, frame[:-1] + bytes((frame[-1] ^ 1,)))
        with self.assertRaises(ValueError):
            protocol.advertisement(self.key, self.mac, b"\x40" + frame[1:])

    def test_validation(self):
        self.assertEqual(protocol.encode_target(21.5), b"\x41\x2b")
        for value in (4.5, 30, 21.1, float("nan")):
            with self.assertRaises(ValueError):
                protocol.encode_target(value)
        for value in ("not-a-key", "de ad", "a" * 31):
            with self.assertRaises(ValueError):
                protocol.parse_key(value)

    @unittest.skipUnless(os.environ.get("EQIVA_UPSTREAM_FIXTURES"), "public upstream fixtures not supplied")
    def test_dbuezas_firmware_fixtures(self):
        fixtures = Path(os.environ["EQIVA_UPSTREAM_FIXTURES"])
        data = json.loads((fixtures / "sealed_fixture.json").read_text())
        key, session = map(bytes.fromhex, (data["key"], data["session"]))
        for case in data["inline"]:
            self.assertEqual(protocol.command_frame(key, session, case["seq"], bytes.fromhex(case["inner"])).hex(), case["frame"])
        for case in data["uplink"]:
            self.assertEqual(protocol.reply_part(key, session, bytes.fromhex(case["frame"])), (case["ctr"], case["more"], bytes.fromhex(case["plain"])))
        data = json.loads((fixtures / "bthome_fixture.json").read_text())
        self.assertTrue(data["synthetic"])
        mac = ":".join(data["mac"][i:i+2] for i in range(0, 12, 2))
        for case in data["adverts"]:
            if case["device_info"] != 0x41:
                continue
            counter, *_ = protocol.advertisement(bytes.fromhex(data["key"]), mac, bytes.fromhex(case["raw"]))
            self.assertEqual(counter, case["counter"])


if __name__ == "__main__":
    unittest.main()
