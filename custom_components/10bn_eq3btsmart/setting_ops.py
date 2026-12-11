"""Validated, narrowly scoped setting commands for the sealed thermostat."""
from __future__ import annotations

from dataclasses import dataclass
import math
import re


@dataclass(frozen=True)
class Setting:
    title: str
    minimum: float
    maximum: float
    step: float
    scale: float = 1
    bias: int = 0
    unit: str | None = None

    def encode(self, value):
        x = float(value)
        y = x * self.scale + self.bias
        if not math.isfinite(x) or not self.minimum <= x <= self.maximum or abs(y - round(y)) > 1e-8:
            raise ValueError(f"{self.title}: invalid value")
        return round(y)

    def decode(self, raw):
        return (raw - self.bias) / self.scale


SETTINGS = {
    "comfort_temperature": Setting("Comfort temperature", 4.5, 30, .5, 2, unit="°C"),
    "eco_temperature": Setting("Eco temperature", 4.5, 30, .5, 2, unit="°C"),
    "temperature_offset": Setting("Temperature calibration", -3.5, 3.5, .5, 2, 7, "°C"),
    "window_temperature": Setting("Window temperature", 4.5, 30, .5, 2, unit="°C"),
    "window_minutes": Setting("Window duration", 0, 75, 5, .2, unit="min"),
    "boost_minutes": Setting("Boost duration", 0, 240, 1, unit="min"),
    "boost_valve": Setting("Boost valve opening", 0, 100, 1, unit="%"),
    "screen_mask": Setting("Display mask", 0, 31, 1),
    "screen_seconds": Setting("Display rotation", 1, 9, 1, unit="s"),
    "contrast": Setting("Display contrast", 0, 8, 1),
    "auto_window": Setting("Automatic window detection", 0, 1, 1),
    "descale": Setting("Descaling interval", 0, 3, 1),
    "descale_battery_skip": Setting("Skip descaling on low battery", 0, 1, 1),
}
KEYS = tuple(SETTINGS)
GROUPS = (
    (0x11, ("comfort_temperature", "eco_temperature")),
    (0x13, ("temperature_offset",)),
    (0x14, ("window_temperature", "window_minutes")),
    (0x0E, ("boost_minutes", "boost_valve")),
    (0x15, ("screen_mask", "screen_seconds")),
    (0x1A, ("contrast",)),
    (0xE0, ("auto_window",)),
    (0x17, ("descale", "descale_battery_skip")),
)
COMMANDS = {k: (op, group) for op, group in GROUPS for k in group}
SCREEN_BITS = (
    ("screen_target", "Display target temperature", 1),
    ("screen_room", "Display room temperature", 2),
    ("screen_clock", "Display clock", 4),
    ("screen_valve", "Display valve opening", 8),
    ("screen_bar_valve", "Show valve position in top bar", 16),
)
DAYS = ("Saturday", "Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday")


def unpack_settings(reply):
    if len(reply) != 15 or reply[:2] != b"\x01\x16":
        raise ValueError("Invalid settings reply")
    return dict(zip(KEYS, reply[2:]))


def write_setting(current, key, value, bit=None):
    """Preserve the other fields in the same command with freshly read device bytes."""
    op, siblings = COMMANDS[key]
    before = current[key]
    if bit is None:
        requested = SETTINGS[key].encode(value)
    else:
        if key != "screen_mask" or bit not in (1, 2, 4, 8, 16):
            raise ValueError("Invalid screen setting")
        requested = (before | bit) if value else (before & ~bit)
    return bytes((op, *(requested if item == key else current[item] for item in siblings))), requested


def encode_schedule(day: int, text: str):
    """Parse '06:00=17; 22:00=21; 24:00=17' into exactly seven slots."""
    if not 0 <= day < 7 or len(text) > 250:
        raise ValueError("Invalid day or schedule length")
    parts = text.split(";")
    if not 1 <= len(parts) <= 7:
        raise ValueError("Use 1–7 periods")
    pairs = []
    previous = 0
    for part in parts:
        match = re.fullmatch(r"\s*(\d{2}):(\d{2})\s*=\s*(\d{1,2}(?:\.\d)?)\s*", part)
        if not match:
            raise ValueError("Use 'HH:MM=temperature; …; 24:00=temperature'")
        hour, minute = map(int, match.groups()[:2])
        end = hour * 6 + minute // 10
        if hour > 24 or minute > 59 or minute % 10 or (hour == 24 and minute) or end <= previous:
            raise ValueError("Periods must increase in 10-minute steps")
        pairs.append((SETTINGS["comfort_temperature"].encode(match[3]), end))
        previous = end
    if previous != 144:
        raise ValueError("Last period must end at 24:00")
    pairs += [pairs[-1]] * (7 - len(pairs))
    return bytes((0x10, day, *(v for pair in pairs for v in pair)))


def decode_schedule(reply: bytes, day: int):
    if len(reply) != 16 or reply[:2] != bytes((0x21, day)):
        raise ValueError("Invalid weekly schedule reply")
    out = []
    previous = 0
    for temp, end in zip(reply[2::2], reply[3::2]):
        if not 9 <= temp <= 60 or not previous < end <= 144:
            raise ValueError("Invalid stored schedule")
        hr, minute = divmod(end * 10, 60)
        out.append(f"{hr:02d}:{minute:02d}={temp / 2:g}")
        previous = end
        if end == 144:
            break
    if previous != 144:
        raise ValueError("Stored schedule does not end at 24:00")
    return "; ".join(out)
