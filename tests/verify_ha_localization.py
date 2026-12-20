"""Optional integration smoke test against real Home Assistant Core 2025.12.5.

Uses only a temporary HA config/registry and captured data. No TCP listeners,
Home Assistant HTTP server, device connections or production configuration.
Run separately: python -m tests.verify_ha_localization
"""

import asyncio
from datetime import timedelta
import importlib
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from homeassistant import loader
from homeassistant.config_entries import ConfigEntries
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry, entity, entity_registry, frame, translation
from homeassistant.helpers.entity_platform import EntityPlatform

from custom_components.navien_nr40d import coordinator, protocol
from custom_components.navien_nr40d.const import DOMAIN
from tests.test_domestic_protocol import capture

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN
KO = json.loads((ROOT / "translations/ko.json").read_text())


def flatten(data, prefix):
    for key, value in data.items():
        path = f"{prefix}.{key}"
        if isinstance(value, dict):
            yield from flatten(value, path)
        else:
            yield path, value


async def verify():
    with TemporaryDirectory(prefix="nr40d-ko-") as config_dir:
        hass = HomeAssistant(config_dir)
        hass.config.language = "ko"
        loader.async_setup(hass)
        frame.async_setup(hass)
        entity.async_setup(hass)
        translation.async_setup(hass)
        hass.config_entries = ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
        await entity_registry.async_load(hass)
        await device_registry.async_load(hass)
        hass.config.components.add(DOMAIN)

        integration = await loader.async_get_integration(hass, DOMAIN)
        assert not integration.is_built_in
        for category, data in KO.items():
            actual = await translation.async_get_translations(
                hass, "ko", category, {DOMAIN}
            )
            expected = dict(flatten(data, f"component.{DOMAIN}.{category}"))
            assert actual == expected, (category, set(expected) - set(actual))
        print("HA Core: all Korean translation categories loaded (config, options, entity, exceptions)")

        entry = SimpleNamespace(entry_id="localization_test", title="NR-40D", data={}, options={})
        coord = coordinator.NavienCoordinator(hass, entry)
        caps = protocol.decode_device(capture("domestic_device"))
        coord.async_set_updated_data(protocol.NavienData(
            connected=True, device=caps,
            status=protocol.decode_status(capture("domestic_hot_water_status"), caps),
        ))
        registry = entity_registry.async_get(hass)
        platforms = []
        existing = {}
        added = {}

        async def add(domain, names):
            platform_module = importlib.import_module(f"custom_components.{DOMAIN}.{domain}")
            ep = EntityPlatform(
                hass=hass, logger=logging.getLogger(__name__), domain=domain,
                platform_name=DOMAIN, platform=platform_module,
                scan_interval=timedelta(seconds=60), entity_namespace=None,
            )
            platforms.append(ep)
            await ep.platform_data.async_load_translations()
            for name in names:
                item = getattr(platform_module, name)(coord)
                key = item.translation_key
                unique_id = item.unique_id
                # Simulate the registry of an existing English-language installation.
                record = registry.async_get_or_create(
                    domain, DOMAIN, unique_id, suggested_object_id=f"existing_{key}",
                    original_name="Original name", translation_key=key,
                )
                existing[unique_id] = record.entity_id
                if key == "power":
                    registry.async_update_entity(record.entity_id, name="사용자 지정 전원 이름")
                await ep.async_add_entities([item])
                assert item.entity_id == record.entity_id
                assert item.unique_id == unique_id
                assert item.name == KO["entity"][domain][key]["name"], (domain, key, item.name)
                friendly_name = "사용자 지정 전원 이름" if key == "power" else item.name
                assert hass.states.get(item.entity_id).attributes["friendly_name"] == friendly_name
                added[key] = item

        try:
            await add("climate", ["NavienClimate"])
            await add("switch", ["NavienPowerSwitch", "NavienAwaySwitch"])
            await add("binary_sensor", ["NavienConnectedSensor", "NavienFlameSensor", "NavienOutdoorSensorPresence"])
            await add("sensor", ["NavienRoomTempSensor", "NavienModeSensor", "NavienErrorSensor"])
            await add("number", ["NavienRoomTempNumber", "NavienWaterTempNumber"])
            await add("select", ["NavienHeatingModeSelect", "NavienDhwLevelSelect"])

            for key, raw, display in [
                ("heating_mode", "hot_water_only", "온수 전용"),
                ("dhw_level", "high", "고온"),
                ("mode", "hot_water_only", "온수 전용"),
                ("error", "ok", "없음"),
            ]:
                item = added[key]
                assert hass.states.get(item.entity_id).state == raw
                assert translation.async_translate_state(
                    hass, raw, item.entity_id.split(".")[0], DOMAIN, key, item.device_class
                ) == display
            assert hass.states.get(added["boiler"].entity_id).state == "off"
            assert hass.states.get(added["flame"].entity_id).state == "unavailable"

            # Verified profile enables both selectors. No TCP writer exists, so
            # an attempted command in this isolated HA instance must fail closed.
            assert hass.states.get(added["heating_mode"].entity_id).attributes["hot_water_only_command_verified"]
            assert hass.states.get(added["dhw_level"].entity_id).attributes["command_verified"]
            for call in (coord.async_set_hot_water_only, lambda: coord.async_set_dhw_level(3)):
                try:
                    await call()
                except HomeAssistantError as err:
                    assert err.translation_key == "tcp_send_failed"
                else:
                    raise AssertionError("Offline control unexpectedly succeeded")

            # Change only the firmware version to verify the read-only fallback.
            other_firmware = bytearray(capture("domestic_device"))
            other_firmware[6] ^= 1
            unverified_caps = protocol.decode_device(other_firmware)
            coord.async_set_updated_data(protocol.NavienData(
                connected=True, device=unverified_caps,
                status=protocol.decode_status(capture("domestic_hot_water_status"), unverified_caps),
            ))
            assert not hass.states.get(added["heating_mode"].entity_id).attributes["hot_water_only_command_verified"]
            assert not hass.states.get(added["dhw_level"].entity_id).attributes["command_verified"]
            for call, key, error_type in [
                (lambda: coord.async_set_hot_water_only(), "hot_water_only_unverified", HomeAssistantError),
                (lambda: coord.async_set_dhw_level(3), "dhw_control_unverified", HomeAssistantError),
                (lambda: coord.async_set_room_temp(41), "temperature_out_of_range", ServiceValidationError),
            ]:
                try:
                    await call()
                except error_type as err:
                    assert err.translation_domain == DOMAIN
                    assert err.translation_key == key
                    translations = await translation.async_get_translations(hass, "ko", "exceptions", {DOMAIN})
                    message = translations[f"component.{DOMAIN}.exceptions.{key}.message"]
                    message = message.format(**(err.translation_placeholders or {}))
                    assert any("\uac00" <= char <= "\ud7a3" for char in message)
                else:
                    raise AssertionError(f"Expected guarded validation: {key}")
            assert coord._query_task is None

            legacy = protocol.decode_device(capture("legacy_device"))
            coord.async_set_updated_data(protocol.NavienData(
                connected=True, device=legacy,
                status=protocol.decode_status(capture("legacy_status"), legacy),
            ))
            await add("number", ["NavienDhwTempNumber"])
            assert float(hass.states.get(added["dhw_temp"].entity_id).state) == 60.0
            assert len(existing) == 14
            for unique_id, entity_id in existing.items():
                assert registry.async_get(entity_id).unique_id == unique_id
            print("HA Core: 14 Korean entities, state/option translations, original registry IDs and guarded error metadata verified")
        finally:
            for ep in platforms:
                await ep.async_reset()
            await hass.async_stop(force=True)


if __name__ == "__main__":
    asyncio.run(verify())
