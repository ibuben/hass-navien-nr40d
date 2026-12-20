"""Navien NR-35D room controller: talks to the cloud on TCP 11001.

Contributed by a user from their own capture of the controller's cloud traffic;
not verified on the maintainer's hardware.

Frame: seq | type | len(LE16) | gateway_id[8] | data | crc16(BE)
len is the size of the whole frame including the CRC. Short 6-byte frames
(hello 0x85, ping 0x00) carry no gateway_id. CRC is the same CRC-16/BUYPASS
as the F7 protocol.

The decoders return the same NavienStatus / DeviceCaps as the F7 protocol, so
the entities need no special cases. Modes are mapped to the F7 mode numbers
(off 1, room 5, water 6); the controller's own byte stays in ``raw``.
"""

from __future__ import annotations

import struct

try:
    from .const import (
        CURRENT_MODES,
        ERROR_KEYS,
        MODE_INSIDE_HEAT,
        MODE_ONDOL_HEAT,
        MODE_POWER_OFF,
        ROOM_TEMP_MAX,
        ROOM_TEMP_MIN,
        WATER_TEMP_MAX,
        WATER_TEMP_MIN,
    )
    from .protocol import DeviceCaps, NavienStatus, crc16
except ImportError:  # unittest without the Home Assistant package
    from const import (
        CURRENT_MODES,
        ERROR_KEYS,
        MODE_INSIDE_HEAT,
        MODE_ONDOL_HEAT,
        MODE_POWER_OFF,
        ROOM_TEMP_MAX,
        ROOM_TEMP_MIN,
        WATER_TEMP_MAX,
        WATER_TEMP_MIN,
    )
    from protocol import DeviceCaps, NavienStatus, crc16

# The NR-35D tries 6000 and 11000-11010 (seen by its owner); the cloud listens
# on all of them, so every one of these ports speaks this protocol.
PORT = 11001
PORTS = frozenset({6000, *range(11000, 11011)})

T_PING = 0x00
T_STATUS = 0x02
T_CONTROL = 0x83
T_HELLO = 0x85

CTRL_POWER_OFF = 0x01
CTRL_POWER_ON = 0x02
CTRL_ROOM_TEMP = 0x05
CTRL_WATER_TEMP = 0x06

# The cloud used seq 01 for power commands and seq 02 for setpoints.
SEQ_POWER = 0x01
SEQ_SETPOINT = 0x02

# Must be shorter than the controller's ~12 s watchdog.
PING_INTERVAL = 5

# Controller mode byte -> F7 mode number used by the entities.
MODE_MAP = {0x01: MODE_POWER_OFF, 0x03: MODE_INSIDE_HEAT, 0x04: MODE_ONDOL_HEAT}

GW_LEN = 8
SHORT_LEN = 6
MAX_LEN = 1024
STATUS_LEN = 48


def half_degrees(value: float) -> int:
    """Setpoints travel in 0.5 °C units (0x2f = 23.5 °C)."""
    return max(0, min(255, int(round(float(value) * 2))))


class Frame:
    def __init__(self, seq: int, type: int, gw: bytes | None = None, data: bytes = b"") -> None:
        self.seq = seq
        self.type = type
        self.gw = bytes(gw) if gw else None
        self.data = bytes(data)
        self.raw = b""

    def encode(self) -> bytes:
        payload = (self.gw or b"") + self.data
        body = bytes([self.seq & 0xFF, self.type]) + struct.pack("<H", 4 + len(payload) + 2) + payload
        return body + struct.pack(">H", crc16(body))

    def __repr__(self) -> str:
        gw = self.gw.hex() if self.gw else "-"
        return f"Frame11001(seq={self.seq} type=0x{self.type:02x} gw={gw} data={self.data.hex(' ')})"


class FrameParser:
    """Incremental parser; returns (frames, junk) for each chunk. Resyncs on bad CRC."""

    def __init__(self) -> None:
        self.buf = bytearray()

    def feed(self, chunk: bytes) -> tuple[list[Frame], bytes]:
        self.buf += chunk
        frames: list[Frame] = []
        junk = bytearray()
        while len(self.buf) >= 4:
            total = self.buf[2] | (self.buf[3] << 8)
            if total < SHORT_LEN or total > MAX_LEN or SHORT_LEN < total < 4 + GW_LEN + 2:
                junk.append(self.buf.pop(0))
                continue
            if len(self.buf) < total:
                break
            raw = bytes(self.buf[:total])
            if crc16(raw[:-2]) != struct.unpack(">H", raw[-2:])[0]:
                junk.append(self.buf.pop(0))
                continue
            del self.buf[:total]
            if total == SHORT_LEN:
                frame = Frame(raw[0], raw[1])
            else:
                frame = Frame(raw[0], raw[1], raw[4 : 4 + GW_LEN], raw[4 + GW_LEN : -2])
            frame.raw = raw
            frames.append(frame)
        return frames, bytes(junk)


def build_hello() -> bytes:
    """01 85 06 00 0a 44: the cloud sends it after connect, the controller answers with status."""
    return Frame(0x01, T_HELLO).encode()


def build_ping(seq: int = 0x01) -> bytes:
    return Frame(seq, T_PING).encode()


def build_ping_ack(seq: int) -> bytes:
    """Reply to the controller's keepalive: same seq, type with the 0x80 bit set."""
    return Frame(seq, T_PING | 0x80).encode()


def build_control(gw: bytes, code: int, value: int = 0, seq: int = SEQ_SETPOINT) -> bytes:
    """21-byte command: seq 83 15 00 <gw8> 01 code 01 00 00 00 value <crc>."""
    return Frame(seq, T_CONTROL, gw, bytes([0x01, code, 0x01, 0x00, 0x00, 0x00, value & 0xFF])).encode()


def decode_status(frame: Frame) -> NavienStatus:
    raw = frame.raw.ljust(STATUS_LEN, b"\x00")
    mode_byte = raw[25]
    mode = MODE_MAP.get(mode_byte, 0)
    error = raw[21]
    power = mode != MODE_POWER_OFF
    flame = bool(raw[36] & 0x80)
    return NavienStatus(
        error_code=error,
        error_key=ERROR_KEYS.get(error, "unknown"),
        current_mode=CURRENT_MODES.get(mode, f"0x{mode_byte:02x}"),
        current_mode_raw=mode,
        power=power,
        heating=flame if power else False,
        flame=flame,
        operate_mode_raw=raw[36],
        room_temp=raw[26] / 2,
        room_target=raw[27] / 2,
        water_target=raw[28] / 2,
        # No DHW command is known for this controller, so no DHW target is shown.
        dhw_target=None,
        dhw_target_raw=raw[22],
        raw=raw.hex(),
    )


def _limits(low: int, high: int, default: tuple[float, float]) -> tuple[float, float]:
    """Use the advertised bounds only when they make sense (short frames carry zeros)."""
    return (low / 2, high / 2) if 0 < low < high else default


def decode_device(frame: Frame) -> DeviceCaps:
    raw = frame.raw.ljust(STATUS_LEN, b"\x00")
    room_min, room_max = _limits(raw[42], raw[43], (ROOM_TEMP_MIN, ROOM_TEMP_MAX))
    water_min, water_max = _limits(raw[40], raw[41], (WATER_TEMP_MIN, WATER_TEMP_MAX))
    return DeviceCaps(
        room_temp_min=room_min,
        room_temp_max=room_max,
        water_temp_min=water_min,
        water_temp_max=water_max,
        # DHW bounds are reported, but no DHW command is known.
        dhw_temp_min=None,
        dhw_temp_max=None,
        dhw_min_raw=raw[38],
        dhw_max_raw=raw[39],
        dhw_temperature_supported=False,
        away_supported=False,
        half_degree_setpoints=True,
        protocol="11001",
        raw=raw[12:46].hex(),
    )
