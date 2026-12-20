#!/usr/bin/env python3
"""Protocol unit tests that do not need Home Assistant."""

from __future__ import annotations

import datetime
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "custom_components" / "navien_nr40d"))

from protocol import (  # noqa: E402
    Frame,
    FrameParser,
    crc16,
    decode_device,
    decode_outdoor_temp,
    decode_status,
    parse_ports,
    time_payload,
    whole_degrees,
)


class ProtocolTests(unittest.TestCase):
    def test_roundtrip_frame(self) -> None:
        original = Frame(2, 3, 1, bytes.fromhex("1020304050607080"), 0xCE, bytes([5, 50]))
        encoded = original.encode()
        frames, junk = FrameParser().feed(encoded)
        self.assertEqual(junk, b"")
        self.assertEqual(len(frames), 1)
        frame = frames[0]
        self.assertTrue(frame.crc_ok)
        self.assertEqual(frame.src, 2)
        self.assertEqual(frame.dst, 3)
        self.assertEqual(frame.cmd, 0xCE)
        self.assertEqual(frame.data, bytes([5, 50]))
        self.assertEqual(crc16(encoded[:-2]), int.from_bytes(encoded[-2:], "big"))

    def test_status_decode(self) -> None:
        status = decode_status(bytes.fromhex("01ff000000000000050134326478010a00000003000000000000000001"))
        self.assertEqual(status.error_code, 0)
        self.assertEqual(status.error_key, "ok")
        self.assertEqual(status.current_mode, "room")
        self.assertTrue(status.power)
        self.assertFalse(status.heating)
        self.assertEqual(status.room_temp, 26.0)
        self.assertEqual(status.room_target, 25.0)
        self.assertEqual(status.water_target, 50.0)
        self.assertEqual(status.dhw_target, 60.0)

    def test_outdoor_temp(self) -> None:
        self.assertEqual(decode_outdoor_temp(bytes([5, 3, 1, 0])), 13.5)
        self.assertEqual(decode_outdoor_temp(bytes([2, 7, 0, 0x80])), -7.2)
        self.assertEqual(decode_outdoor_temp(bytes(4)), 0.0)
        status = decode_status(bytes.fromhex("01ff050301000000050134326478010a00000003000200000000000001"))
        self.assertEqual(status.outdoor_temp, 13.5)
        self.assertEqual(status.outdoor_display, 2)

    def test_outdoor_sensor_flag(self) -> None:
        caps = decode_device(bytes.fromhex("1a030104000c0c0002020314500350a001010101033c7801030202010101010100"))
        self.assertEqual(caps.outdoor_display, 2)
        self.assertEqual(caps.outdoor_control, 1)

    def test_error_byte_order(self) -> None:
        status = decode_status(bytes.fromhex("01ff000000000300050134326478010a00000003000000000000000001"))
        self.assertEqual(status.error_code, 3)
        self.assertEqual(status.error_key, "e003")

    def test_whole_degrees(self) -> None:
        self.assertEqual(whole_degrees(25), 50)
        self.assertEqual(whole_degrees(25.4), 50)
        self.assertEqual(whole_degrees("60"), 120)

    def test_time_payload(self) -> None:
        payload = time_payload(datetime.datetime(2026, 10, 20, 11, 30))
        self.assertEqual(list(payload), [26, 10, 20, 3, 11, 30])

    def test_parse_ports(self) -> None:
        self.assertEqual(parse_ports("7000, 21001,21003"), [7000, 21001, 21003])
        with self.assertRaises(ValueError):
            parse_ports("")
        with self.assertRaises(ValueError):
            parse_ports("70000")
        self.assertEqual(parse_ports("6000, 11000-11003,11001"), [6000, 11000, 11001, 11002, 11003])
        for bad in ("11010-11000", "1-100", "a-b", "0-2", "65535-65536"):
            with self.assertRaises(ValueError):
                parse_ports(bad)


if __name__ == "__main__":
    unittest.main()
