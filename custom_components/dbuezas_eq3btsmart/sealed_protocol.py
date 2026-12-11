"""Authenticated transport and ordered BTHome records for Eqiva firmware 2.x."""

from __future__ import annotations

import re

from cryptography.hazmat.primitives.ciphers.aead import AESCCM

BTHOME = "0000fcd2-0000-1000-8000-00805f9b34fb"
WRITE = "2e3fa1b0-5a55-4c0d-9e11-0b130a1c0001"
REPLY = "2e3fa1b0-5a55-4c0d-9e11-0b130a1c0002"
FLAG_NAMES = {
    0x09: "mode",
    0x0F: "boost",
    0x15: "low_battery",
    0x19: "connected",
    0x1F: "child_lock",
    0x2D: "window_open",
}


def parse_key(value: str) -> bytes:
    """Parse one user-provisioned 128-bit key."""
    if not isinstance(value, str) or not re.fullmatch(r"[a-fA-F0-9]{32}", value.strip()):
        raise ValueError("Expected 32 hexadecimal characters")
    return bytes.fromhex(value)


def mac_bytes(mac: str) -> bytes:
    if not re.fullmatch(r"(?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}", mac):
        raise ValueError("Invalid Bluetooth address")
    return bytes.fromhex(mac.replace(":", ""))


def nonce(session: bytes, counter: int, direction: int) -> bytes:
    if len(session) != 8 or not 0 <= counter <= 65535 or direction not in (0, 1):
        raise ValueError("Invalid sealed nonce")
    return session + counter.to_bytes(2, "little") + bytes((direction, 0, 0))


def command_frame(key: bytes, session: bytes, seq: int, value: bytes) -> bytes:
    """Encode the short commands the integration supports."""
    if not 1 <= len(value) <= 8:
        raise ValueError("Invalid short command length")
    cipher = AESCCM(key, tag_length=4).encrypt(nonce(session, seq, 0), value, None)
    return b"\x55" + seq.to_bytes(2, "little") + cipher[-4:] + bytes((len(value),)) + cipher[:-4]


def reply_part(key: bytes, session: bytes, raw: bytes):
    if len(raw) < 8 or raw[0] not in (0x55, 0x59):
        raise ValueError("Malformed sealed reply")
    counter = int.from_bytes(raw[1:3], "little")
    payload = AESCCM(key, tag_length=4).decrypt(nonce(session, counter, 1), raw[3:], None)
    return counter, raw[0] == 0x59, payload


def decode_payload(data: bytes):
    """Preserve duplicate temperature IDs and accept both documented flag layouts."""
    if len(data) == 11 and [data[i] for i in (0, 3, 6, 9)] == [2, 2, 12, 47]:
        return "numbers", {
            "temperature": int.from_bytes(data[1:3], "little", signed=True) / 100,
            "target": int.from_bytes(data[4:6], "little", signed=True) / 100,
            "voltage": int.from_bytes(data[7:9], "little") / 1000,
            "valve": data[10],
        }
    if len(data) in (10, 12):
        ids = data[::2]
        if len(set(ids)) == len(ids) and set(ids) in (
            set(FLAG_NAMES), set(FLAG_NAMES) - {0x19}
        ):
            return "flags", {
                FLAG_NAMES[obj]: (value if obj == 0x09 else not value if obj == 0x1F else bool(value))
                for obj, value in zip(ids, data[1::2])
            }
    if len(data) == 11 and [data[i] for i in (0, 2, 4, 6, 8)] == [0, 58, 58, 58, 60]:
        values = {name: data[i] for name, i in (("boost", 3), ("mode", 5), ("comfort", 7)) if data[i]}
        if data[9] and data[10]:
            values.update(wheel=data[9], steps=data[10])
        return "event", {"packet_id": data[1], **values}
    return "unknown", {}


def advertisement(key: bytes, mac: str, raw: bytes):
    """Authenticate and decode an encrypted BTHome packet; ignore plaintext."""
    if len(raw) < 11 or raw[0] != 0x41:
        raise ValueError("Not an encrypted Eqiva advertisement")
    counter = raw[-8:-4]
    clear = AESCCM(key, tag_length=4).decrypt(
        mac_bytes(mac) + b"\xd2\xfc\x41" + counter, raw[1:-8] + raw[-4:], None
    )
    group, values = decode_payload(clear)
    return int.from_bytes(counter, "little"), group, values


def encode_target(temp: float) -> bytes:
    if not 5 <= temp <= 29.5 or temp * 2 != int(temp * 2):
        raise ValueError("Expected 5.0–29.5 °C in half-degree steps")
    return bytes((0x41, int(temp * 2)))
