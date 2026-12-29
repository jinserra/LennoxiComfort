"""Tests for the climate entities and the coordinator ."""

import asyncio
from datetime import timedelta

import copy
import pytest

from homeassistant.components.climate import ATTR_TARGET_TEMP_HIGH, ATTR_TARGET_TEMP_LOW
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from custom_components.myicomfort.api import LENNOX_SERVICE_URL
from custom_components.myicomfort.const import DOMAIN

from .conftest import load_fixture_json

BASE = LENNOX_SERVICE_URL
YAML = {
    "climate": [
        {"platform": "myicomfort", "username": "user@example.com", "password": "pw",
         "name": "Downstairs", "system": 1, "zone": 0, "cloud_svc": "lennox"},
        {"platform": "myicomfort", "username": "user@example.com", "password": "pw",
         "name": "Upstairs", "system": 0, "zone": 0, "cloud_svc": "lennox"},
    ]
}


# Program number -> heat, cool, fan, for the programs in the fixtures.
PROGRAMS = {1: (66.0, 85.0, 0), 2: (50.0, 71.0, 2), 3: (55.0, 88.0, 0)}


# The limits a real thermostat reported, in degrees F.
LIMITS = {
    "Heat_Set_Point_Low_Limit": 40.0, "Heat_Set_Point_High_Limit": 73.0,
    "Cool_Set_Point_Low_Limit": 69.0, "Cool_Set_Point_High_Limit": 99.0,
    "Heat_Cool_Dead_Band": 5.0, "ReturnStatus": "SUCCESS",
}


def _mock_cloud(aioclient_mock, s1=None, s2=None):
    aioclient_mock.get(f"{BASE}GetSystemsInfo?UserId=user%40example.com",
                       json=load_fixture_json("get_systems_info.json"))
    aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000001&TempUnit=0",
                       json=s1 or load_fixture_json("get_tstat_info_list_system1.json"))
    aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000002&TempUnit=0",
                       json=s2 or load_fixture_json("get_tstat_info_list_system2.json"))
    for sn in ("TEST000001", "TEST000002"):
        aioclient_mock.get(f"{BASE}GetGatewayInfo?gatewaysn={sn}&TempUnit=0", json=LIMITS)
        for number, (heat, cool, fan) in PROGRAMS.items():
            aioclient_mock.get(
                f"{BASE}GetProgramInfo?gatewaysn={sn}&ScheduleNum={number}&TempUnit=0",
                json={"GatewaySN": sn, "ScheduleNum": number, "Heat_Set_Point": heat,
                      "Cool_Set_Point": cool, "Fan_Mode": fan, "ReturnStatus": "SUCCESS"})
    aioclient_mock.put(f"{BASE}SetProgramInfoNew", json={"ReturnStatus": "1"})
    aioclient_mock.put(f"{BASE}SetTStatInfo", json={})
    aioclient_mock.put(f"{BASE}SetAwayModeNew?gatewaysn=TEST000001&awaymode=1", json={})
    aioclient_mock.put(f"{BASE}SetAwayModeNew?gatewaysn=TEST000001&awaymode=0", json={})


ENTRY_DATA = {
    "username": "user@example.com",
    "password": "pw",
    "cloud_svc": "lennox",
    "zone_names": {"TEST000001z0": "Upstairs", "TEST000002z0": "Downstairs"},
}


async def _setup(hass, aioclient_mock, options=None, **kw):
    hass.config.units = US_CUSTOMARY_SYSTEM  # the thermostats and the real HA use degrees F
    _mock_cloud(aioclient_mock, **kw)
    entry = MockConfigEntry(
        domain=DOMAIN, data=ENTRY_DATA, options=options or {},
        unique_id="lennox:user@example.com",
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _puts(aioclient_mock):
    return [c for c in aioclient_mock.mock_calls if c[0] == "PUT"]


async def test_entities_created_with_original_unique_ids(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    registry = er.async_get(hass)
    # system 0 -> TEST000001 (Upstairs), system 1 -> TEST000002 (Downstairs)
    assert registry.async_get_entity_id("climate", "myicomfort", "TEST000001z0") == "climate.upstairs"
    assert registry.async_get_entity_id("climate", "myicomfort", "TEST000002z0") == "climate.downstairs"


async def test_state_matches_cloud_values(hass, aioclient_mock):
    s1 = load_fixture_json("get_tstat_info_list_system1.json")
    z = s1["tStatInfo"][0]
    await _setup(hass, aioclient_mock)
    state = hass.states.get("climate.upstairs")
    assert state.state == "heat_cool"
    assert state.attributes["current_temperature"] == float(z["Indoor_Temp"])
    assert state.attributes[ATTR_TARGET_TEMP_LOW] == float(z["Heat_Set_Point"])
    assert state.attributes[ATTR_TARGET_TEMP_HIGH] == float(z["Cool_Set_Point"])
    assert state.attributes["current_humidity"] == float(z["Indoor_Humidity"])
    assert state.attributes["hvac_action"] == "idle"  # System_Status 0 in the fixture
    assert state.attributes["system_waiting"] is False
    assert hass.states.get("climate.downstairs").attributes["fan_mode"] == "Circulate"


@pytest.mark.parametrize(
    ("system_status", "action", "waiting"),
    [(0, "idle", False), (1, "heating", False), (2, "cooling", False), (3, "idle", True)],
)
async def test_hvac_action_for_each_system_status(
    hass, aioclient_mock, system_status, action, waiting
):
    s1 = copy.deepcopy(load_fixture_json("get_tstat_info_list_system1.json"))
    s1["tStatInfo"][0]["System_Status"] = system_status
    await _setup(hass, aioclient_mock, s1=s1)
    attrs = hass.states.get("climate.upstairs").attributes
    assert attrs["hvac_action"] == action
    assert attrs["system_waiting"] is waiting


async def test_one_status_request_per_system(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    status_calls = [c for c in aioclient_mock.mock_calls if "GetTStatInfoList" in str(c[1])]
    assert len(status_calls) == 2


async def test_set_temperature_range_writes_full_payload(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    await hass.services.async_call(
        "climate", "set_temperature",
        {"entity_id": "climate.upstairs", ATTR_TARGET_TEMP_LOW: 66, ATTR_TARGET_TEMP_HIGH: 87},
        blocking=True)
    (method, url, data, headers), = _puts(aioclient_mock)
    assert data == {"Cool_Set_Point": 87.0, "Heat_Set_Point": 66.0, "Fan_Mode": 0,
                    "Operation_Mode": 3, "Pref_Temp_Units": 0, "Zone_Number": 0,
                    "GatewaySN": "TEST000001"}
    state = hass.states.get("climate.upstairs")  # optimistic update is visible at once
    assert state.attributes[ATTR_TARGET_TEMP_LOW] == 66.0
    assert state.attributes[ATTR_TARGET_TEMP_HIGH] == 87.0


async def test_set_fan_mode(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    await hass.services.async_call(
        "climate", "set_fan_mode", {"entity_id": "climate.upstairs", "fan_mode": "Circulate"},
        blocking=True)
    (_, _, data, _), = _puts(aioclient_mock)
    assert data["Fan_Mode"] == 2
    assert hass.states.get("climate.upstairs").attributes["fan_mode"] == "Circulate"


async def test_set_hvac_mode(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": "climate.upstairs", "hvac_mode": "cool"},
        blocking=True)
    (_, _, data, _), = _puts(aioclient_mock)
    assert data["Operation_Mode"] == 2
    assert hass.states.get("climate.upstairs").state == "cool"


async def test_away_mode_blocks_setpoint_changes(hass, aioclient_mock):
    s1 = copy.deepcopy(load_fixture_json("get_tstat_info_list_system1.json"))
    s1["tStatInfo"][0]["Away_Mode"] = 1
    await _setup(hass, aioclient_mock, s1=s1)
    assert hass.states.get("climate.upstairs").attributes["preset_mode"] == "away"
    await hass.services.async_call(
        "climate", "set_temperature",
        {"entity_id": "climate.upstairs", ATTR_TARGET_TEMP_LOW: 60, ATTR_TARGET_TEMP_HIGH: 90},
        blocking=True)
    assert _puts(aioclient_mock) == []


async def test_set_preset_away_calls_away_endpoint(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    await hass.services.async_call(
        "climate", "set_preset_mode", {"entity_id": "climate.upstairs", "preset_mode": "away"},
        blocking=True)
    (_, url, _, _), = _puts(aioclient_mock)
    assert url.path.endswith("SetAwayModeNew") and url.query["awaymode"] == "1"
    assert hass.states.get("climate.upstairs").attributes["preset_mode"] == "away"


async def test_unavailable_on_cloud_failure_then_recovers(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000002&TempUnit=0",
                       json=load_fixture_json("get_tstat_info_list_system2.json"))
    aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000001&TempUnit=0", status=503)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert hass.states.get("climate.upstairs").state == STATE_UNAVAILABLE
    assert hass.states.get("climate.downstairs").state != STATE_UNAVAILABLE  # independent systems

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000002&TempUnit=0",
                       json=load_fixture_json("get_tstat_info_list_system2.json"))
    aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000001&TempUnit=0",
                       json=load_fixture_json("get_tstat_info_list_system1.json"))
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=130))
    await hass.async_block_till_done()
    assert hass.states.get("climate.upstairs").state == "heat_cool"


async def test_bad_credentials_create_no_entities(hass, aioclient_mock):
    aioclient_mock.get(f"{BASE}GetSystemsInfo?UserId=user%40example.com", status=401)
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, unique_id="lennox:user@example.com")
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert any(hass.config_entries.flow.async_progress_by_handler(DOMAIN))  # reauth started
    assert hass.states.get("climate.upstairs") is None


async def test_diagnostic_attributes(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    attrs = hass.states.get("climate.upstairs").attributes
    assert attrs["connection_status"] == "GOOD"
    assert attrs["schedule_name"] == "Winter"
    assert attrs["program_schedule_selection"] == 1
    assert attrs["program_schedule_mode"] == "1"
    assert attrs["last_reported"].startswith("2023-11-15T")  # fixture stamp, shifted to UTC


async def test_connection_status_changes_are_logged_once(hass, aioclient_mock, caplog):
    await _setup(hass, aioclient_mock)
    caplog.clear()
    offline = copy.deepcopy(load_fixture_json("get_tstat_info_list_system1.json"))
    offline["tStatInfo"][0]["ConnectionStatus"] = "OFFLINE"

    async def poll(payload, seconds):
        aioclient_mock.clear_requests()
        aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000002&TempUnit=0",
                           json=load_fixture_json("get_tstat_info_list_system2.json"))
        aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000001&TempUnit=0", json=payload)
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
        await hass.async_block_till_done()

    await poll(offline, 61)
    await poll(offline, 130)  # still offline: no repeat warning
    warnings = [r for r in caplog.records if "reports connection status OFFLINE" in r.getMessage()]
    assert len(warnings) == 1
    assert hass.states.get("climate.upstairs").attributes["connection_status"] == "OFFLINE"

    await poll(load_fixture_json("get_tstat_info_list_system1.json"), 200)
    assert any("connection status is back to GOOD" in r.getMessage() for r in caplog.records)


async def test_sustained_bad_connection_makes_entity_unavailable(hass, aioclient_mock):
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

    await poll(bad, 61)  # one BAD poll: still available
    assert hass.states.get("climate.upstairs").state != STATE_UNAVAILABLE
    await poll(bad, 130)  # second consecutive BAD poll: unavailable
    assert hass.states.get("climate.upstairs").state == STATE_UNAVAILABLE
    assert hass.states.get("climate.downstairs").state != STATE_UNAVAILABLE

    await poll(load_fixture_json("get_tstat_info_list_system1.json"), 200)  # recovers
    assert hass.states.get("climate.upstairs").state == "heat_cool"
    assert hass.states.get("climate.upstairs").attributes["connection_status"] == "GOOD"


async def test_single_bad_poll_does_not_stick(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    bad = copy.deepcopy(load_fixture_json("get_tstat_info_list_system1.json"))
    bad["tStatInfo"][0]["ConnectionStatus"] = "BAD"
    good = load_fixture_json("get_tstat_info_list_system1.json")

    async def poll(payload, seconds):
        aioclient_mock.clear_requests()
        aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000002&TempUnit=0",
                           json=load_fixture_json("get_tstat_info_list_system2.json"))
        aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000001&TempUnit=0", json=payload)
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
        await hass.async_block_till_done()

    for payload, secs in ((bad, 61), (good, 130), (bad, 200), (good, 270)):
        await poll(payload, secs)
        assert hass.states.get("climate.upstairs").state != STATE_UNAVAILABLE


async def _poll(hass, aioclient_mock, s1, seconds):
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000002&TempUnit=0",
                       json=load_fixture_json("get_tstat_info_list_system2.json"))
    aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000001&TempUnit=0", json=s1)
    aioclient_mock.put(f"{BASE}SetTStatInfo", json={})
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


async def test_stale_poll_does_not_undo_a_write(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    old = load_fixture_json("get_tstat_info_list_system1.json")
    await hass.services.async_call(
        "climate", "set_temperature",
        {"entity_id": "climate.upstairs", ATTR_TARGET_TEMP_LOW: 70, ATTR_TARGET_TEMP_HIGH: 80},
        blocking=True)
    # A poll arrives before the cloud has applied the write: it still shows old values.
    await _poll(hass, aioclient_mock, old, 61)
    attrs = hass.states.get("climate.upstairs").attributes
    assert (attrs[ATTR_TARGET_TEMP_LOW], attrs[ATTR_TARGET_TEMP_HIGH]) == (70, 80)

    # A following write (fan) must carry the new set points, not the stale ones.
    await hass.services.async_call(
        "climate", "set_fan_mode", {"entity_id": "climate.upstairs", "fan_mode": "on"},
        blocking=True)
    body = _puts(aioclient_mock)[-1][2]
    assert (body["Heat_Set_Point"], body["Cool_Set_Point"]) == (70, 80)


async def test_pending_value_dropped_once_cloud_confirms(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    await hass.services.async_call(
        "climate", "set_temperature",
        {"entity_id": "climate.upstairs", ATTR_TARGET_TEMP_LOW: 70, ATTR_TARGET_TEMP_HIGH: 80},
        blocking=True)
    confirmed = copy.deepcopy(load_fixture_json("get_tstat_info_list_system1.json"))
    confirmed["tStatInfo"][0]["Heat_Set_Point"] = 70
    confirmed["tStatInfo"][0]["Cool_Set_Point"] = 80
    await _poll(hass, aioclient_mock, confirmed, 61)
    # Someone changes the set point on the thermostat itself: the cloud value wins.
    changed = copy.deepcopy(confirmed)
    changed["tStatInfo"][0]["Heat_Set_Point"] = 66
    await _poll(hass, aioclient_mock, changed, 130)
    assert hass.states.get("climate.upstairs").attributes[ATTR_TARGET_TEMP_LOW] == 66


async def test_pending_value_expires(hass, aioclient_mock, monkeypatch):
    from custom_components.myicomfort import coordinator as coord

    clock = [1000.0]
    monkeypatch.setattr(coord, "_now", lambda: clock[0])
    await _setup(hass, aioclient_mock)
    old = load_fixture_json("get_tstat_info_list_system1.json")
    await hass.services.async_call(
        "climate", "set_temperature",
        {"entity_id": "climate.upstairs", ATTR_TARGET_TEMP_LOW: 70, ATTR_TARGET_TEMP_HIGH: 80},
        blocking=True)
    clock[0] += coord.PENDING_TIMEOUT + 1  # the cloud never applied it
    await _poll(hass, aioclient_mock, old, 61)
    attrs = hass.states.get("climate.upstairs").attributes
    assert attrs[ATTR_TARGET_TEMP_LOW] != 70


async def test_away_mode_applies_to_every_zone_of_the_system(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    coordinator = hass.data["climate"].get_entity("climate.upstairs").coordinator
    coordinator.apply_changes(coordinator.data, away_mode=1)
    assert all(z.away_mode == 1 for z in coordinator.data.values())


async def test_unknown_cloud_values_give_unknown_not_errors(hass, aioclient_mock):
    s1 = copy.deepcopy(load_fixture_json("get_tstat_info_list_system1.json"))
    s1["tStatInfo"][0]["Operation_Mode"] = 9
    s1["tStatInfo"][0]["System_Status"] = 9
    s1["tStatInfo"][0]["Fan_Mode"] = 9
    await _setup(hass, aioclient_mock, s1=s1)
    state = hass.states.get("climate.upstairs")
    assert state.state == "unknown"
    assert state.attributes.get("hvac_action") is None


async def _poll_status(hass, aioclient_mock, seconds, status=200):
    """Poll once, with system 1 answering with the given HTTP status."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000002&TempUnit=0",
                       json=load_fixture_json("get_tstat_info_list_system2.json"))
    aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000001&TempUnit=0", status=status,
                       json=load_fixture_json("get_tstat_info_list_system1.json"))
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


async def test_brief_login_rejections_recover_without_reauth(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    # Two rejections, a success, two more: never three in a row.
    for seconds, status in ((61, 401), (130, 401), (200, 200), (270, 401), (340, 401), (410, 200)):
        await _poll_status(hass, aioclient_mock, seconds, status)
        expected = "heat_cool" if status == 200 else STATE_UNAVAILABLE
        assert hass.states.get("climate.upstairs").state == expected
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_repeated_login_rejections_ask_for_password(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    for seconds in (61, 130):
        await _poll_status(hass, aioclient_mock, seconds, 401)
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    await _poll_status(hass, aioclient_mock, 200, 401)
    assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 1


async def _set_fan(hass, fan_mode):
    await hass.services.async_call(
        "climate", "set_fan_mode", {"entity_id": "climate.upstairs", "fan_mode": fan_mode},
        blocking=True)


async def test_fan_write_does_not_hide_a_later_thermostat_change(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    await _set_fan(hass, "Circulate")
    changed = copy.deepcopy(load_fixture_json("get_tstat_info_list_system1.json"))
    changed["tStatInfo"][0].update(Fan_Mode=2, Heat_Set_Point=72)
    await _poll(hass, aioclient_mock, changed, 61)
    assert hass.states.get("climate.upstairs").attributes[ATTR_TARGET_TEMP_LOW] == 72


async def test_write_keeps_a_thermostat_change_made_since_the_last_poll(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    changed = copy.deepcopy(load_fixture_json("get_tstat_info_list_system1.json"))
    changed["tStatInfo"][0]["Heat_Set_Point"] = 72
    aioclient_mock.clear_requests()
    _mock_cloud(aioclient_mock, s1=changed)  # no poll happens before the write
    await _set_fan(hass, "Circulate")
    (_, _, data, _), = _puts(aioclient_mock)
    assert (data["Heat_Set_Point"], data["Fan_Mode"]) == (72, 2)
    assert hass.states.get("climate.upstairs").attributes[ATTR_TARGET_TEMP_LOW] == 72


async def test_nothing_is_written_when_current_settings_cannot_be_read(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000001&TempUnit=0", status=503)
    aioclient_mock.put(f"{BASE}SetTStatInfo", json={})
    with pytest.raises(HomeAssistantError):
        await _set_fan(hass, "Circulate")
    assert _puts(aioclient_mock) == []


async def test_simultaneous_writes_do_not_undo_each_other(hass, aioclient_mock, monkeypatch):
    await _setup(hass, aioclient_mock)
    entity = hass.data["climate"].get_entity("climate.upstairs")
    sent = []

    async def slow_write(*_args, **values):
        await asyncio.sleep(0.01)
        sent.append(values)

    monkeypatch.setattr(entity.coordinator.client, "async_set_tstat", slow_write)
    await asyncio.gather(
        entity.async_set_temperature(**{ATTR_TARGET_TEMP_LOW: 70, ATTR_TARGET_TEMP_HIGH: 80}),
        entity.async_set_fan_mode("Circulate"),
    )
    last = sent[-1]
    assert (last["heat_set_point"], last["cool_set_point"], last["fan_mode"]) == (70, 80, 2)


@pytest.mark.parametrize(
    ("service", "data", "endpoint"),
    [
        ("set_fan_mode", {"fan_mode": "Circulate"}, "SetTStatInfo"),
        ("set_preset_mode", {"preset_mode": "away"}, "SetAwayModeNew?gatewaysn=TEST000001&awaymode=1"),
    ],
)
async def test_failed_write_is_reported_and_not_shown_as_done(
    hass, aioclient_mock, service, data, endpoint
):
    await _setup(hass, aioclient_mock)
    before = hass.states.get("climate.upstairs").attributes
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000001&TempUnit=0",
                       json=load_fixture_json("get_tstat_info_list_system1.json"))
    aioclient_mock.put(f"{BASE}{endpoint}", status=503)
    with pytest.raises(HomeAssistantError, match="HTTP 503"):
        await hass.services.async_call(
            "climate", service, {"entity_id": "climate.upstairs", **data}, blocking=True)
    after = hass.states.get("climate.upstairs").attributes
    assert (after["fan_mode"], after["preset_mode"]) == (before["fan_mode"], before["preset_mode"])
