"""Number entities for water and DHW setpoints."""

from __future__ import annotations

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DHW_TEMP_MAX,
    DHW_TEMP_MIN,
    DOMAIN,
    ROOM_TEMP_MAX,
    ROOM_TEMP_MIN,
    WATER_TEMP_MAX,
    WATER_TEMP_MIN,
)
from .coordinator import NavienCoordinator
from .entity import NavienEntity, async_add_capability_entity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: NavienCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            NavienRoomTempNumber(coordinator),
            NavienWaterTempNumber(coordinator),
        ]
    )
    async_add_capability_entity(
        entry, coordinator, async_add_entities, NavienDhwTempNumber, "dhw_temperature_supported"
    )


class NavienNumber(NavienEntity, NumberEntity):
    @property
    def native_step(self) -> float:
        device = self.coordinator.data.device
        return 0.5 if device and device.half_degree_setpoints else 1
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_mode = NumberMode.SLIDER

    @property
    def available(self) -> bool:
        return super().available and self.status is not None


class NavienRoomTempNumber(NavienNumber):
    _attr_translation_key = "room_target"

    def __init__(self, coordinator: NavienCoordinator) -> None:
        super().__init__(coordinator, "room_target")

    @property
    def native_min_value(self) -> float:
        device = self.coordinator.data.device
        return device.room_temp_min if device else ROOM_TEMP_MIN

    @property
    def native_max_value(self) -> float:
        device = self.coordinator.data.device
        return device.room_temp_max if device else ROOM_TEMP_MAX

    @property
    def native_value(self) -> float | None:
        return None if self.status is None else self.status.room_target

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_room_temp(value)


class NavienWaterTempNumber(NavienNumber):
    _attr_translation_key = "water_temp"

    def __init__(self, coordinator: NavienCoordinator) -> None:
        super().__init__(coordinator, "water_temp")

    @property
    def native_min_value(self) -> float:
        device = self.coordinator.data.device
        return device.water_temp_min if device else WATER_TEMP_MIN

    @property
    def native_max_value(self) -> float:
        device = self.coordinator.data.device
        return device.water_temp_max if device else WATER_TEMP_MAX

    @property
    def native_value(self) -> float | None:
        return None if self.status is None else self.status.water_target

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_water_temp(value)


class NavienDhwTempNumber(NavienNumber):
    _attr_translation_key = "dhw_temp"

    def __init__(self, coordinator: NavienCoordinator) -> None:
        super().__init__(coordinator, "dhw_temp")

    @property
    def available(self) -> bool:
        device = self.coordinator.data.device
        return bool(super().available and device and device.dhw_temperature_supported)

    @property
    def native_min_value(self) -> float:
        device = self.coordinator.data.device
        return device.dhw_temp_min if device and device.dhw_temp_min is not None else DHW_TEMP_MIN

    @property
    def native_max_value(self) -> float:
        device = self.coordinator.data.device
        return device.dhw_temp_max if device and device.dhw_temp_max is not None else DHW_TEMP_MAX

    @property
    def native_value(self) -> float | None:
        return None if self.status is None else self.status.dhw_target

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_dhw_temp(value)
