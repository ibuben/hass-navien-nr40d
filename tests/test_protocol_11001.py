"""NR-35D controller on TCP 11001: frames, decoding and coordinator routing."""

import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from tests.ha_stubs import HomeAssistantError, load_modules

modules = load_modules()
const = modules.const
p11001 = modules.protocol_11001
NavienCoordinator = modules.coordinator.NavienCoordinator
GW = bytes.fromhex("1020304050607080")


def status_frame(mode=0x03, error=0, operate=0x80, room=43, room_target=46, water_target=120,
                 dhw=100, limits=(60, 120, 80, 160, 20, 80)) -> bytes:
    """Synthetic 48-byte status frame laid out like the contributor's decoder expects."""
    data = bytearray(48 - 12 - 2)
    def put(offset, value):
        data[offset - 12] = value
    put(21, error)
    put(22, dhw)
    put(25, mode)
    put(26, room)
    put(27, room_target)
    put(28, water_target)
    put(36, operate)
    for offset, value in zip(range(38, 44), limits):
        put(offset, value)
    return p11001.Frame(0x02, p11001.T_STATUS, GW, bytes(data)).encode()


def parse_one(packet: bytes):
    frames, junk = p11001.FrameParser().feed(packet)
    assert junk == b"" and len(frames) == 1, (frames, junk)
    return frames[0]


class FrameTests(unittest.TestCase):
    def test_known_short_frames(self):
        # From the contributor's capture notes.
        self.assertEqual(p11001.build_hello().hex(), "018506000a44")

    def test_control_frame_layout(self):
        packet = p11001.build_control(GW, p11001.CTRL_ROOM_TEMP, 47)
        self.assertEqual(len(packet), 21)
        self.assertEqual(packet[:4], bytes([0x02, 0x83, 0x15, 0x00]))
        self.assertEqual(packet[4:12], GW)
        self.assertEqual(packet[12:19], bytes([0x01, 0x05, 0x01, 0, 0, 0, 47]))
        frame = parse_one(packet)
        self.assertEqual((frame.type, frame.gw), (p11001.T_CONTROL, GW))

    def test_parser_resyncs_and_splits(self):
        packet = status_frame()
        parser = p11001.FrameParser()
        frames, junk = parser.feed(b"\xff" + packet[:10])
        self.assertEqual(frames, [])
        frames, junk2 = parser.feed(packet[10:] + p11001.build_ping(0x07))
        self.assertEqual([f.type for f in frames], [p11001.T_STATUS, p11001.T_PING])
        self.assertEqual(frames[1].seq, 0x07)

    def test_nr35d_ports(self):
        self.assertEqual(p11001.PORTS, {6000, *range(11000, 11011)})
        self.assertNotIn(7000, p11001.PORTS)
        self.assertTrue({21001, 21002, 21003}.isdisjoint(p11001.PORTS))

    def test_ping_ack(self):
        self.assertEqual(parse_one(p11001.build_ping_ack(0x09)).type, 0x80)

    def test_decode_status_maps_to_f7_modes(self):
        status = p11001.decode_status(parse_one(status_frame(mode=0x03)))
        self.assertEqual((status.current_mode, status.current_mode_raw), ("room", const.MODE_INSIDE_HEAT))
        self.assertEqual((status.room_temp, status.room_target, status.water_target), (21.5, 23.0, 60.0))
        self.assertTrue(status.power and status.heating and status.flame)
        self.assertIsNone(status.dhw_target)
        water = p11001.decode_status(parse_one(status_frame(mode=0x04, operate=0)))
        self.assertEqual(water.current_mode, "water")
        self.assertFalse(water.heating)
        off = p11001.decode_status(parse_one(status_frame(mode=0x01)))
        self.assertEqual(off.current_mode, "off")
        self.assertFalse(off.power or off.heating)

    def test_error_keys_match_translations(self):
        self.assertEqual(p11001.decode_status(parse_one(status_frame(error=3))).error_key, "e003")
        self.assertEqual(p11001.decode_status(parse_one(status_frame(error=99))).error_key, "unknown")

    def test_decode_device(self):
        caps = p11001.decode_device(parse_one(status_frame()))
        self.assertEqual((caps.room_temp_min, caps.room_temp_max), (10.0, 40.0))
        self.assertEqual((caps.water_temp_min, caps.water_temp_max), (40.0, 80.0))
        self.assertEqual(caps.protocol, "11001")
        self.assertFalse(caps.away_supported or caps.dhw_temperature_supported or caps.dhw_level_supported)
        self.assertTrue(caps.half_degree_setpoints)
        zeros = p11001.decode_device(parse_one(status_frame(limits=(0,) * 6)))
        self.assertEqual((zeros.room_temp_min, zeros.water_temp_max), (const.ROOM_TEMP_MIN, const.WATER_TEMP_MAX))


class CoordinatorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hass = SimpleNamespace(async_create_task=asyncio.create_task, data={})
        self.entry = SimpleNamespace(entry_id="test", title="Test", async_on_unload=Mock())
        self.coordinator = NavienCoordinator(self.hass, self.entry)
        self.writer = Mock()
        self.writer.drain = AsyncMock()
        self.coordinator._writer = self.writer
        self.coordinator._variant = "11001"

    def sent(self):
        return [call.args[0] for call in self.writer.write.call_args_list]

    async def receive_status(self, **kwargs):
        await self.coordinator._handle_frame_11001(parse_one(status_frame(**kwargs)))

    async def test_status_fills_data_and_ping_is_acked(self):
        await self.coordinator._handle_frame_11001(parse_one(p11001.build_ping(0x05)))
        self.assertEqual(self.sent(), [p11001.build_ping_ack(0x05)])
        await self.receive_status()
        data = self.coordinator.data
        self.assertEqual(data.gateway_id, GW.hex())
        self.assertEqual(data.status.current_mode, "room")
        self.assertEqual(data.device.protocol, "11001")

    async def test_commands_before_status_are_refused(self):
        with self.assertRaises(HomeAssistantError):
            await self.coordinator.async_set_room_temp(22)
        self.assertEqual(self.sent(), [])

    async def test_heating_commands(self):
        await self.receive_status()
        await self.coordinator.async_set_room_temp(23.5)
        await self.coordinator.async_set_water_temp(60)
        await self.coordinator.async_set_power(False)
        await self.coordinator.async_set_power(True)
        self.assertEqual(self.sent(), [
            p11001.build_control(GW, p11001.CTRL_ROOM_TEMP, 47, p11001.SEQ_SETPOINT),
            p11001.build_control(GW, p11001.CTRL_WATER_TEMP, 120, p11001.SEQ_SETPOINT),
            p11001.build_control(GW, p11001.CTRL_POWER_OFF, 0, p11001.SEQ_POWER),
            p11001.build_control(GW, p11001.CTRL_POWER_ON, 0, p11001.SEQ_POWER),
        ])

    async def test_heating_mode_select(self):
        await self.receive_status(water_target=110)
        await self.coordinator.async_set_heating_mode("water")
        self.assertEqual(self.sent()[-1], p11001.build_control(GW, p11001.CTRL_WATER_TEMP, 110))

    async def test_out_of_range_never_sent(self):
        await self.receive_status()
        for call in (self.coordinator.async_set_room_temp(45), self.coordinator.async_set_water_temp(30)):
            with self.assertRaises(Exception):
                await call
        self.assertEqual(self.sent(), [])

    async def test_unknown_commands_refused(self):
        await self.receive_status()
        calls = (
            self.coordinator.async_set_away(True),
            self.coordinator.async_set_dhw_temp(50),
            self.coordinator.async_set_hot_water_only(),
            self.coordinator.async_set_dhw_level(2),
            self.coordinator.async_control(const.MODE_POWER_ON),
        )
        for call in calls:
            with self.assertRaises(HomeAssistantError) as ctx:
                await call
            self.assertEqual(ctx.exception.translation_key, "unsupported_by_controller")
        self.assertEqual(self.sent(), [])

    async def test_device_model_is_nr35d(self):
        updates = []
        self.hass.device_registry = SimpleNamespace(
            async_get_device=lambda **_: SimpleNamespace(id="dev", model="NR-40D"),
            async_update_device=lambda device_id, **changes: updates.append((device_id, changes)),
        )
        self.entry.data = {}
        await self.receive_status()
        self.assertEqual(self.coordinator.device_info["model"], "NR-35D")
        self.assertEqual(updates, [("dev", {"model": "NR-35D"})])

    async def test_query_sends_hello(self):
        await self.coordinator.async_query()
        self.assertEqual(self.sent(), [p11001.build_hello()])

    async def test_entities_hide_away_and_use_half_degrees(self):
        await self.receive_status()
        climate = modules.climate.NavienClimate(self.coordinator)
        self.assertIsNone(climate.preset_modes)
        self.assertFalse(climate.supported_features & 2)
        self.assertEqual(climate.target_temperature_step, 0.5)
        added = []
        modules.entity.async_add_capability_entity(
            self.entry, self.coordinator, added.extend, modules.switch.NavienAwaySwitch, "away_supported"
        )
        self.assertEqual(added, [])
        self.assertEqual(modules.number.NavienRoomTempNumber(self.coordinator).native_step, 0.5)


class LoopbackTests(unittest.IsolatedAsyncioTestCase):
    """A fake controller connects over real TCP, gets hello, reports status, receives a command."""

    async def test_session(self):
        hass = SimpleNamespace(
            async_create_task=asyncio.create_task,
            async_create_background_task=lambda coro, name: asyncio.create_task(coro),
            data={},
        )
        entry = SimpleNamespace(entry_id="test", title="Test", async_on_unload=Mock())
        coordinator = NavienCoordinator(hass, entry)
        server = await asyncio.start_server(coordinator._accept_11001, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            hello = await asyncio.wait_for(reader.readexactly(6), 2)
            self.assertEqual(hello, p11001.build_hello())
            writer.write(status_frame(mode=0x04) + p11001.build_ping(0x03))
            await writer.drain()
            ack = await asyncio.wait_for(reader.readexactly(6), 2)
            self.assertEqual(ack, p11001.build_ping_ack(0x03))
            self.assertTrue(coordinator.data.connected)
            self.assertEqual(coordinator.data.status.current_mode, "water")
            await coordinator.async_set_room_temp(22)
            command = await asyncio.wait_for(reader.readexactly(21), 2)
            self.assertEqual(command, p11001.build_control(GW, p11001.CTRL_ROOM_TEMP, 44))
            writer.close()
            await writer.wait_closed()
            for _ in range(50):
                if not coordinator.data.connected:
                    break
                await asyncio.sleep(0.01)
            self.assertFalse(coordinator.data.connected)


if __name__ == "__main__":
    unittest.main()
