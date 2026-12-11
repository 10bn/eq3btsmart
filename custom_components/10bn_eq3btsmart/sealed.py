"""Opt-in sealed operation; no automatic pairing, plaintext fallback or key writes."""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import timedelta
from time import monotonic

from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from cryptography.exceptions import InvalidTag
from homeassistant.components import bluetooth
from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    PRESET_BOOST,
    PRESET_COMFORT,
    PRESET_ECO,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import ATTR_TEMPERATURE, PERCENTAGE, UnitOfElectricPotential, UnitOfTemperature
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.event import async_track_time_interval

from .const import DOMAIN
from .sealed_protocol import BTHOME, REPLY, WRITE, advertisement, command_frames, encode_target, reply_part
from .card_ops import OFF, OPEN, decode_device_info
from .setting_ops import DAYS, decode_schedule, encode_schedule, unpack_settings, write_setting

CONF_BINDKEY = "bindkey"
FRESH_SECONDS = 90
_LOGGER = logging.getLogger(__name__)


class SealedThermostat:
    """One advertisement receiver, and at most one active command at a time."""

    def __init__(self, hass, mac: str, name: str, key: bytes):
        self.hass = hass
        self.mac = mac.upper()
        self.name = name
        self._key = key
        self._highest = -1
        self._last_seen = defaultdict(lambda: -float("inf"))
        self.values = {}
        self.source = None
        self._listeners = set()
        self._writes = asyncio.Lock()
        self.resume_target = None
        self.settings = {}
        self.schedules = {}
        self._discovery_read_started = False
        self._startup_task = None

    @property
    def device_info(self):
        return DeviceInfo(
            identifiers={(DOMAIN, self.mac)},
            connections={(CONNECTION_BLUETOOTH, self.mac.lower())},
            name=self.name,
            manufacturer="eQ-3",
            model="Eqiva (sealed)",
        )

    def start(self):
        stop_scanner = bluetooth.async_register_callback(
            self.hass, self._advertisement, {"address": self.mac},
            bluetooth.BluetoothScanningMode.PASSIVE,
        )
        stop_timer = async_track_time_interval(
            self.hass, self._timer, timedelta(seconds=15)
        )

        def stop():
            stop_scanner()
            stop_timer()
            if self._startup_task is not None:
                self._startup_task.cancel()

        return stop

    def listen(self, callback_func):
        self._listeners.add(callback_func)
        return lambda: self._listeners.discard(callback_func)

    def fresh(self, group):
        return monotonic() - self._last_seen[group] <= FRESH_SECONDS

    @callback
    def _timer(self, _now):
        self._publish()

    @callback
    def _publish(self):
        for listener in tuple(self._listeners):
            listener()

    @callback
    def _advertisement(self, data, _change):
        raw = data.service_data.get(BTHOME)
        if not raw:
            return
        try:
            counter, group, values = advertisement(self._key, self.mac, raw)
        except (InvalidTag, ValueError):
            return
        if not values or counter <= self._highest:
            return
        self._highest = counter
        if group not in ("numbers", "flags"):
            return
        self.values.update(values)
        target = values.get("target")
        if target is not None and OFF < target < OPEN:
            self.resume_target = target
        self.values["rssi"] = data.rssi
        self.source = data.source
        self._last_seen[group] = monotonic()
        self._publish()
        if group == "numbers" and not self._discovery_read_started:
            self._discovery_read_started = True
            self._startup_task = self.hass.async_create_background_task(
                self._load_initial_settings(), "Eqiva initial settings",
            )

    async def _load_initial_settings(self):
        # Do not all connect at the same instant during a Home Assistant boot.
        await asyncio.sleep(2 + int(self.mac[-2:], 16) % 8)
        try:
            await self.refresh_settings()
        except HomeAssistantError as err:
            _LOGGER.debug("Initial Eqiva settings not read: %s", err)

    async def command(self, value: bytes, validator):
        async def change(send):
            return await send(value, validator)
        return await self.transaction(change)

    async def transaction(self, action):
        if not self.fresh("numbers"):
            raise HomeAssistantError("No recent authenticated Eqiva measurements")
        try:
            async with asyncio.timeout(65):
                async with self._writes:
                    return await self._exchange(action)
        except Exception as err:
            raise HomeAssistantError(
                f"Eqiva command was not confirmed ({type(err).__name__})"
            ) from err

    async def _exchange(self, action):
        dev = bluetooth.async_ble_device_from_address(self.hass, self.mac, connectable=True)
        if dev is None:
            raise RuntimeError("No active Bluetooth route")
        queue = asyncio.Queue(maxsize=32)

        def received(_, raw):
            if not queue.full():
                queue.put_nowait(bytes(raw))

        client = await establish_connection(
            BleakClientWithServiceCache, dev, "Eqiva sealed", max_attempts=2, timeout=12
        )
        try:
            await client.start_notify(REPLY, received)
            async with asyncio.timeout(6):
                await client.write_gatt_char(WRITE, b"\x56", response=True)
                while True:
                    session = await queue.get()
                    if len(session) == 8 and session[0] not in (0x55, 0x59):
                        break
            sequence = 0
            highest = -1

            async def send(value, validator):
                nonlocal sequence, highest
                sequence += 1
                while not queue.empty():
                    queue.get_nowait()
                async with asyncio.timeout(6):
                    for frame in command_frames(self._key, session, sequence, value):
                        await client.write_gatt_char(WRITE, frame, response=True)
                    if validator is None:
                        return None
                    parts = bytearray()
                    while True:
                        raw = await queue.get()
                        if len(raw) < 8 or raw[0] not in (0x55, 0x59):
                            continue
                        counter, more, payload = reply_part(self._key, session, raw)
                        if counter <= highest:
                            continue
                        if parts and counter != highest + 1:
                            parts.clear()
                        highest = counter
                        parts.extend(payload)
                        if more:
                            continue
                        if validator(parts):
                            return bytes(parts)
                        parts.clear()
            return await action(send)
        finally:
            try:
                await asyncio.shield(asyncio.wait_for(client.disconnect(), timeout=5))
            except Exception:
                pass

    @staticmethod
    def status(reply):
        return len(reply) >= 6 and reply[:2] == b"\x02\x01" and reply[4] == 4

    @staticmethod
    async def _read_settings(send):
        return unpack_settings(await send(b"\x16", lambda r: len(r) == 15 and r[:2] == b"\x01\x16"))

    async def refresh_settings(self):
        self.settings.update(await self.transaction(self._read_settings))
        self._publish()
        registry = dr.async_get(self.hass)
        device = registry.async_get_device(identifiers={(DOMAIN, self.mac)})
        if device is not None and (not device.sw_version or not device.serial_number):
            try:
                reply = await self.command(b"\x00", lambda r: decode_device_info(r) is not None)
                version, serial = decode_device_info(reply)
            except HomeAssistantError as err:
                _LOGGER.debug("Could not read Eqiva device information: %s", err)
            else:
                registry.async_update_device(device.id, sw_version=version, serial_number=serial)

    async def apply_preset(self, key):
        async def change(send):
            settings = await self._read_settings(send)
            command = b"\x43" if key == "comfort_temperature" else b"\x44"
            await send(command, lambda r: self.status(r) and r[5] == settings[key])
            return settings

        self.settings.update(await self.transaction(change))
        self._publish()

    async def set_mode(self, mode, target=None):
        temp_byte = encode_target(target)[1] if target is not None else 0
        await self.command(
            bytes((0x40, mode << 6 | temp_byte)),
            lambda r: self.status(r) and (r[2] & 3) == mode
            and (not temp_byte or r[5] == temp_byte),
        )

    async def set_setting(self, key, value, bit=None):
        async def change(send):
            before = await self._read_settings(send)
            command, expected = write_setting(before, key, value, bit)
            if before[key] != expected:
                op = command[0]
                await send(command, self.status if op in (0x11, 0x13, 0x14) else lambda r: r[:2] == bytes((1, op)))
            after = await self._read_settings(send)
            if after[key] != expected and not (key == "contrast" and expected == 0):
                raise ValueError("Setting was not confirmed on device")
            return after

        self.settings.update(await self.transaction(change))
        self._publish()

    async def set_advert_interval(self, selection=0):
        if selection not in (0, 1, 2, 3):
            raise HomeAssistantError("Unknown advertising interval")
        async def change(send):
            if selection:
                await send(bytes((0x22, selection)), lambda r:len(r) >= 3 and r[:2] == b"\x01\x22" and r[2] == selection)
            reply = await send(b"\x22\x00", lambda r:len(r) >= 3 and r[:2] == b"\x01\x22" and r[2] in (1, 2, 3))
            if selection and reply[2] != selection:
                raise ValueError("Advertising interval was not confirmed")
            return reply[2]
        self.settings["advert_interval"] = await self.transaction(change)
        self._publish()

    async def set_status_flag(self, opcode, key, mask, enabled):
        command = bytes((opcode, int(enabled), 0)) if opcode == 0x80 else bytes((opcode, int(enabled)))
        reply = await self.command(command, lambda r: self.status(r) and bool(r[2] & mask) == enabled)
        self.values[key] = bool(reply[2] & mask)
        self._publish()

    async def set_window(self, opened):
        if opened:
            await self.refresh_settings()
            if not self.settings.get("window_minutes"):
                raise HomeAssistantError("Refusing to open an indefinite window state; set a window duration first")
        if self.values.get("window_open") is opened and self.fresh("flags"):
            return
        await self.command(bytes((0x30, int(opened))), None)
        for _ in range(20):
            if self.fresh("flags") and self.values.get("window_open") is opened:
                return
            await asyncio.sleep(.5)
        raise HomeAssistantError("Window state not confirmed by an authenticated advertisement")

    async def sync_clock(self, now):
        if not 2000 <= now.year < 2100:
            raise HomeAssistantError("Time is outside the thermostat range")
        cmd = bytes((3, now.year % 100, now.month, now.day, now.hour, now.minute, now.second))
        await self.command(cmd, self.status)

    async def refresh_schedules(self):
        async def read(send):
            result = {}
            for day in range(len(DAYS)):
                packet = await send(bytes((0x20, day)), lambda r: len(r) == 16 and r[:2] == bytes((0x21, day)))
                result[day] = decode_schedule(packet, day)
            return result
        self.schedules.update(await self.transaction(read))
        self._publish()

    async def set_schedule(self, day, value):
        try:
            command = encode_schedule(day, value)
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        async def change(send):
            await send(command, lambda r:r[:2] == b"\x02\x02")
            packet = await send(bytes((0x20, day)), lambda r: len(r) == 16 and r[:2] == bytes((0x21, day)))
            if packet[2:] != command[2:]:
                raise ValueError("Schedule was not confirmed on device")
            return decode_schedule(packet, day)
        self.schedules[day] = await self.transaction(change)
        self._publish()


class SealedEntity:
    """Common state and device identity; no per-entity polling."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, radio, key, group):
        self.radio = radio
        self.key = key
        self._freshness_group = group
        self._attr_unique_id = f"{radio.mac.lower()}_sealed_{key}"
        self._attr_device_info = radio.device_info

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(self.radio.listen(self.async_write_ha_state))

    @property
    def available(self):
        return self.radio.fresh(self._freshness_group) and (
            self.key == "climate" or self.key in self.radio.values
        )


class SealedClimate(SealedEntity, ClimateEntity):
    _attr_name = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = [HVACMode.AUTO, HVACMode.HEAT, HVACMode.OFF]
    _attr_preset_modes = [PRESET_NONE, PRESET_BOOST, PRESET_ECO, PRESET_COMFORT, "Open"]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
    )
    _attr_min_temp = OFF
    _attr_max_temp = OPEN
    _attr_target_temperature_step = 0.5
    _enable_turn_on_off_backwards_compatibility = False

    def __init__(self, radio):
        super().__init__(radio, "climate", "numbers")

    @property
    def hvac_mode(self):
        if not self.radio.fresh("flags"):
            return None
        mode = self.radio.values.get("mode")
        if mode == 1 and self.native_target_temperature == OFF:
            return HVACMode.OFF
        return {0: HVACMode.AUTO, 1: HVACMode.HEAT, 2: HVACMode.HEAT}.get(mode)

    @property
    def hvac_action(self):
        mode = self.hvac_mode
        valve = self.radio.values.get("valve")
        if mode is None or valve is None:
            return None
        if mode == HVACMode.OFF and valve == 0:
            return HVACAction.OFF
        return HVACAction.HEATING if valve > 0 else HVACAction.IDLE

    @property
    def preset_mode(self):
        if not self.radio.fresh("flags"):
            return None
        if self.radio.values.get("boost"):
            return PRESET_BOOST
        if self.hvac_mode == HVACMode.HEAT and self.radio.values.get("mode") == 1 and self.native_target_temperature == OPEN:
            return "Open"
        for key, preset in (("eco_temperature", PRESET_ECO), ("comfort_temperature", PRESET_COMFORT)):
            raw = self.radio.settings.get(key)
            if raw is not None and raw / 2 == self.native_target_temperature:
                return preset
        return PRESET_NONE

    @property
    def native_current_temperature(self):
        return self.radio.values.get("temperature")

    @property
    def native_target_temperature(self):
        return self.radio.values.get("target")

    async def async_set_temperature(self, **kwargs):
        mode = kwargs.get(ATTR_HVAC_MODE)
        if mode == HVACMode.OFF:
            await self.async_turn_off()
            return
        if ATTR_TEMPERATURE not in kwargs and mode in (HVACMode.AUTO, HVACMode.HEAT):
            await self.async_set_hvac_mode(mode)
            return
        try:
            target = float(kwargs[ATTR_TEMPERATURE])
            value = encode_target(target)
        except (ValueError, TypeError, KeyError) as err:
            raise HomeAssistantError("Invalid Eqiva target temperature") from err
        if mode in (HVACMode.AUTO, HVACMode.HEAT):
            await self.radio.set_mode(int(mode == HVACMode.HEAT), target)
        else:
            await self.radio.command(value, lambda reply: self.radio.status(reply) and reply[5] == value[1])

    async def async_set_hvac_mode(self, hvac_mode):
        if hvac_mode == HVACMode.OFF:
            await self.async_turn_off()
        elif hvac_mode in (HVACMode.AUTO, HVACMode.HEAT):
            target = None
            if self.native_target_temperature in (OFF, OPEN):
                raw = self.radio.settings.get("comfort_temperature", 42)
                target = self.radio.resume_target or (raw / 2 if OFF < raw / 2 < OPEN else 21)
            await self.radio.set_mode(int(hvac_mode == HVACMode.HEAT), target)
        else:
            raise HomeAssistantError("Unsupported Eqiva HVAC mode")

    async def async_turn_on(self):
        if self.hvac_mode == HVACMode.OFF:
            await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self):
        await self.radio.set_mode(1, OFF)

    async def async_set_preset_mode(self, preset_mode):
        if preset_mode == PRESET_BOOST:
            await self.radio.set_status_flag(0x45, "boost", 4, True)
        elif preset_mode in (PRESET_COMFORT, PRESET_ECO):
            await self.radio.apply_preset(f"{preset_mode}_temperature")
        elif preset_mode == "Open":
            await self.radio.set_mode(1, OPEN)
        elif preset_mode == PRESET_NONE:
            if self.radio.values.get("boost"):
                await self.radio.set_status_flag(0x45, "boost", 4, False)
            if self.native_target_temperature == OPEN and self.radio.values.get("mode") == 1:
                await self.async_set_hvac_mode(HVACMode.HEAT)
        else:
            raise HomeAssistantError("Unsupported Eqiva preset")


class SealedSensor(SealedEntity, SensorEntity):
    def __init__(self, radio, key, title, unit=None, device_class=None, group="numbers"):
        super().__init__(radio, key, group)
        self._attr_name = title
        self._attr_native_unit_of_measurement = unit
        self._attr_device_class = device_class
        if unit is not None and key != "target":
            self._attr_state_class = SensorStateClass.MEASUREMENT
        if key == "rssi":
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self):
        value = self.radio.values.get(self.key)
        if self.key == "mode":
            return {0: "auto", 1: "manual", 2: "holiday"}.get(value)
        return value


class SealedBinarySensor(SealedEntity, BinarySensorEntity):
    def __init__(self, radio, key, title, device_class=None):
        super().__init__(radio, key, "flags")
        self._attr_name = title
        self._attr_device_class = device_class

    @property
    def is_on(self):
        return self.radio.values.get(self.key)


def numeric_entities(radio):
    return [
        SealedSensor(radio, "temperature", "Room temperature", UnitOfTemperature.CELSIUS, SensorDeviceClass.TEMPERATURE),
        SealedSensor(radio, "target", "Target temperature", UnitOfTemperature.CELSIUS, SensorDeviceClass.TEMPERATURE),
        SealedSensor(radio, "valve", "Valve opening", PERCENTAGE),
        SealedSensor(radio, "voltage", "Battery voltage", UnitOfElectricPotential.VOLT, SensorDeviceClass.VOLTAGE),
        SealedSensor(radio, "rssi", "Signal strength", "dBm", SensorDeviceClass.SIGNAL_STRENGTH),
        SealedSensor(radio, "mode", "Operating mode", group="flags"),
    ]


def flag_entities(radio):
    return [
        SealedBinarySensor(radio, "window_open", "Window open", BinarySensorDeviceClass.WINDOW),
        SealedBinarySensor(radio, "low_battery", "Low battery", BinarySensorDeviceClass.BATTERY),
        SealedBinarySensor(radio, "boost", "Boost"),
        SealedBinarySensor(radio, "child_lock", "Child lock"),
        SealedBinarySensor(radio, "connected", "Bluetooth link", BinarySensorDeviceClass.CONNECTIVITY),
    ]
