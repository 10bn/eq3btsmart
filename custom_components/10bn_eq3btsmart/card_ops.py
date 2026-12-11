"""Small protocol helpers for the thermostat card and device registry."""

OFF = 4.5
OPEN = 30.0


def decode_device_info(reply):
    """Decode cmd 0x00, excluding the byte after the actual serial."""
    if len(reply) != 15 or reply[0] != 1 or reply[2:4] != b"\0\0" or not reply[1]:
        return None
    serial = bytes((n - 0x30) & 0xFF for n in reply[4:14]).rstrip(
        bytes(range(32)) + bytes(range(127, 256))
    )
    if len(serial) < 6 or not all(32 <= n <= 126 for n in serial):
        return None
    return f"{reply[1] / 100:.2f}", serial.decode("ascii").strip()
