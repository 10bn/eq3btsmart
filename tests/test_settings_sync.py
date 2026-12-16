"""Startup and persistence behavior with synthetic thermostat replies."""
import asyncio
import importlib
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

HAS_HA = importlib.util.find_spec("homeassistant") is not None
if HAS_HA:
    sealed = importlib.import_module("custom_components.10bn_eq3btsmart.sealed")
    controls = importlib.import_module("custom_components.10bn_eq3btsmart.sealed_controls")

SETTINGS = bytes((1, 0x16, 42, 34, 7, 24, 3, 5, 80, 21, 3, 4, 1, 1, 1))
INTERVAL = bytes((1, 0x22, 2))


@unittest.skipUnless(HAS_HA, "requires Home Assistant")
class SettingsSyncTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.hass = SimpleNamespace(data={})
        self.enterContext(patch.object(sealed, "Store", side_effect=lambda *a, **kw: AsyncMock()))
        self.enterContext(patch.object(sealed.dr, "async_get", return_value=MagicMock()))
        self.enterContext(patch.object(sealed, "SETTINGS_GAP", 0))
        self.enterContext(patch.object(sealed, "SETTINGS_RETRIES", (0,)))
        self.calls = []
        self.radio = self.make_radio()

    def make_radio(self, index=1):
        radio = sealed.SealedThermostat(
            self.hass, f"02:00:00:00:00:{index:02X}", "Test", bytes(16), str(index)
        )
        radio._last_seen["numbers"] = monotonic()

        async def exchange(action):
            return await action(self.send)

        radio._exchange = AsyncMock(side_effect=exchange)
        return radio

    async def send(self, command, validator):
        self.calls.append(command)
        reply = {b"\x16": SETTINGS, b"\x22\x00": INTERVAL}[command]
        self.assertTrue(validator(reply))
        return reply

    async def test_restart_cache_is_display_only_and_needs_fresh_measurement(self):
        await self.radio._load_initial_settings()
        self.assertEqual(self.calls, [b"\x16", b"\x22\x00"])
        self.assertEqual(self.radio._exchange.await_count, 1)
        saved = self.radio._settings_store.async_save.await_args.args[0]
        self.assertEqual(set(saved), {"mac", "settings"})
        self.assertEqual(set(saved["settings"]), {*sealed.KEYS, "advert_interval"})
        fresh = self.make_radio()
        fresh._last_seen.clear()
        fresh._settings_store.async_load.return_value = saved
        await fresh.restore_settings()
        switch = controls.SettingSwitch(fresh, "auto_window")
        self.assertFalse(switch.available)
        self.assertEqual(fresh.settings, {})
        self.assertEqual(fresh.values, {})
        await fresh._load_initial_settings()
        fresh._exchange.assert_not_awaited()
        fresh._last_seen["numbers"] = monotonic()
        self.assertTrue(switch.available)
        self.assertTrue(switch.is_on)
        self.assertEqual(switch.extra_state_attributes["settings_source"], "cache")
        self.assertEqual(controls.AdvertInterval(fresh).current_option, "1 s")
        self.assertEqual(controls.SettingNumber(fresh, "temperature_offset").native_value, 0)
        await fresh._load_initial_settings()
        self.assertEqual(switch.extra_state_attributes["settings_source"], "device")
        fresh._settings_store.async_save.assert_not_awaited()

    async def test_wrong_device_or_invalid_cache_is_ignored(self):
        for data in (None, [], {"mac": "other", "settings": sealed.unpack_settings(SETTINGS)},
                     {"mac": self.radio.mac, "settings": {"auto_window": 1, "advert_interval": True}},
                     {"mac": self.radio.mac, "settings": dict(sealed.unpack_settings(SETTINGS), descale=-1)}):
            self.radio._settings_store.async_load.return_value = data
            await self.radio.restore_settings()
            self.assertFalse(self.radio.cached_settings)

    async def test_retry_after_connection_loss_and_partial_read(self):
        attempts = 0

        async def exchange(action):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise TimeoutError
            if attempts == 2:
                return await action(AsyncMock(side_effect=[SETTINGS, TimeoutError()]))
            self.assertEqual(self.radio.settings, sealed.unpack_settings(SETTINGS))
            return await action(self.send)

        self.radio._exchange.side_effect = exchange
        await asyncio.wait_for(self.radio._load_initial_settings(), 2)
        self.assertEqual(attempts, 3)
        self.assertEqual(self.calls, [b"\x22\x00"])
        self.assertFalse(self.radio._needs_settings())
        self.assertEqual(self.radio._settings_store.async_save.await_count, 2)

    async def test_thirteen_heads_do_not_overlap(self):
        active = peak = 0

        async def exchange(action):
            nonlocal active, peak
            active += 1
            peak = max(active, peak)
            await asyncio.sleep(0)
            active -= 1
            return await action(self.send)

        radios = [self.make_radio(i) for i in range(13)]
        for radio in radios:
            radio._exchange.side_effect = exchange
        await asyncio.wait_for(asyncio.gather(*(r._load_initial_settings() for r in radios)), 3)
        self.assertEqual(peak, 1)
        self.assertEqual(len(self.calls), 26)

    async def test_unload_cancels_waiting_read(self):
        with (patch.object(sealed.bluetooth, "async_register_callback"),
              patch.object(sealed, "async_track_time_interval")):
            stop = self.radio.start()
        async with self.radio._settings_queue:
            task = asyncio.create_task(self.radio._load_initial_settings())
            self.radio._startup_task = task
            await asyncio.sleep(0)
            stop()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.radio._exchange.assert_not_awaited()

    async def test_confirmed_setting_write_uses_fresh_paired_values(self):
        self.radio.cached_settings = dict(sealed.unpack_settings(SETTINGS), comfort_temperature=38)
        expected = bytearray(SETTINGS)
        expected[3] = 37
        send = AsyncMock(side_effect=[SETTINGS, bytes((2, 1, 0, 0, 4, 40)), bytes(expected)])

        async def exchange(action):
            return await action(send)

        self.radio._exchange.side_effect = exchange
        await self.radio.set_setting("eco_temperature", 18.5)
        self.assertEqual([call.args[0] for call in send.await_args_list],
                         [b"\x16", bytes((0x11, 42, 37)), b"\x16"])
        saved = self.radio._settings_store.async_save.await_args.args[0]
        self.assertEqual(saved["settings"], sealed.unpack_settings(bytes(expected)))
