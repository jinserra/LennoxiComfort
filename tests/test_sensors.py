"""Tests for the sensor and binary sensor entities."""

from datetime import timedelta
import copy

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from pytest_homeassistant.common import async_fire_time_changed

from custom_components.myicomfort.api import LENNOX_SERVICE_URL
from custom_components.myicomfort.const import DOMAIN

from .conftest import load_fixture_json
from .test_climate import _setup

BASE = LENNOX_SERVICE_URL


async def test_sensor_values(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    raw = load_fixture_json("get_tstat_info_list_system1.json")["tStatInfo"][0]
    assert float(hass.states.get("sensor.upstairs_temperature").state) == raw["Indoor_Temp"]
    assert hass.states.get("sensor.upstairs_temperature").attributes["unit_of_measurement"] == "°F"
    assert float(hass.states.get("sensor.upstairs_humidity").state) == raw["Indoor_Humidity"]
    assert hass.states.get("sensor.upstairs_system_status").state in (
        "idle", "heating", "cooling", "waiting")
    assert hass.states.get("binary_sensor.upstairs_connected").state == "on"


async def test_diagnostic_sensors_disabled_by_default(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    registry = er.async_get(hass)
    for key in ("last_reported", "schedule"):
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"TEST000001z0_{key}")
        assert entity_id is not None
        assert registry.async_get(entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION
        assert hass.states.get(entity_id) is None
    for key, domain in (("temperature", "sensor"), ("humidity", "sensor"),
                        ("system_status", "sensor"), ("connected", "binary_sensor")):
        entity_id = registry.async_get_entity_id(domain, DOMAIN, f"TEST000001z0_{key}")
        assert registry.async_get(entity_id).disabled_by is None


async def test_entities_share_one_device_per_zone(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    registry = er.async_get(hass)
    climate = registry.async_get("climate.upstairs")
    sensor = registry.async_get("sensor.upstairs_humidity")
    assert climate.device_id == sensor.device_id
    device = dr.async_get(hass).async_get(climate.device_id)
    assert device.name == "Upstairs"
    assert (DOMAIN, "TEST000001z0") in device.identifiers


async def test_connected_sensor_follows_cloud_while_others_go_unavailable(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    bad = copy.deepcopy(load_fixture_json("get_tstat_info_list_system1.json"))
    bad["tStatInfo"][0]["ConnectionStatus"] = "BAD"

    async def poll(payload, seconds):
        aioclient_mock.clear_requests()
        aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000002&TempUnit=0",
                           json=load_fixture_json("get_tstat_info_list_system2.json"))
        aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000001&TempUnit=0", json=payload)
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
        await hass.async_block_till_done()

    await poll(bad, 61)  # first BAD poll: connected sensor off immediately, others still available
    assert hass.states.get("binary_sensor.upstairs_connected").state == "off"
    assert hass.states.get("sensor.upstairs_humidity").state != STATE_UNAVAILABLE
    await poll(bad, 130)  # second: grace period over
    assert hass.states.get("binary_sensor.upstairs_connected").state == "off"
    assert hass.states.get("sensor.upstairs_humidity").state == STATE_UNAVAILABLE
    await poll(load_fixture_json("get_tstat_info_list_system1.json"), 200)
    assert hass.states.get("binary_sensor.upstairs_connected").state == "on"
    assert hass.states.get("sensor.upstairs_humidity").state != STATE_UNAVAILABLE
