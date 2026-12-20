"""Local TCP server that the NR-40D room controller connects to."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    ACK_PAYLOADS,
    CMD_CONTROL,
    CMD_DEVICE_INFO,
    CMD_DEVICE_INFO_REPLY,
    CMD_KEEPALIVE,
    CMD_QUERY,
    CMD_REGISTER,
    CMD_STATUS_REPLY,
    CONF_POLL_INTERVAL,
    CONF_PORTS,
    DEFAULT_HOST,
    DEFAULT_NAME,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_PORTS,
    DHW_LEVELS,
    DOMAIN,
    DST_REMOTE,
    HEATING_MODE_HOT_WATER_ONLY,
    HEATING_MODE_ROOM,
    HEATING_MODE_WATER,
    MODE_GOOUT_OFF,
    MODE_GOOUT_ON,
    MODE_HOT_WATER_ONLY,
    MODE_INSIDE_HEAT,
    MODE_ONDOL_HEAT,
    MODE_POWER_OFF,
    MODE_POWER_ON,
    MODE_WATER_SET_TEMP,
    ROOM_TEMP_MAX,
    ROOM_TEMP_MIN,
    SRC_APP,
    SRC_SERVER,
    WATER_TEMP_MAX,
    WATER_TEMP_MIN,
)
from . import protocol_11001 as p11001
from .protocol import (
    DeviceCaps,
    Frame,
    FrameParser,
    NavienData,
    decode_device,
    decode_status,
    parse_ports,
    time_payload,
    whole_degrees,
)

_LOGGER = logging.getLogger(__name__)


class NavienCoordinator(DataUpdateCoordinator[NavienData]):
    """Accept the room controller, keep local state, and send control frames."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, _LOGGER, name=entry.title, update_interval=None)
        self.entry = entry
        self.data = NavienData()
        self._servers: list[asyncio.AbstractServer] = []
        self._writer: asyncio.StreamWriter | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._query_task: asyncio.Task[None] | None = None
        self._gw: bytes | None = None
        self._proto = 1
        # Protocol of the current connection: "f7" or "11001" (see protocol_11001.py).
        self._variant = "f7"

    @property
    def _host(self) -> str:
        return self.entry.options.get(CONF_HOST, self.entry.data.get(CONF_HOST, DEFAULT_HOST))

    @property
    def _ports(self) -> list[int]:
        raw = self.entry.options.get(CONF_PORTS, self.entry.data.get(CONF_PORTS, DEFAULT_PORTS))
        return parse_ports(raw)

    @property
    def _poll_interval(self) -> int:
        return int(
            self.entry.options.get(
                CONF_POLL_INTERVAL,
                self.entry.data.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
            )
        )

    @property
    def _model(self) -> str:
        device = self.data.device
        return "NR-35D" if device and device.protocol == "11001" else "NR-40D"

    def _sync_device_model(self) -> None:
        """Entities register the device before the controller reports its type."""
        registry = dr.async_get(self.hass)
        entry = registry.async_get_device(identifiers={(DOMAIN, self.entry.entry_id)})
        if entry and entry.model != self._model:
            registry.async_update_device(entry.id, model=self._model)

    @property
    def device_info(self) -> DeviceInfo:
        gateway = self.data.gateway_id or ""
        connections: set[tuple[str, str]] = set()
        if len(gateway) >= 12:
            mac = ":".join(gateway[index : index + 2] for index in range(0, 12, 2))
            connections.add((CONNECTION_NETWORK_MAC, mac))
        device = self.data.device
        sw_version = f"{device.main_ver}.{device.main_sub_ver}" if device else None
        return DeviceInfo(
            identifiers={(DOMAIN, self.entry.entry_id)},
            connections=connections,
            manufacturer="KD Navien",
            model=self._model,
            name=self.entry.data.get(CONF_NAME, DEFAULT_NAME),
            sw_version=sw_version,
        )

    async def async_setup(self) -> None:
        host = self._host
        for port in self._ports:
            handler = self._accept_11001 if port in p11001.PORTS else self._accept
            server = await asyncio.start_server(handler, host, port)
            self._servers.append(server)
            _LOGGER.info("Listening for NR-40D on %s:%s", host, port)
        self.async_set_updated_data(self.data)
        self._poll_task = self.entry.async_create_background_task(
            self.hass, self._poll_loop(), "navien-nr40d-poll"
        )

    async def async_shutdown(self) -> None:
        if self._poll_task:
            self._poll_task.cancel()
            self._poll_task = None
        if self._query_task:
            self._query_task.cancel()
            self._query_task = None
        writer = self._writer
        self._writer = None
        if writer:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass
        for server in self._servers:
            server.close()
            await server.wait_closed()
        self._servers.clear()

    async def _poll_loop(self) -> None:
        polls = 0
        try:
            while True:
                await asyncio.sleep(self._poll_interval)
                if self._writer and self._variant == "11001":
                    await self.async_query()
                elif self._writer and self._gw:
                    await self.async_query()
                    polls += 1
                    # Plugging in the boiler's outdoor sensor flips a capability flag.
                    if polls % 10 == 0:
                        await self._send(CMD_DEVICE_INFO)
        except asyncio.CancelledError:
            return

    async def _accept(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        peer = writer.get_extra_info("peername")
        peer_text = f"{peer[0]}:{peer[1]}" if peer else "unknown"
        if self._writer:
            self._writer.close()
        self._writer = writer
        self._variant = "f7"
        self._gw = None
        # Capabilities belong to this connection, never authorize a command
        # using a previous controller's device information.
        self._set_data(connected=True, peer=peer_text, device=None, status=None)
        _LOGGER.info("NR-40D connected from %s", peer_text)
        parser = FrameParser()
        try:
            while True:
                chunk = await reader.read(4096)
                if not chunk or self._writer is not writer:
                    break
                frames, _junk = parser.feed(chunk)
                for frame in frames:
                    if self._writer is not writer:
                        break
                    if not frame.crc_ok:
                        _LOGGER.warning("Dropped frame with bad CRC: %s", frame)
                        continue
                    if self._gw and self._gw != frame.gw:
                        self._set_data(device=None, status=None)
                    self._gw = frame.gw
                    self._proto = frame.proto
                    await self._handle_frame(frame)
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001
            _LOGGER.info("NR-40D connection from %s closed: %s", peer_text, err)
        finally:
            if self._writer is writer:
                self._writer = None
                self._set_data(connected=False, peer=None)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass
            _LOGGER.info("NR-40D disconnected (%s)", peer_text)

    async def _accept_11001(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Connection from the NR-35D controller, which uses TCP 11001."""
        peer = writer.get_extra_info("peername")
        peer_text = f"{peer[0]}:{peer[1]}" if peer else "unknown"
        if self._writer:
            self._writer.close()
        self._writer = writer
        self._variant = "11001"
        self._gw = None
        self._set_data(connected=True, peer=peer_text, device=None, status=None)
        local = writer.get_extra_info("sockname")
        _LOGGER.info("NR-35D connected on port %s from %s", local[1] if local else "?", peer_text)
        parser = p11001.FrameParser()
        ping_task = self.hass.async_create_background_task(
            self._ping_loop_11001(writer), "navien-nr40d-ping"
        )
        try:
            await self.async_query()
            while True:
                chunk = await reader.read(4096)
                if not chunk or self._writer is not writer:
                    break
                frames, junk = parser.feed(chunk)
                if junk:
                    _LOGGER.debug("Skipped %d unknown bytes: %s", len(junk), junk.hex(" "))
                for frame in frames:
                    if self._writer is not writer:
                        break
                    await self._handle_frame_11001(frame)
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001
            _LOGGER.info("NR-40D connection from %s closed: %s", peer_text, err)
        finally:
            ping_task.cancel()
            if self._writer is writer:
                self._writer = None
                self._set_data(connected=False, peer=None)
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass
            _LOGGER.info("NR-40D disconnected (%s)", peer_text)

    async def _ping_loop_11001(self, writer: asyncio.StreamWriter) -> None:
        try:
            while self._writer is writer and not writer.is_closing():
                await asyncio.sleep(p11001.PING_INTERVAL)
                if self._writer is not writer or writer.is_closing():
                    return
                await self._send_raw(p11001.build_ping())
        except asyncio.CancelledError:
            return
        except HomeAssistantError as err:
            _LOGGER.debug("Ping failed: %s", err)

    async def _handle_frame_11001(self, frame: p11001.Frame) -> None:
        _LOGGER.debug("RX %s", frame)
        if frame.type == p11001.T_PING:
            await self._send_raw(p11001.build_ping_ack(frame.seq))
            return
        if frame.type == p11001.T_STATUS and frame.gw:
            if self._gw and self._gw != frame.gw:
                self._set_data(device=None, status=None)
            self._gw = frame.gw
            self._set_data(
                status=p11001.decode_status(frame),
                device=p11001.decode_device(frame),
                gateway_id=frame.gw.hex(),
            )
            self._sync_device_model()

    async def _control_11001(self, code: int, value: int = 0, seq: int = p11001.SEQ_SETPOINT) -> None:
        if self._writer is None or not self._gw:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="tcp_send_failed")
        # The controller answers every command with a status frame.
        await self._send_raw(p11001.build_control(self._gw, code, value, seq))

    def _require_f7(self) -> None:
        """Commands that are only known for the F7 controller."""
        if self._variant != "f7":
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="unsupported_by_controller"
            )

    async def _handle_frame(self, frame: Frame) -> None:
        writer = self._writer
        _LOGGER.debug("RX %s", frame)
        if frame.cmd == CMD_KEEPALIVE:
            await self._send(0x65, time_payload(), SRC_SERVER)
            if self._writer is writer and not self.data.device:
                await self._send(CMD_DEVICE_INFO)
            return
        if frame.cmd in ACK_PAYLOADS:
            await self._send(frame.cmd + 0x64, ACK_PAYLOADS[frame.cmd], SRC_SERVER)
        else:
            await self._send((frame.cmd + 0x64) & 0xFF, b"\x01", SRC_SERVER)

        if self._writer is not writer:
            return

        if frame.cmd == CMD_REGISTER:
            self.hass.loop.call_later(
                2, lambda: self.hass.async_create_task(self.async_query())
            )
            self.hass.loop.call_later(
                5, lambda: self.hass.async_create_task(self._send(CMD_DEVICE_INFO))
            )
        elif frame.cmd == CMD_DEVICE_INFO_REPLY:
            device = decode_device(frame.data) if len(frame.data) >= 23 else None
            status = self.data.status
            if status is not None:
                status = decode_status(bytes.fromhex(status.raw), device or DeviceCaps())
            self._set_data(device=device, status=status, gateway_id=frame.gw.hex())
        elif frame.cmd == CMD_STATUS_REPLY and frame.data[:1] == b"\x01":
            device = self.data.device or DeviceCaps()
            self._set_data(status=decode_status(frame.data, device), gateway_id=frame.gw.hex())

    def _set_data(self, **changes: Any) -> None:
        current = self.data
        self.async_set_updated_data(
            NavienData(
                connected=changes.get("connected", current.connected),
                peer=changes.get("peer", current.peer),
                gateway_id=changes.get("gateway_id", current.gateway_id),
                device=changes.get("device", current.device),
                status=changes.get("status", current.status),
            )
        )

    def _validate_control_payload(self, payload: bytes) -> None:
        """Authorize stepped DHW commands only for the verified device profile."""
        if not payload:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_control_payload")
        device = self.data.device
        if payload[0] == MODE_HOT_WATER_ONLY:
            if len(payload) != 1:
                raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_control_payload")
            if not device or not device.domestic_dhw_control_verified:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="hot_water_only_unverified")
        if payload[0] == MODE_WATER_SET_TEMP:
            if len(payload) != 2:
                raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_control_payload")
            value = payload[1]
            if device and device.dhw_level_supported:
                if not device.domestic_dhw_control_verified:
                    raise HomeAssistantError(translation_domain=DOMAIN, translation_key="dhw_control_unverified")
                if value not in DHW_LEVELS.values():
                    raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_dhw_level")
                return
            if not device or not device.dhw_temperature_supported or value <= 3:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="dhw_control_unverified")
            minimum, maximum = device.dhw_temp_min, device.dhw_temp_max
            if minimum is None or maximum is None:
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="dhw_limits_unknown")
            if not minimum <= value / 2 <= maximum:
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="temperature_out_of_range",
                    translation_placeholders={"minimum": str(minimum), "maximum": str(maximum)},
                )

    async def _send(self, cmd: int, data: bytes = b"", src: int = SRC_APP) -> None:
        if cmd == CMD_CONTROL:
            self._validate_control_payload(data)
            is_domestic_dhw = data[0] == MODE_HOT_WATER_ONLY or (
                data[0] == MODE_WATER_SET_TEMP and data[1] in DHW_LEVELS.values()
            )
            if is_domestic_dhw and (self._writer is None or not self._gw):
                raise HomeAssistantError(translation_domain=DOMAIN, translation_key="tcp_send_failed")
        if not self._gw:
            _LOGGER.debug("No gateway id yet, dropping cmd 0x%02x", cmd)
            return
        await self._send_raw(Frame(src, DST_REMOTE, self._proto, self._gw, cmd, data).encode())

    async def _send_raw(self, packet: bytes) -> None:
        writer = self._writer
        if writer is None:
            _LOGGER.debug("Controller is not connected, dropping %s", packet.hex())
            return
        try:
            writer.write(packet)
            await writer.drain()
        except OSError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="tcp_send_failed"
            ) from err
        _LOGGER.debug("TX %s", packet.hex(" "))

    async def async_query(self) -> None:
        if self._variant == "11001":
            await self._send_raw(p11001.build_hello())
        else:
            await self._send(CMD_QUERY, b"\x00")

    async def async_control(self, mode: int, value: int | None = None) -> None:
        self._require_f7()
        if type(mode) is not int or (value is not None and type(value) is not int):
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_control_payload")
        try:
            payload = bytes([mode]) if value is None else bytes([mode, value])
        except (TypeError, ValueError, OverflowError) as err:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_control_payload") from err
        await self._send(CMD_CONTROL, payload)
        if self._query_task:
            self._query_task.cancel()
        self._query_task = self.hass.async_create_task(self._query_later())

    async def _query_later(self) -> None:
        try:
            await asyncio.sleep(3)
            await self.async_query()
        except asyncio.CancelledError:
            return

    async def async_set_power(self, on: bool) -> None:
        if self._variant == "11001":
            # Power on restores the last heating mode.
            code = p11001.CTRL_POWER_ON if on else p11001.CTRL_POWER_OFF
            await self._control_11001(code, 0, p11001.SEQ_POWER)
            return
        await self.async_control(MODE_POWER_ON if on else MODE_POWER_OFF)

    async def async_set_away(self, on: bool) -> None:
        self._require_f7()
        await self.async_control(MODE_GOOUT_ON if on else MODE_GOOUT_OFF)

    @staticmethod
    def _checked_temperature(temperature: float, minimum: float, maximum: float) -> float:
        try:
            value = float(temperature)
        except (TypeError, ValueError, OverflowError) as err:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_temperature") from err
        if not minimum <= value <= maximum:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="temperature_out_of_range",
                translation_placeholders={"minimum": str(minimum), "maximum": str(maximum)},
            )
        return value

    async def async_set_room_temp(self, temperature: float) -> None:
        device = self.data.device
        minimum = device.room_temp_min if device else ROOM_TEMP_MIN
        maximum = device.room_temp_max if device else ROOM_TEMP_MAX
        value = self._checked_temperature(temperature, minimum, maximum)
        if self._variant == "11001":
            # Also switches the controller to room-thermostat mode.
            await self._control_11001(p11001.CTRL_ROOM_TEMP, p11001.half_degrees(value))
            return
        await self.async_control(MODE_INSIDE_HEAT, whole_degrees(value))

    async def async_set_water_temp(self, temperature: float) -> None:
        device = self.data.device
        minimum = device.water_temp_min if device else WATER_TEMP_MIN
        maximum = device.water_temp_max if device else WATER_TEMP_MAX
        value = self._checked_temperature(temperature, minimum, maximum)
        if self._variant == "11001":
            # Also switches the controller to flow-temperature mode.
            await self._control_11001(p11001.CTRL_WATER_TEMP, p11001.half_degrees(value))
            return
        await self.async_control(MODE_ONDOL_HEAT, whole_degrees(value))

    async def async_set_dhw_temp(self, temperature: float) -> None:
        self._require_f7()
        try:
            target = whole_degrees(temperature)
        except (TypeError, ValueError, OverflowError) as err:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_temperature") from err
        device = self.data.device
        # A temperature setter must never accidentally encode a valid level
        # (for example 1 °C -> raw 2) on stepped devices.
        if not device or not device.dhw_temperature_supported or device.dhw_level_supported:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="dhw_control_unverified")
        await self.async_control(MODE_WATER_SET_TEMP, target)

    async def async_set_hot_water_only(self) -> None:
        self._require_f7()
        device = self.data.device
        if not device or not device.hot_water_only_supported:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="hot_water_only_unsupported")
        await self.async_control(MODE_HOT_WATER_ONLY)

    async def async_set_dhw_level(self, level: int) -> None:
        self._require_f7()
        if type(level) is not int or level not in DHW_LEVELS.values():
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="invalid_dhw_level")
        device = self.data.device
        if not device or not device.dhw_level_supported:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="dhw_level_unsupported")
        await self.async_control(MODE_WATER_SET_TEMP, level)

    async def async_set_heating_mode(self, mode: str) -> None:
        status = self.data.status
        if mode == HEATING_MODE_ROOM:
            target = status.room_target if status else 21
            await self.async_set_room_temp(target)
        elif mode == HEATING_MODE_WATER:
            target = status.water_target if status else 50
            await self.async_set_water_temp(target)
        elif mode == HEATING_MODE_HOT_WATER_ONLY:
            await self.async_set_hot_water_only()
        else:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_heating_mode",
                translation_placeholders={"mode": str(mode)},
            )
