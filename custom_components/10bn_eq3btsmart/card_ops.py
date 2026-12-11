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


def holiday_fields(end):
    """Encode the device's local half-hour deadline (year 2000–2099)."""
    if not 2000 <= end.year <= 2099 or end.minute not in (0, 30) or end.second or end.microsecond:
        raise ValueError("Holiday deadlines use local half-hour slots in 2000–2099")
    return bytes((end.day, end.year - 2000, end.hour * 2 + end.minute // 30, end.month))
