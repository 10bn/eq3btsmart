"""Firmware metadata parsing does not leak the byte after the serial."""

import unittest

from test_setting_ops import load

decode = load("card_ops").decode_device_info


class CardOpsTest(unittest.TestCase):
    def test_device_info(self):
        for trailing in (0x00, 0x7F, 0xFF):
            reply = bytes((1, 202, 0, 0, *(n + 0x30 for n in b"EQ12345678"), trailing))
            self.assertEqual(decode(reply), ("2.02", "EQ12345678"))

    def test_wrong_reply(self):
        for reply in (b"", b"\x02\x01\x01\x02\x04\x2a", b"\x01\x16\x08" + bytes(12)):
            self.assertIsNone(decode(reply))
