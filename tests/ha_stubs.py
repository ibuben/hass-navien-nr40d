"""Minimal Home Assistant API doubles; no integration setup or sockets."""

import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import patch


class DataUpdateCoordinator:
    def __class_getitem__(cls, _item):
        return cls

    def __init__(self, hass, *_args, **_kwargs):
        self.hass = hass
        self.listeners = []

    def async_add_listener(self, listener):
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)

    def async_set_updated_data(self, data):
        self.data = data
        for listener in self.listeners[:]:
            listener()


class CoordinatorEntity:
    available = True

    def __class_getitem__(cls, _item):
        return cls

    def __init__(self, coordinator):
        self.coordinator = coordinator


class HomeAssistantError(Exception):
    def __init__(self, *args, translation_domain=None, translation_key=None, translation_placeholders=None):
        super().__init__(*args)
        self.translation_domain = translation_domain
        self.translation_key = translation_key
        self.translation_placeholders = translation_placeholders


class ServiceValidationError(HomeAssistantError):
    pass


def module(name, **attrs):
    result = ModuleType(name)
    result.__dict__.update(attrs)
    return result


def load_modules():
    """Import production modules under an isolated package and scoped HA doubles."""
    modes = SimpleNamespace(OFF="off", HEAT="heat")
    actions = SimpleNamespace(OFF="off", HEATING="heating", IDLE="idle")
    entity_category = SimpleNamespace(DIAGNOSTIC="diagnostic")
    package = "_nr40d_test_integration"
    fake = {
        package: module(package, __path__=[str(
            Path(__file__).resolve().parents[1] / "custom_components" / "navien_nr40d"
        )]),
        "homeassistant": module("homeassistant", __path__=[]),
        "homeassistant.core": module("homeassistant.core", HomeAssistant=object, callback=lambda f: f),
        "homeassistant.config_entries": module("homeassistant.config_entries", ConfigEntry=object),
        "homeassistant.const": module(
            "homeassistant.const", CONF_HOST="host", CONF_NAME="name", ATTR_TEMPERATURE="temperature",
            PRECISION_HALVES=0.5, UnitOfTemperature=SimpleNamespace(CELSIUS="°C"),
        ),
        "homeassistant.exceptions": module(
            "homeassistant.exceptions", HomeAssistantError=HomeAssistantError,
            ServiceValidationError=ServiceValidationError,
        ),
        "homeassistant.helpers": module("homeassistant.helpers", __path__=[]),
        "homeassistant.helpers.device_registry": module(
            "homeassistant.helpers.device_registry", CONNECTION_NETWORK_MAC="mac", DeviceInfo=dict,
            async_get=lambda hass: getattr(hass, "device_registry", SimpleNamespace(async_get_device=lambda **_: None)),
        ),
        "homeassistant.helpers.update_coordinator": module(
            "homeassistant.helpers.update_coordinator",
            DataUpdateCoordinator=DataUpdateCoordinator, CoordinatorEntity=CoordinatorEntity,
        ),
        "homeassistant.helpers.entity_platform": module("homeassistant.helpers.entity_platform", AddEntitiesCallback=object),
        "homeassistant.helpers.entity": module("homeassistant.helpers.entity", EntityCategory=entity_category),
        "homeassistant.components": module("homeassistant.components", __path__=[]),
        "homeassistant.components.select": module("homeassistant.components.select", SelectEntity=object),
        "homeassistant.components.number": module(
            "homeassistant.components.number", NumberEntity=object, NumberMode=SimpleNamespace(SLIDER="slider"),
        ),
        "homeassistant.components.climate": module(
            "homeassistant.components.climate", ClimateEntity=object,
            PRESET_AWAY="away", PRESET_NONE="none", HVACMode=modes, HVACAction=actions,
            ClimateEntityFeature=SimpleNamespace(TARGET_TEMPERATURE=1, PRESET_MODE=2, TURN_ON=4, TURN_OFF=8),
        ),
        "homeassistant.components.binary_sensor": module(
            "homeassistant.components.binary_sensor", BinarySensorEntity=object,
            BinarySensorDeviceClass=SimpleNamespace(CONNECTIVITY="connectivity"),
        ),
        "homeassistant.components.switch": module("homeassistant.components.switch", SwitchEntity=object),
        "homeassistant.components.sensor": module(
            "homeassistant.components.sensor", SensorEntity=object,
            SensorDeviceClass=SimpleNamespace(TEMPERATURE="temperature", ENUM="enum"),
            SensorStateClass=SimpleNamespace(MEASUREMENT="measurement"),
        ),
    }
    with patch.dict(sys.modules, fake):
        return SimpleNamespace(**{
            name: importlib.import_module(f"{package}.{name}")
            for name in (
                "const", "protocol", "protocol_11001", "coordinator", "climate",
                "binary_sensor", "entity", "number", "select", "sensor", "switch",
            )
        })
