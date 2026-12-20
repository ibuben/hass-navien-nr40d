"""Heating mode select."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DHW_LEVELS,
    DOMAIN,
    HEATING_MODE_HOT_WATER_ONLY,
    HEATING_MODES,
)
from .entity import NavienEntity, async_add_capability_entity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([NavienHeatingModeSelect(coordinator)])
    async_add_capability_entity(
        entry, coordinator, async_add_entities, NavienDhwLevelSelect, "dhw_level_supported"
    )


class NavienHeatingModeSelect(NavienEntity, SelectEntity):
    _attr_translation_key = "heating_mode"

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "heating_mode")

    @property
    def available(self) -> bool:
        return super().available and self.status is not None

    @property
    def current_option(self) -> str | None:
        status = self.status
        if status is None:
            return None
        return status.current_mode if status.current_mode in self.options else None

    @property
    def options(self) -> list[str]:
        device = self.coordinator.data.device
        if (device and device.hot_water_only_supported) or (
            self.status and self.status.current_mode == HEATING_MODE_HOT_WATER_ONLY
        ):
            return [*HEATING_MODES, HEATING_MODE_HOT_WATER_ONLY]
        return list(HEATING_MODES)

    @property
    def extra_state_attributes(self) -> dict[str, bool]:
        device = self.coordinator.data.device
        return {"hot_water_only_command_verified": bool(device and device.domestic_dhw_control_verified)}

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_heating_mode(option)



class NavienDhwLevelSelect(NavienEntity, SelectEntity):
    _attr_translation_key = "dhw_level"
    _attr_options = list(DHW_LEVELS)

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "dhw_level")

    @property
    def available(self) -> bool:
        device = self.coordinator.data.device
        return bool(super().available and self.status is not None and
                    device and device.dhw_level_supported)

    @property
    def extra_state_attributes(self) -> dict[str, bool]:
        device = self.coordinator.data.device
        return {"command_verified": bool(device and device.domestic_dhw_control_verified)}

    @property
    def current_option(self) -> str | None:
        if self.status is not None:
            return next((key for key, level in DHW_LEVELS.items()
                         if level == self.status.dhw_level), None)
        return None

    async def async_select_option(self, option: str) -> None:
        if option not in DHW_LEVELS:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_dhw_option",
                translation_placeholders={"option": str(option)},
            )
        await self.coordinator.async_set_dhw_level(DHW_LEVELS[option])
