"""Climate entity for room heating."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    PRESET_AWAY,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_HALVES, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN, HEATING_MODE_HOT_WATER_ONLY, ROOM_TEMP_MAX, ROOM_TEMP_MIN
from .entity import NavienEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    async_add_entities([NavienClimate(hass.data[DOMAIN][entry.entry_id])])


class NavienClimate(NavienEntity, ClimateEntity):
    """Room thermostat. Changing the target switches the boiler to room mode."""

    _attr_translation_key = "boiler"
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_precision = PRECISION_HALVES

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "climate")

    @property
    def _away_supported(self) -> bool:
        device = self.coordinator.data.device
        return device is None or device.away_supported

    @property
    def supported_features(self) -> ClimateEntityFeature:
        features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )
        if self._away_supported:
            features |= ClimateEntityFeature.PRESET_MODE
        return features

    @property
    def preset_modes(self) -> list[str] | None:
        return [PRESET_NONE, PRESET_AWAY] if self._away_supported else None

    @property
    def target_temperature_step(self) -> float:
        device = self.coordinator.data.device
        return 0.5 if device and device.half_degree_setpoints else 1

    @property
    def hvac_mode(self) -> HVACMode:
        status = self.status
        return (
            HVACMode.HEAT
            if status and status.power and status.current_mode != HEATING_MODE_HOT_WATER_ONLY
            else HVACMode.OFF
        )

    @property
    def hvac_action(self) -> HVACAction | None:
        status = self.status
        if not status or self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if status.heating is None:
            return None
        return HVACAction.HEATING if status.heating else HVACAction.IDLE

    @property
    def current_temperature(self) -> float | None:
        return None if self.status is None else self.status.room_temp

    @property
    def target_temperature(self) -> float | None:
        return None if self.status is None else self.status.room_target

    @property
    def min_temp(self) -> float:
        device = self.coordinator.data.device
        return device.room_temp_min if device else ROOM_TEMP_MIN

    @property
    def max_temp(self) -> float:
        device = self.coordinator.data.device
        return device.room_temp_max if device else ROOM_TEMP_MAX

    @property
    def preset_mode(self) -> str | None:
        if not self._away_supported:
            return None
        status = self.status
        return PRESET_AWAY if status and status.current_mode == "away" else PRESET_NONE

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self.coordinator.async_set_power(hvac_mode != HVACMode.OFF)

    async def async_turn_on(self) -> None:
        await self.coordinator.async_set_power(True)

    async def async_turn_off(self) -> None:
        await self.coordinator.async_set_power(False)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is not None:
            await self.coordinator.async_set_room_temp(temperature)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self.coordinator.async_set_away(preset_mode == PRESET_AWAY)
