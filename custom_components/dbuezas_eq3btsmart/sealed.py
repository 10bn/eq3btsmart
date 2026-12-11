"""Opt-in sealed operation; no automatic pairing, plaintext fallback or key writes."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import timedelta
from time import monotonic

from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from cryptography.exceptions import InvalidTag
from homeassistant.components import bluetooth
from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACMode
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import ATTR_TEMPERATURE, PERCENTAGE, UnitOfElectricPotential, UnitOfTemperature
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH
from homeassistant.helpers.entity import DeviceInfo, EntityCategory
from homeassistant.helpers.event import async_track_time_interval

from .const import DOMAIN
from .sealed_protocol import BTHOME, REPLY, WRITE, advertisement, command_frame, encode_target, reply_part

CONF_BINDKEY = "bindkey"
FRESH_SECONDS = 90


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
        self.values["rssi"] = data.rssi
        self.source = data.source
        self._last_seen[group] = monotonic()
        self._publish()

    async def command(self, value: bytes, validator):
        if not self.fresh("numbers"):
            raise HomeAssistantError("No recent authenticated Eqiva measurements")
        try:
            async with asyncio.timeout(35):
                async with self._writes:
                    return await self._exchange(value, validator)
        except Exception as err:
            raise HomeAssistantError(
                f"Eqiva command was not confirmed ({type(err).__name__})"
            ) from err

    async def _exchange(self, value, validator):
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
            async with asyncio.timeout(9):
                await client.write_gatt_char(
                    WRITE, command_frame(self._key, session, 1, value), response=True
                )
                highest = -1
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
                    if len(parts) >= 6 and parts[:2] == b"\x02\x01" and parts[4] == 4 and validator(parts):
                        return bytes(parts)
                    parts.clear()
        finally:
            try:
                await asyncio.shield(asyncio.wait_for(client.disconnect(), timeout=5))
            except Exception:
                pass


class SealedEntity:
    """Common state and device identity; no per-entity polling."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, radio, key, group):
        self.radio = radio
        self.key = key
        self.group = group
        self._attr_unique_id = f"{radio.mac.lower()}_sealed_{key}"
        self._attr_device_info = radio.device_info

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.async_on_remove(self.radio.listen(self.async_write_ha_state))

    @property
    def available(self):
        return self.radio.fresh(self.group) and (
            self.key == "climate" or self.key in self.radio.values
        )


class SealedClimate(SealedEntity, ClimateEntity):
    _attr_name = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_hvac_modes = [HVACMode.AUTO, HVACMode.HEAT]
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE
    _attr_min_temp = 5
    _attr_max_temp = 29.5
    _attr_target_temperature_step = 0.5
    _enable_turn_on_off_backwards_compatibility = False

    def __init__(self, radio):
        super().__init__(radio, "climate", "numbers")

    @property
    def hvac_mode(self):
        return {0: HVACMode.AUTO, 1: HVACMode.HEAT, 2: HVACMode.HEAT}.get(self.radio.values.get("mode"))

    @property
    def native_current_temperature(self):
        return self.radio.values.get("temperature")

    @property
    def native_target_temperature(self):
        return self.radio.values.get("target")

    async def async_set_temperature(self, **kwargs):
        try:
            value = encode_target(float(kwargs[ATTR_TEMPERATURE]))
        except (ValueError, TypeError, KeyError) as err:
            raise HomeAssistantError("Invalid Eqiva target temperature") from err
        await self.radio.command(value, lambda reply: reply[5] == value[1])

    async def async_set_hvac_mode(self, hvac_mode):
        if hvac_mode not in (HVACMode.AUTO, HVACMode.HEAT):
            raise HomeAssistantError("Only Auto and Manual are supported")
        mode = 1 if hvac_mode == HVACMode.HEAT else 0
        await self.radio.command(bytes((0x40, mode << 6)), lambda reply: (reply[2] & 3) == mode)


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
