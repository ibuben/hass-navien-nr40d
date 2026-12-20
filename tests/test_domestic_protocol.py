"""Captured NR-40D domestic packets and legacy temperature profile regressions."""

from pathlib import Path
import ast
import json
from string import Formatter
import unittest

from tests.test_protocol import FrameParser, crc16, decode_device, decode_status

FIXTURES = Path(__file__).parent / "fixtures"
INTEGRATION = FIXTURES.parents[1] / "custom_components" / "navien_nr40d"


def capture(name):
    return bytes.fromhex((FIXTURES / f"{name}.hex").read_text())


def official_control_captures():
    return json.loads((FIXTURES / "domestic_control_20261220.json").read_text())


class DomesticProtocolTests(unittest.TestCase):
    def test_device_capabilities(self):
        device = decode_device(capture("domestic_device"))
        self.assertEqual((device.model_code, device.type_code, device.nation_code), (0x55, 0, 1))
        self.assertEqual((device.room_temp_min, device.room_temp_max), (10, 40))
        self.assertEqual((device.water_temp_min, device.water_temp_max), (40, 83))
        self.assertEqual((device.dhw_min_raw, device.dhw_max_raw), (1, 3))
        self.assertTrue(device.dhw_level_supported)
        self.assertTrue(device.hot_water_only_supported)
        self.assertTrue(device.domestic_dhw_control_verified)
        self.assertFalse(device.dhw_temperature_supported)
        self.assertIsNone(device.dhw_temp_min)
        self.assertIsNone(device.dhw_temp_max)

    def test_model_alone_does_not_identify_profile(self):
        packet = bytearray(capture("domestic_device"))
        for offset, different in [(1, 1), (3, 4), (21, 2), (22, 4)]:
            modified = packet.copy()
            modified[offset] = different
            with self.subTest(offset=offset):
                device = decode_device(modified)
                self.assertFalse(device.dhw_level_supported)
                self.assertFalse(device.dhw_temperature_supported)
        self.assertFalse(decode_device(packet[:22]).dhw_level_supported)
        packet[21:23] = bytes([60, 120])
        device = decode_device(packet)
        self.assertFalse(device.dhw_level_supported)
        self.assertTrue(device.dhw_temperature_supported)

    def test_control_verified_only_for_captured_firmware(self):
        packet = bytearray(capture("domestic_device"))
        for offset in (0, 1, 3, 5, 6, 7, 21, 22):
            with self.subTest(offset=offset):
                modified = packet.copy()
                modified[offset] ^= 1
                caps = decode_device(modified)
                self.assertFalse(caps.domestic_dhw_control_verified)
                if offset in (5, 6):
                    # Other firmware may still be shown as read-only.
                    self.assertTrue(caps.dhw_level_supported)
        self.assertFalse(decode_device(capture("legacy_device")).domestic_dhw_control_verified)

    def test_official_control_and_status_frames(self):
        caps = decode_device(capture("domestic_device"))
        cases = {
            "hot_water_only": (b"\x0a", 3),
            "low": (b"\x0b\x01", 1),
            "medium": (b"\x0b\x02", 2),
            "high": (b"\x0b\x03", 3),
        }
        for name, pair in official_control_captures()["commands"].items():
            with self.subTest(name=name):
                expected_payload, expected_level = cases[name]
                command = bytes.fromhex(pair["command"])
                reply = bytes.fromhex(pair["status"])
                for packet, cmd in ((command, 0xCE), (reply, 0x07)):
                    frames, junk = FrameParser().feed(packet)
                    self.assertEqual(junk, b"")
                    self.assertEqual(len(frames), 1)
                    self.assertTrue(frames[0].crc_ok)
                    self.assertEqual(frames[0].cmd, cmd)
                    self.assertEqual(frames[0].encode(), packet)
                    self.assertEqual(crc16(packet[:-2]), int.from_bytes(packet[-2:], "big"))
                frame = FrameParser().feed(command)[0][0]
                self.assertEqual((frame.src, frame.dst, frame.proto), (2, 3, 1))
                self.assertEqual(frame.data, expected_payload)
                status_frame = FrameParser().feed(reply)[0][0]
                self.assertEqual(len(status_frame.data), 29)
                status = decode_status(status_frame.data, caps)
                self.assertEqual(status.current_mode_raw, 0x0A)
                self.assertEqual(status.dhw_target_raw, expected_level)
                self.assertEqual(status.dhw_level, expected_level)
                self.assertIsNone(status.flame)
                self.assertFalse(status.heating)

    def test_captured_hot_water_only(self):
        device = decode_device(capture("domestic_device"))
        packet = capture("domestic_hot_water_status")
        self.assertEqual(len(packet), 29)
        status = decode_status(packet, device)
        self.assertEqual(status.current_mode, "hot_water_only")
        self.assertEqual(status.current_mode_raw, 0x0A)
        self.assertTrue(status.power)
        self.assertFalse(status.heating)
        self.assertIsNone(status.flame)
        self.assertEqual(status.operate_mode_raw, 1)
        self.assertEqual((status.room_temp, status.room_target, status.water_target), (22, 10, 50))
        self.assertEqual(status.dhw_level, 3)
        self.assertEqual(status.dhw_target_raw, 3)
        self.assertIsNone(status.dhw_target)

    def test_observed_levels_and_operate_bytes(self):
        device = decode_device(capture("domestic_device"))
        packet = bytearray(capture("domestic_hot_water_status"))
        # The base packet is captured; these individual bytes reproduce observed values.
        for level in (1, 2, 3):
            for operate in (1, 2):
                with self.subTest(level=level, operate=operate):
                    packet[13], packet[9] = level, operate
                    status = decode_status(packet, device)
                    self.assertEqual(status.dhw_level, level)
                    self.assertEqual(status.dhw_target_raw, level)
                    self.assertIsNone(status.dhw_target)
                    self.assertFalse(status.heating)
                    self.assertIsNone(status.flame)
        for level in (0, 4, 0xFF):
            packet[13] = level
            status = decode_status(packet, device)
            self.assertEqual(status.dhw_target_raw, level)
            self.assertIsNone(status.dhw_level)
            self.assertIsNone(status.dhw_target)

    def test_domestic_heating_and_flame_unverified(self):
        device = decode_device(capture("domestic_device"))
        packet = bytearray(capture("domestic_hot_water_status"))
        for mode in (5, 6):
            packet[8], packet[9] = mode, 2
            status = decode_status(packet, device)
            self.assertIsNone(status.heating)
            self.assertIsNone(status.flame)

    def test_legacy_temperature_device(self):
        device = decode_device(capture("legacy_device"))
        self.assertFalse(device.dhw_level_supported)
        self.assertTrue(device.dhw_temperature_supported)
        self.assertEqual((device.dhw_temp_min, device.dhw_temp_max), (30, 60))
        packet = bytearray(capture("legacy_status"))
        packet[9] = 2
        status = decode_status(packet, device)
        self.assertEqual(status.dhw_target, 60)
        self.assertEqual(status.dhw_target_raw, 120)
        self.assertIsNone(status.dhw_level)
        self.assertTrue(status.heating)
        self.assertTrue(status.flame)
        packet[8] = 0x0A
        status = decode_status(packet, device)
        self.assertFalse(status.heating)
        self.assertIsNone(status.flame)

    def test_crc_known_vector(self):
        self.assertEqual(crc16(b"123456789"), 0xFEE8)

    def test_entity_and_exception_translation_key_coverage(self):
        strings = json.loads((INTEGRATION / "strings.json").read_text())
        for path in INTEGRATION.glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Assign) and any(
                    isinstance(target, ast.Name) and target.id == "_attr_translation_key"
                    for target in node.targets
                ):
                    key = ast.literal_eval(node.value)
                    self.assertIn(key, strings["entity"][path.stem], path.name)
                if isinstance(node, ast.Call):
                    for keyword in node.keywords:
                        if keyword.arg == "translation_key" and isinstance(keyword.value, ast.Constant):
                            self.assertIn(keyword.value.value, strings["exceptions"], path.name)

    def test_translations_have_matching_keys(self):
        def keys(data):
            return {
                key: keys(value) if isinstance(value, dict) else {
                    placeholder
                    for _, placeholder, _, _ in Formatter().parse(value)
                    if placeholder is not None
                }
                for key, value in data.items()
            }
        strings = json.loads((INTEGRATION / "strings.json").read_text())
        for lang in ("en", "ru", "ko"):
            translation = json.loads((INTEGRATION / "translations" / f"{lang}.json").read_text())
            self.assertEqual(keys(translation), keys(strings), lang)
            if lang == "en":
                self.assertEqual(translation, strings)
        for name in ("icons.json", "manifest.json"):
            json.loads((INTEGRATION / name).read_text())


if __name__ == "__main__":
    unittest.main()
