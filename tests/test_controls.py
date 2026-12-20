"""Exercise production control/encoding and entity logic with a fake TCP writer."""

import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from tests.ha_stubs import HomeAssistantError, ServiceValidationError, load_modules
from tests.test_domestic_protocol import capture, official_control_captures

modules = load_modules()
const = modules.const
protocol = modules.protocol
NavienCoordinator = modules.coordinator.NavienCoordinator
GW = bytes.fromhex("1020304050607080")


class ControlTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hass = SimpleNamespace(async_create_task=asyncio.create_task, data={})
        self.entry = SimpleNamespace(entry_id="test", title="Test", async_on_unload=Mock())
        self.coordinator = NavienCoordinator(self.hass, self.entry)
        self.hass.data = {const.DOMAIN: {"test": self.coordinator}}
        self.writer = Mock()
        self.writer.drain = AsyncMock()
        self.coordinator._writer = self.writer
        self.coordinator._gw = GW
        self.domestic = protocol.decode_device(capture("domestic_device"))
        self.legacy = protocol.decode_device(capture("legacy_device"))

    async def asyncTearDown(self):
        if self.coordinator._query_task:
            self.coordinator._query_task.cancel()
            await asyncio.gather(self.coordinator._query_task, return_exceptions=True)

    def set_device(self, caps):
        self.coordinator._set_data(device=caps, connected=True)

    def assert_frame(self, command, payload, index=-1):
        packet = self.writer.write.call_args_list[index].args[0]
        frames, junk = protocol.FrameParser().feed(packet)
        self.assertEqual(junk, b"")
        self.assertEqual(len(frames), 1)
        frame = frames[0]
        self.assertEqual((frame.src, frame.dst, frame.proto, frame.gw), (2, 3, 1, GW))
        self.assertEqual(frame.cmd, command)
        self.assertEqual(frame.data, bytes.fromhex(payload))
        self.assertTrue(frame.crc_ok)
        self.assertEqual(protocol.crc16(packet[:-2]), int.from_bytes(packet[-2:], "big"))

    async def test_verified_heating_frames_and_requery(self):
        self.set_device(self.domestic)
        # Mock sleep, not the coordinator's query, to assert its actual wire frame.
        with patch.object(asyncio, "sleep", new_callable=AsyncMock) as sleep:
            for setter, value, expected in [
                (self.coordinator.async_set_room_temp, 10, "05 14"),
                (self.coordinator.async_set_room_temp, 40, "05 50"),
                (self.coordinator.async_set_water_temp, 50, "06 64"),
            ]:
                await setter(value)
                self.assert_frame(const.CMD_CONTROL, expected)
                await self.coordinator._query_task
                self.assert_frame(const.CMD_QUERY, "00")
            self.assertEqual(sleep.await_count, 3)
            sleep.assert_awaited_with(3)
        self.writer.drain.assert_awaited()

    async def test_legacy_heating_and_dhw_temperature(self):
        self.set_device(self.legacy)
        await self.coordinator.async_set_room_temp(25)
        self.assert_frame(const.CMD_CONTROL, "05 32")
        await self.coordinator.async_set_water_temp(50)
        self.assert_frame(const.CMD_CONTROL, "06 64")
        await self.coordinator.async_set_dhw_temp(60)
        self.assert_frame(const.CMD_CONTROL, "0b 78")

    async def test_verified_dhw_frames_and_requery(self):
        self.set_device(self.domestic)
        # Production authorization and encoding, using an unrelated synthetic
        # gateway. Only sleep and the TCP writer are mocked.
        with patch.object(asyncio, "sleep", new_callable=AsyncMock) as sleep:
            await self.coordinator.async_set_heating_mode("hot_water_only")
            self.assert_frame(const.CMD_CONTROL, "0a")
            await self.coordinator._query_task
            self.assert_frame(const.CMD_QUERY, "00")
            for level in (1, 2, 3):
                await self.coordinator.async_set_dhw_level(level)
                self.assert_frame(const.CMD_CONTROL, f"0b {level:02x}")
                await self.coordinator._query_task
                self.assert_frame(const.CMD_QUERY, "00")
            self.assertEqual(sleep.await_count, 4)
            sleep.assert_awaited_with(3)

    async def test_official_commands_and_reply_driven_entities(self):
        self.set_device(self.domestic)
        captures = official_control_captures()

        def frame(raw):
            frames, junk = protocol.FrameParser().feed(bytes.fromhex(raw))
            self.assertEqual(junk, b"")
            self.assertEqual(len(frames), 1)
            self.assertTrue(frames[0].crc_ok)
            return frames[0]

        initial = frame(captures["initial_room_status"])
        self.coordinator._gw = initial.gw
        self.coordinator._proto = initial.proto
        await self.coordinator._handle_frame(initial)
        mode = modules.select.NavienHeatingModeSelect(self.coordinator)
        level = modules.select.NavienDhwLevelSelect(self.coordinator)
        self.assertEqual(mode.current_option, "room")
        self.assertEqual(level.current_option, "high")
        for option, pair in captures["commands"].items():
            with self.subTest(option=option):
                before = self.coordinator.data.status
                entity = mode if option == "hot_water_only" else level
                await entity.async_select_option(option)
                self.assertEqual(self.writer.write.call_args.args[0], bytes.fromhex(pair["command"]))
                self.assertIs(self.coordinator.data.status, before)
                self.assertNotEqual(entity.current_option, option)
                await self.coordinator._handle_frame(frame(pair["status"]))
                self.assertEqual(entity.current_option, option)
                self.assertEqual(mode.current_option, "hot_water_only")

    async def test_unverified_commands_never_reach_writer(self):
        firmware = bytearray(capture("domestic_device"))
        firmware[6] ^= 1
        model = bytearray(capture("domestic_device"))
        model[0] ^= 1
        for caps in (None, self.legacy, protocol.decode_device(model), protocol.decode_device(firmware)):
            self.set_device(caps)
            with self.subTest(caps=caps):
                for call in (
                    lambda: self.coordinator.async_set_hot_water_only(),
                    lambda: self.coordinator.async_control(0x0A),
                    lambda: self.coordinator.async_set_dhw_level(2),
                    lambda: self.coordinator.async_control(0x0B, 2),
                    lambda: self.coordinator._send(const.CMD_CONTROL, b"\x0a"),
                ):
                    with self.assertRaises(HomeAssistantError):
                        await call()
        self.set_device(self.domestic)
        for temperature in (50, 1):
            with self.assertRaises(HomeAssistantError):
                await self.coordinator.async_set_dhw_temp(temperature)
        self.writer.write.assert_not_called()
        self.assertIsNone(self.coordinator._query_task)

    async def test_localized_validation_and_guards(self):
        firmware = bytearray(capture("domestic_device"))
        firmware[5] ^= 1
        self.set_device(protocol.decode_device(firmware))
        for call, key in (
            (lambda: self.coordinator.async_set_hot_water_only(), "hot_water_only_unverified"),
            (lambda: self.coordinator.async_set_dhw_level(1), "dhw_control_unverified"),
            (lambda: self.coordinator.async_set_water_temp(84), "temperature_out_of_range"),
            (lambda: self.coordinator.async_set_dhw_temp("invalid"), "invalid_temperature"),
        ):
            with self.assertRaises(HomeAssistantError) as error:
                await call()
            self.assertEqual(error.exception.translation_domain, const.DOMAIN)
            self.assertEqual(error.exception.translation_key, key)
        self.writer.write.assert_not_called()
        self.assertIsNone(self.coordinator._query_task)

    async def test_malformed_payloads_and_disconnected_control(self):
        self.set_device(self.domestic)
        for payload in (b"\x0a\x00", b"\x0b", b"\x0b\x01\x02", b"\x0b\x00",
                        b"\x0b\x04", b"\x0b\xff"):
            with self.subTest(payload=payload), self.assertRaises(ServiceValidationError):
                await self.coordinator._send(const.CMD_CONTROL, payload)
        with self.assertRaises(ServiceValidationError):
            await self.coordinator.async_control(0x0B, True)
        self.writer.write.assert_not_called()
        self.coordinator._writer = None
        for call in (self.coordinator.async_set_hot_water_only,
                     lambda: self.coordinator.async_set_dhw_level(1)):
            with self.assertRaises(HomeAssistantError):
                await call()
        self.assertIsNone(self.coordinator._query_task)
        self.writer.write.assert_not_called()

    async def test_invalid_inputs(self):
        self.set_device(self.domestic)
        for level in (0, 4, -1, 2.5, "2", True):
            with self.subTest(level=level), self.assertRaises(ServiceValidationError):
                await self.coordinator.async_set_dhw_level(level)
        with self.assertRaises(ServiceValidationError):
            await self.coordinator.async_set_heating_mode("invalid")
        for setter, value in (
            (self.coordinator.async_set_room_temp, 9),
            (self.coordinator.async_set_room_temp, 41),
            (self.coordinator.async_set_water_temp, 84),
            (self.coordinator.async_set_water_temp, float("nan")),
        ):
            with self.assertRaises(ServiceValidationError):
                await setter(value)
        self.writer.write.assert_not_called()
        await self.coordinator.async_set_water_temp(83)
        self.assert_frame(const.CMD_CONTROL, "06 a6")

    async def test_status_before_capabilities_and_dynamic_entities(self):
        numbers, selects = [], []
        await modules.number.async_setup_entry(self.hass, self.entry, numbers.extend)
        await modules.select.async_setup_entry(self.hass, self.entry, selects.extend)
        self.assertEqual(len(numbers), 2)
        self.assertEqual(len(selects), 1)
        frame = protocol.Frame(3, 2, 1, GW, const.CMD_STATUS_REPLY, capture("domestic_hot_water_status"))
        await self.coordinator._handle_frame(frame)
        self.assertIsNone(self.coordinator.data.status.dhw_target)
        self.assertIsNone(self.coordinator.data.status.dhw_level)
        info = protocol.Frame(3, 2, 1, GW, const.CMD_DEVICE_INFO_REPLY, capture("domestic_device"))
        await self.coordinator._handle_frame(info)
        await self.coordinator._handle_frame(info)
        self.assertEqual(len(numbers), 2)
        self.assertEqual(len(selects), 2)
        self.assertEqual(self.coordinator.data.status.dhw_level, 3)
        mode, level = selects
        self.assertEqual(mode.current_option, "hot_water_only")
        self.assertIn("hot_water_only", mode.options)
        self.assertEqual(level.current_option, "high")
        self.assertTrue(level.available)
        self.assertTrue(mode.extra_state_attributes["hot_water_only_command_verified"])
        self.assertTrue(level.extra_state_attributes["command_verified"])
        await mode.async_select_option("hot_water_only")
        self.assert_frame(const.CMD_CONTROL, "0a")
        await level.async_select_option("low")
        self.assert_frame(const.CMD_CONTROL, "0b 01")
        self.assertEqual(level.current_option, "high")  # waits for a reply

        climate = modules.climate.NavienClimate(self.coordinator)
        flame = modules.binary_sensor.NavienFlameSensor(self.coordinator)
        sensor = modules.sensor.NavienModeSensor(self.coordinator)
        self.assertEqual(climate.hvac_mode, "off")
        self.assertEqual(climate.hvac_action, "off")
        self.assertFalse(flame.available)
        self.assertIsNone(flame.is_on)
        self.assertEqual(sensor.native_value, "hot_water_only")
        self.assertEqual(sensor.extra_state_attributes["operate_mode_raw"], 1)
        self.assertEqual(sensor.extra_state_attributes["dhw_target_raw"], 3)

        other_firmware = bytearray(capture("domestic_device"))
        other_firmware[5] ^= 1
        self.set_device(protocol.decode_device(other_firmware))
        self.assertFalse(mode.extra_state_attributes["hot_water_only_command_verified"])
        self.assertFalse(level.extra_state_attributes["command_verified"])
        self.assertTrue(level.available)
        with self.assertRaises(HomeAssistantError):
            await mode.async_select_option("hot_water_only")
        with self.assertRaises(HomeAssistantError):
            await level.async_select_option("low")

        self.set_device(self.legacy)
        self.coordinator._set_data(status=protocol.decode_status(capture("legacy_status"), self.legacy))
        self.assertEqual(len(numbers), 3)
        self.assertFalse(level.available)
        self.assertTrue(numbers[-1].available)
        self.assertEqual(numbers[-1].native_value, 60)
        self.assertEqual(mode.options, ["room", "water"])
        self.assertEqual(climate.hvac_mode, "heat")
        self.assertEqual(climate.hvac_action, "idle")
        self.assertTrue(flame.available)
        self.assertFalse(flame.is_on)

    async def test_connection_replaces_stale_capabilities(self):
        self.set_device(self.legacy)
        writer = Mock()
        writer.wait_closed = AsyncMock()
        writer.get_extra_info.return_value = None
        reader = Mock()
        reader.read = AsyncMock(return_value=b"")
        await self.coordinator._accept(reader, writer)
        self.assertIsNone(self.coordinator.data.device)
        with self.assertRaises(HomeAssistantError):
            await self.coordinator.async_set_dhw_temp(50)
        writer.write.assert_not_called()
