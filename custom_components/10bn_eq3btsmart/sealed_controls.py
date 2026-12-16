"""HA configuration entities, using only documented thermostat operations."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.components.lock import LockEntity
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.select import SelectEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.text import TextEntity
from homeassistant.helpers.entity import EntityCategory
from homeassistant.util import dt as dt_util

from .sealed import SealedEntity
from .setting_ops import DAYS, SCREEN_BITS, SETTINGS


class SealedLock(SealedEntity, LockEntity):
    _attr_name = "Child lock"

    def __init__(self, radio):
        super().__init__(radio, "child_lock_control", "flags")

    @property
    def available(self):
        return self.radio.fresh("flags") and "child_lock" in self.radio.values

    @property
    def is_locked(self):
        return self.radio.values.get("child_lock")

    async def async_lock(self, **kwargs):
        await self.radio.set_status_flag(0x80, "child_lock", 0x20, True)

    async def async_unlock(self, **kwargs):
        await self.radio.set_status_flag(0x80, "child_lock", 0x20, False)


class SettingEntity(SealedEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, radio, setting, suffix=None, title=None):
        super().__init__(radio, suffix or setting, "numbers")
        self.setting = setting
        self._attr_name = title or SETTINGS[setting].title

    @property
    def available(self):
        return self.radio.fresh("numbers") and self.raw_value is not None

    @property
    def raw_value(self):
        return self.radio.settings.get(self.setting, self.radio.cached_settings.get(self.setting))

    @property
    def extra_state_attributes(self):
        if self.raw_value is None:
            return {}
        return {"settings_source": "device" if self.setting in self.radio.settings else "cache"}


class SettingNumber(SettingEntity, NumberEntity):
    _attr_mode = NumberMode.BOX

    def __init__(self, radio, setting):
        super().__init__(radio, setting)
        spec = SETTINGS[setting]
        self._attr_native_min_value = spec.minimum
        self._attr_native_max_value = spec.maximum
        self._attr_native_step = spec.step
        self._attr_native_unit_of_measurement = spec.unit

    @property
    def native_value(self):
        raw = self.raw_value
        return SETTINGS[self.setting].decode(raw) if raw is not None else None

    async def async_set_native_value(self, value):
        await self.radio.set_setting(self.setting, value)


class SettingSwitch(SettingEntity, SwitchEntity):
    def __init__(self, radio, setting, suffix=None, title=None, bit=None):
        super().__init__(radio, setting, suffix, title)
        self.bit = bit

    @property
    def is_on(self):
        raw = self.raw_value
        if raw is None:
            return None
        return bool(raw if self.bit is None else raw & self.bit)

    async def async_turn_on(self, **kwargs):
        await self.radio.set_setting(self.setting, True, self.bit)

    async def async_turn_off(self, **kwargs):
        await self.radio.set_setting(self.setting, False, self.bit)


class StatusSwitch(SealedEntity, SwitchEntity):
    def __init__(self, radio, key, title):
        super().__init__(radio, key + "_control", "flags")
        self.flag = key
        self._attr_name = title

    @property
    def available(self):
        return self.radio.fresh("flags") and self.flag in self.radio.values

    @property
    def is_on(self):
        return self.radio.values.get(self.flag)

    async def set_on(self, enabled):
        if self.flag == "window_open":
            await self.radio.set_window(enabled)
        else:
            await self.radio.set_status_flag(0x45, "boost", 4, enabled)

    async def async_turn_on(self, **kwargs):
        await self.set_on(True)

    async def async_turn_off(self, **kwargs):
        await self.set_on(False)


class DescaleSelect(SettingEntity, SelectEntity):
    _attr_options = ["Weekly", "Every 4 weeks", "Every 8 weeks", "Never"]

    def __init__(self, radio):
        super().__init__(radio, "descale")

    @property
    def current_option(self):
        raw = self.raw_value
        return self.options[raw] if raw in range(len(self.options)) else None

    async def async_select_option(self, option):
        await self.radio.set_setting(self.setting, self.options.index(option))


class AdvertInterval(SettingEntity, SelectEntity):
    _attr_options = ["0.5 s", "1 s", "2 s"]

    def __init__(self, radio):
        super().__init__(radio, "advert_interval", title="Bluetooth advertising interval")

    @property
    def current_option(self):
        val = self.raw_value
        return self.options[val - 1] if val in (1,2,3) else None

    async def async_select_option(self, option):
        await self.radio.set_advert_interval(self.options.index(option) + 1)


class WeeklySchedule(SealedEntity, TextEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_max = 250

    def __init__(self, radio, day):
        super().__init__(radio, f"schedule_{DAYS[day].lower()}", "numbers")
        self.day = day
        self._attr_name = f"Schedule {DAYS[day]}"

    @property
    def available(self):
        return self.radio.fresh("numbers")

    @property
    def native_value(self):
        return self.radio.schedules.get(self.day)

    async def async_set_value(self, value):
        await self.radio.set_schedule(self.day, value)


class ControlButton(SealedEntity, ButtonEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, radio, key, title, action):
        super().__init__(radio, key, "numbers")
        self.action = action
        self._attr_name = title

    @property
    def available(self):
        return self.radio.fresh("numbers")

    async def async_press(self):
        await self.action()


def numbers(radio):
    return [SettingNumber(radio, k) for k in (
        "comfort_temperature", "eco_temperature", "temperature_offset", "window_temperature",
        "window_minutes", "boost_minutes", "boost_valve", "screen_seconds", "contrast",
    )]


class SealedAwaySwitch(SealedEntity, SwitchEntity):
    _attr_name = "Away"

    def __init__(self, radio):
        super().__init__(radio, "away_control", "flags")

    @property
    def available(self):
        return self.radio.fresh("flags")

    @property
    def is_on(self):
        return self.radio.values.get("mode") == 2

    async def async_turn_on(self, **kwargs):
        await self.radio.start_away()

    async def async_turn_off(self, **kwargs):
        await self.radio.set_mode(0)

    async def set_away_until(self, away_until, temperature):
        await self.radio.set_away_until(away_until, temperature)


def switches(radio):
    return [
        SealedAwaySwitch(radio),
        StatusSwitch(radio, "boost", "Boost control"),
        StatusSwitch(radio, "window_open", "Window control"),
        SettingSwitch(radio, "auto_window"),
        SettingSwitch(radio, "descale_battery_skip"),
        *(SettingSwitch(radio, "screen_mask", key, title, bit) for key, title, bit in SCREEN_BITS),
    ]


def buttons(radio):
    async def sync():
        await radio.sync_clock(dt_util.now())

    return [
        ControlButton(radio, "read_settings", "Read thermostat settings", radio.refresh_settings),
        ControlButton(radio, "read_advert_interval", "Read Bluetooth advertising interval", radio.set_advert_interval),
        ControlButton(radio, "read_schedules", "Read weekly schedules", radio.refresh_schedules),
        ControlButton(radio, "sync_clock", "Sync clock", sync),
        ControlButton(radio, "comfort_preset", "Apply comfort temperature", lambda: radio.apply_preset("comfort_temperature")),
        ControlButton(radio, "eco_preset", "Apply eco temperature", lambda: radio.apply_preset("eco_temperature")),
    ]
