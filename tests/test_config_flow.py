"""Tests for the config flow, YAML import, options, reauth and diagnostics."""

import copy

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from pytest_homeassistant.common import MockConfigEntry

from custom_components.myicomfort.api import LENNOX_SERVICE_URL
from custom_components.myicomfort.const import DOMAIN
from custom_components.myicomfort.diagnostics import async_get_config_entry_diagnostics

from .conftest import load_fixture_json
from .test_climate import ENTRY_DATA, YAML, _mock_cloud, _setup

BASE = LENNOX_SERVICE_URL
USER = {"username": "user@example.com", "password": "pw", "cloud_svc": "lennox"}


def _no_thermostat_limits(aioclient_mock):
    """Keep the configured limits in use: the thermostat's own would replace them."""
    for sn in ("TEST000001", "TEST000002"):
        aioclient_mock.get(f"{BASE}GetGatewayInfo?gatewaysn={sn}&TempUnit=0", status=503)


async def _start_user_flow(hass):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def test_user_flow_creates_entry_with_every_zone(hass, aioclient_mock):
    hass.config.units = US_CUSTOMARY_SYSTEM
    _mock_cloud(aioclient_mock)
    result = await _start_user_flow(hass)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Lennox iComfort"  # not the account email
    await hass.async_block_till_done()
    # No YAML names: entities are named from the cloud (system name + zone).
    assert hass.states.get("climate.system_1") is not None
    assert hass.states.get("climate.system_2") is not None


async def test_user_flow_invalid_auth_then_success(hass, aioclient_mock):
    aioclient_mock.get(f"{BASE}GetSystemsInfo?UserId=user%40example.com", status=401)
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    aioclient_mock.clear_requests()
    _mock_cloud(aioclient_mock)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_cannot_connect(hass, aioclient_mock):
    aioclient_mock.get(f"{BASE}GetSystemsInfo?UserId=user%40example.com", status=503)
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["errors"] == {"base": "cannot_connect"}


async def test_user_flow_rejects_duplicate_account(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER, "username": "User@Example.com"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_yaml_import_merges_zones_and_keeps_entity_ids(hass, aioclient_mock):
    hass.config.units = US_CUSTOMARY_SYSTEM
    _mock_cloud(aioclient_mock)
    # Entities created by the old YAML platform already exist in the registry.
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "climate", DOMAIN, "TEST000001z0", suggested_object_id="upstairs"
    )
    registry.async_get_or_create(
        "climate", DOMAIN, "TEST000002z0", suggested_object_id="downstairs"
    )

    assert await async_setup_component(hass, "climate", YAML)
    await hass.async_block_till_done()

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data["zone_names"] == {
        "TEST000001z0": "Upstairs",
        "TEST000002z0": "Downstairs",
    }
    assert entries[0].title == "Lennox iComfort"  # not the account email
    assert entries[0].state is ConfigEntryState.LOADED
    assert hass.states.get("climate.upstairs").attributes["friendly_name"] == "Upstairs"
    assert hass.states.get("climate.downstairs").attributes["friendly_name"] == "Downstairs"
    assert registry.async_get("climate.upstairs").config_entry_id == entries[0].entry_id
    assert ir.async_get(hass).async_get_issue(DOMAIN, "deprecated_yaml") is not None


async def test_yaml_import_carries_temperature_limits(hass, aioclient_mock):
    _no_thermostat_limits(aioclient_mock)
    hass.config.units = US_CUSTOMARY_SYSTEM
    _mock_cloud(aioclient_mock)
    yaml = {"climate": [{**YAML["climate"][0], "min_temp": 50, "max_temp": 90}]}
    assert await async_setup_component(hass, "climate", yaml)
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.data["zone_limits"] == {"TEST000002z0": {"min_temp": 50, "max_temp": 90}}
    assert entry.options == {}
    attrs = hass.states.get("climate.downstairs").attributes
    assert (attrs["min_temp"], attrs["max_temp"]) == (50, 90)


async def test_yaml_import_keeps_limits_per_zone(hass, aioclient_mock):
    _no_thermostat_limits(aioclient_mock)
    hass.config.units = US_CUSTOMARY_SYSTEM
    _mock_cloud(aioclient_mock)
    yaml = {"climate": [
        {**YAML["climate"][0], "min_temp": 50, "max_temp": 90},
        {**YAML["climate"][1], "min_temp": 60, "max_temp": 80},
    ]}
    assert await async_setup_component(hass, "climate", yaml)
    await hass.async_block_till_done()
    down = hass.states.get("climate.downstairs").attributes
    up = hass.states.get("climate.upstairs").attributes
    assert (down["min_temp"], down["max_temp"]) == (50, 90)
    assert (up["min_temp"], up["max_temp"]) == (60, 80)


async def test_yaml_import_bad_credentials_creates_issue(hass, aioclient_mock):
    aioclient_mock.get(f"{BASE}GetSystemsInfo?UserId=user%40example.com", status=401)
    assert await async_setup_component(hass, "climate", YAML)
    await hass.async_block_till_done()
    assert not hass.config_entries.async_entries(DOMAIN)
    assert ir.async_get(hass).async_get_issue(
        DOMAIN, "deprecated_yaml_import_failed_invalid_auth"
    )


async def test_options_change_reloads_with_new_limits(hass, aioclient_mock):
    _no_thermostat_limits(aioclient_mock)
    entry = await _setup(hass, aioclient_mock)
    assert hass.states.get("climate.upstairs").attributes["max_temp"] != 80

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": 120, "min_temp": 55, "max_temp": 80}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    attrs = hass.states.get("climate.upstairs").attributes
    assert (attrs["min_temp"], attrs["max_temp"]) == (55, 80)
    assert entry.runtime_data.coordinators[0].update_interval.total_seconds() == 120


async def test_reauth_updates_password(hass, aioclient_mock):
    aioclient_mock.get(f"{BASE}GetSystemsInfo?UserId=user%40example.com", status=401)
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id="lennox:user@example.com")
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR

    aioclient_mock.clear_requests()
    _mock_cloud(aioclient_mock)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"password": "new"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["password"] == "new"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def test_disabled_zones_get_no_entity(hass, aioclient_mock):
    s1 = copy.deepcopy(load_fixture_json("get_tstat_info_list_system1.json"))
    s1["tStatInfo"][0]["Zone_Enabled"] = 0
    await _setup(hass, aioclient_mock, s1=s1)
    assert hass.states.get("climate.upstairs") is None
    assert hass.states.get("climate.downstairs") is not None


async def test_diagnostics_redact_credentials_and_serials(hass, aioclient_mock):
    entry = await _setup(hass, aioclient_mock)
    text = str(await async_get_config_entry_diagnostics(hass, entry))
    for secret in ("user@example.com", "'pw'", "TEST000001", "TEST000002", "Upstairs"):
        assert secret not in text
    assert "connection_status" in text


async def test_diagnostics_redact_imported_zone_limits(hass, aioclient_mock):
    entry = await _setup(hass, aioclient_mock)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "zone_limits": {"TEST000001z0": {"min_temp": 50}}}
    )
    await hass.async_block_till_done()
    text = str(await async_get_config_entry_diagnostics(hass, entry))
    assert "TEST000001" not in text


async def test_reimport_with_existing_entry_needs_no_cloud_login(hass, aioclient_mock):
    hass.config.units = US_CUSTOMARY_SYSTEM
    _mock_cloud(aioclient_mock)
    assert await async_setup_component(hass, "climate", YAML)
    await hass.async_block_till_done()
    # Pretend an earlier failed import left an issue behind.
    ir.async_create_issue(
        hass, DOMAIN, "deprecated_yaml_import_failed_cannot_connect",
        is_fixable=False, severity=ir.IssueSeverity.WARNING,
        translation_key="yaml_import_failed",
    )
    aioclient_mock.clear_requests()  # the cloud is "down": any request would fail
    for item in YAML["climate"]:
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_IMPORT}, data=item
        )
        assert result["reason"] == "already_configured"
    assert aioclient_mock.call_count == 0


async def test_yaml_import_failure_issue_is_cleared_after_success(hass, aioclient_mock):
    aioclient_mock.get(f"{BASE}GetSystemsInfo?UserId=user%40example.com", status=503)
    assert await async_setup_component(hass, "climate", YAML)
    await hass.async_block_till_done()
    registry = ir.async_get(hass)
    assert registry.async_get_issue(DOMAIN, "deprecated_yaml_import_failed_cannot_connect")

    aioclient_mock.clear_requests()
    _mock_cloud(aioclient_mock)
    from custom_components.myicomfort.climate import async_setup_platform
    await async_setup_platform(hass, YAML["climate"][0], lambda *_: None)
    await hass.async_block_till_done()
    assert registry.async_get_issue(DOMAIN, "deprecated_yaml_import_failed_cannot_connect") is None


async def test_yaml_import_with_unknown_system_aborts(hass, aioclient_mock):
    _mock_cloud(aioclient_mock)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_IMPORT},
        data={**YAML["climate"][0], "system": 5},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "invalid_system"
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_options_reject_min_not_below_max(hass, aioclient_mock):
    entry = await _setup(hass, aioclient_mock)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": 60, "min_temp": 90, "max_temp": 60}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "min_not_below_max"}
