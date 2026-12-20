"""Shared entity helpers."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import NavienCoordinator
from .protocol import NavienStatus


class NavienEntity(CoordinatorEntity[NavienCoordinator]):
    """Base entity attached to the single NR-40D device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: NavienCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{key}"

    @property
    def device_info(self) -> DeviceInfo:
        return self.coordinator.device_info

    @property
    def available(self) -> bool:
        # Stay visible in pickers while the remote is offline; the card shows link state.
        return super().available

    @property
    def status(self) -> NavienStatus | None:
        return self.coordinator.data.status



def async_add_capability_entity(entry, coordinator, async_add_entities, entity_type, capability):
    """Add once when the first matching device info arrives (including late replies)."""
    added = False

    @callback
    def add_if_supported():
        nonlocal added
        device = coordinator.data.device
        if not added and device and getattr(device, capability):
            added = True
            async_add_entities([entity_type(coordinator)])

    entry.async_on_unload(coordinator.async_add_listener(add_if_supported))
    add_if_supported()
