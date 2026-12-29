"""Tests for running programs through presets and the program selector."""

import copy

import pytest

from homeassistant.exceptions import HomeAssistantError

from custom_components.myicomfort.api import LENNOX_SERVICE_URL

from .conftest import load_fixture_json
from .test_climate import LIMITS, _mock_cloud, _poll, _puts, _setup

BASE = LENNOX_SERVICE_URL
CLIMATE = "climate.upstairs"
SELECT = "select.upstairs_program"


def _zone(**changes):
    payload = copy.deepcopy(load_fixture_json("get_tstat_info_list_system1.json"))
    payload["tStatInfo"][0].update(changes)
    return payload


async def _preset(hass, name):
    await hass.services.async_call(
        "climate", "set_preset_mode", {"entity_id": CLIMATE, "preset_mode": name}, blocking=True)


async def _select(hass, option):
    await hass.services.async_call(
        "select", "select_option", {"entity_id": SELECT, "option": option}, blocking=True)


def _names(aioclient_mock):
    return [c[1].path.rsplit("/", 1)[-1] for c in _puts(aioclient_mock)]


async def test_programs_are_offered_and_running_one_is_shown(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    attrs = hass.states.get(CLIMATE).attributes
    assert attrs["preset_modes"] == ["none", "away", "Winter", "Summer", "Away Mode"]
    assert attrs["preset_mode"] == "Winter"
    state = hass.states.get(SELECT)
    assert state.attributes["options"] == ["manual", "Winter", "Summer", "Away Mode"]
    assert state.state == "Winter"


@pytest.mark.parametrize(
    ("changes", "preset", "option"),
    [
        ({"Program_Schedule_Mode": "0"}, "none", "manual"),
        ({"Away_Mode": 1}, "away", "Winter"),
        ({"Program_Schedule_Selection": 9}, None, "unknown"),
        ({"Program_Schedule_Mode": None}, None, "unknown"),
    ],
)
async def test_shown_state(hass, aioclient_mock, changes, preset, option):
    await _setup(hass, aioclient_mock, s1=_zone(**changes))
    assert hass.states.get(CLIMATE).attributes["preset_mode"] == preset
    assert hass.states.get(SELECT).state == option


@pytest.mark.parametrize("choose", [_preset, _select])
async def test_run_program_sends_its_own_values(hass, aioclient_mock, choose):
    await _setup(hass, aioclient_mock)
    await choose(hass, "Summer")
    assert _names(aioclient_mock) == ["SetProgramInfoNew"]
    assert _puts(aioclient_mock)[0][2] == {
        "Heat_Set_Point": 50.0, "Cool_Set_Point": 71.0, "Fan_Mode": 2, "Operation_Mode": 3,
        "Pref_Temp_Units": 0, "Program_Schedule_Mode": "1", "Program_Schedule_Selection": 2,
        "Zone_Number": 0, "GatewaySN": "TEST000001"}
    attrs = hass.states.get(CLIMATE).attributes
    assert (attrs["preset_mode"], attrs["target_temp_low"], attrs["target_temp_high"],
            attrs["fan_mode"]) == ("Summer", 50, 71, "Circulate")
    assert hass.states.get(SELECT).state == "Summer"


async def test_fan_change_right_after_a_switch_keeps_the_program_values(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    await _preset(hass, "Summer")
    # The cloud still reports the old program and set points here.
    await hass.services.async_call(
        "climate", "set_fan_mode", {"entity_id": CLIMATE, "fan_mode": "on"}, blocking=True)
    body = _puts(aioclient_mock)[-1][2]
    assert (body["Heat_Set_Point"], body["Cool_Set_Point"], body["Fan_Mode"]) == (50, 71, 1)


@pytest.mark.parametrize(("choose", "manual"), [(_preset, "none"), (_select, "manual")])
async def test_manual_keeps_current_values(hass, aioclient_mock, choose, manual):
    await _setup(hass, aioclient_mock, s1=_zone(Heat_Set_Point=68.0, Fan_Mode=2))
    await choose(hass, manual)
    body = _puts(aioclient_mock)[0][2]
    assert (body["Program_Schedule_Mode"], body["Program_Schedule_Selection"]) == ("0", 1)
    assert (body["Heat_Set_Point"], body["Cool_Set_Point"], body["Fan_Mode"]) == (68, 85, 2)
    assert hass.states.get(CLIMATE).attributes["preset_mode"] == "none"
    await choose(hass, manual)  # already manual: nothing more to send
    assert len(_puts(aioclient_mock)) == 1


async def test_none_while_away_only_ends_away(hass, aioclient_mock):
    await _setup(hass, aioclient_mock, s1=_zone(Away_Mode=1))
    await _preset(hass, "none")
    assert _names(aioclient_mock) == ["SetAwayModeNew"]
    assert hass.states.get(CLIMATE).attributes["preset_mode"] == "Winter"


async def test_program_preset_ends_away_first(hass, aioclient_mock):
    await _setup(hass, aioclient_mock, s1=_zone(Away_Mode=1))
    await _preset(hass, "Summer")
    assert _names(aioclient_mock) == ["SetAwayModeNew", "SetProgramInfoNew"]
    assert _puts(aioclient_mock)[0][1].query["awaymode"] == "0"
    assert hass.states.get(CLIMATE).attributes["preset_mode"] == "Summer"


async def test_selector_refuses_while_away(hass, aioclient_mock):
    await _setup(hass, aioclient_mock, s1=_zone(Away_Mode=1))
    with pytest.raises(HomeAssistantError, match="Away mode is on"):
        await _select(hass, "Summer")
    assert _puts(aioclient_mock) == []


async def test_unreadable_program_changes_nothing(hass, aioclient_mock):
    away = _zone(Away_Mode=1)
    await _setup(hass, aioclient_mock, s1=away)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{BASE}GetTStatInfoList?gatewaysn=TEST000001&TempUnit=0", json=away)
    aioclient_mock.get(f"{BASE}GetProgramInfo?gatewaysn=TEST000001&ScheduleNum=2&TempUnit=0",
                       json={"ScheduleNum": 0, "Heat_Set_Point": 0.0, "Cool_Set_Point": 0.0,
                             "Fan_Mode": 0, "ReturnStatus": None})
    with pytest.raises(HomeAssistantError, match="Nothing was changed"):
        await _preset(hass, "Summer")
    assert _puts(aioclient_mock) == []
    assert hass.states.get(CLIMATE).attributes["preset_mode"] == "away"


@pytest.mark.parametrize("answer", [{"status": 503}, {"json": {"ReturnStatus": "FAILURE"}}])
async def test_refused_switch_is_reported(hass, aioclient_mock, answer):
    await _setup(hass, aioclient_mock)
    aioclient_mock.clear_requests()
    aioclient_mock.put(f"{BASE}SetProgramInfoNew", **answer)
    _mock_cloud(aioclient_mock)
    with pytest.raises(HomeAssistantError, match="Could not change the program"):
        await _preset(hass, "Summer")
    assert hass.states.get(SELECT).state == "Winter"


@pytest.mark.parametrize("result", ["1", 1, "SUCCESS", None])
async def test_success_replies_are_accepted(hass, aioclient_mock, result):
    """A real thermostat's switch was answered with 1, not SUCCESS as reads are."""
    await _setup(hass, aioclient_mock)
    aioclient_mock.clear_requests()
    aioclient_mock.put(f"{BASE}SetProgramInfoNew", json={"ReturnStatus": result})
    _mock_cloud(aioclient_mock)
    await _preset(hass, "Summer")
    assert hass.states.get(SELECT).state == "Summer"


async def test_switch_made_at_the_thermostat_is_shown(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    await _poll(hass, aioclient_mock, _zone(Program_Schedule_Selection=2), 61)
    assert hass.states.get(CLIMATE).attributes["preset_mode"] == "Summer"
    assert hass.states.get(SELECT).state == "Summer"


async def test_program_values_are_listed(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(SELECT).attributes["programs"] == {
        "Winter": {"heat_to": 66, "cool_to": 85, "fan_mode": "auto"},
        "Summer": {"heat_to": 50, "cool_to": 71, "fan_mode": "circulate"},
        "Away Mode": {"heat_to": 55, "cool_to": 88, "fan_mode": "auto"},
    }


async def test_thermostat_without_programs(hass, aioclient_mock):
    await _setup(hass, aioclient_mock, s1=_zone(Schedule_Name=None))
    assert hass.states.get(CLIMATE).attributes["preset_modes"] == ["none", "away"]
    assert hass.states.get(SELECT) is None


def _mock_switch(aioclient_mock, zone, program=None, limits=None):
    """Answer a switch to Summer with the given program values and limits."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        f"{BASE}GetProgramInfo?gatewaysn=TEST000001&ScheduleNum=2&TempUnit=0",
        json={"ScheduleNum": 2, "Heat_Set_Point": 50.0, "Cool_Set_Point": 71.0,
              "Fan_Mode": 2, "ReturnStatus": "SUCCESS", **(program or {})})
    aioclient_mock.get(f"{BASE}GetGatewayInfo?gatewaysn=TEST000001&TempUnit=0",
                       **(limits or {"json": LIMITS}))
    _mock_cloud(aioclient_mock, s1=zone)


@pytest.mark.parametrize(
    "program",
    [
        {"Heat_Set_Point": 0.0, "Cool_Set_Point": 0.0},
        {"Heat_Set_Point": 39.0},
        {"Heat_Set_Point": 74.0, "Cool_Set_Point": 85.0},
        {"Cool_Set_Point": 68.0},
        {"Cool_Set_Point": 100.0},
        {"Heat_Set_Point": 70.0, "Cool_Set_Point": 74.0},  # less than 5 degrees apart
        {"Heat_Set_Point": "NaN"},
        {"Fan_Mode": 7},
    ],
)
async def test_out_of_range_program_changes_nothing(hass, aioclient_mock, program):
    away = _zone(Away_Mode=1)
    await _setup(hass, aioclient_mock, s1=away)
    _mock_switch(aioclient_mock, away, program)
    with pytest.raises(HomeAssistantError, match="Nothing was changed"):
        await _preset(hass, "Summer")
    assert _puts(aioclient_mock) == []  # away mode is not ended either


@pytest.mark.parametrize(("heat", "cool"), [(40.0, 90.0), (73.0, 78.0), (64.0, 69.0)])
async def test_values_exactly_at_the_limits_are_accepted(hass, aioclient_mock, heat, cool):
    await _setup(hass, aioclient_mock)
    _mock_switch(aioclient_mock, None, {"Heat_Set_Point": heat, "Cool_Set_Point": cool})
    await _preset(hass, "Summer")
    body = _puts(aioclient_mock)[0][2]
    assert (body["Heat_Set_Point"], body["Cool_Set_Point"]) == (heat, cool)


@pytest.mark.parametrize(
    "limits",
    [
        {"status": 503},
        {"json": {**LIMITS, "ReturnStatus": None}},
        {"json": {**LIMITS, "Heat_Set_Point_Low_Limit": 0.0, "Heat_Set_Point_High_Limit": 0.0}},
        {"json": {k: v for k, v in LIMITS.items() if k != "Cool_Set_Point_High_Limit"}},
    ],
)
async def test_unusable_limits_change_nothing(hass, aioclient_mock, limits):
    await _setup(hass, aioclient_mock)
    _mock_switch(aioclient_mock, None, limits=limits)
    with pytest.raises(HomeAssistantError, match="Nothing was changed"):
        await _preset(hass, "Summer")
    assert _puts(aioclient_mock) == []


async def test_manual_with_out_of_range_values_changes_nothing(hass, aioclient_mock):
    zone = _zone(Heat_Set_Point=0.0, Cool_Set_Point=0.0)
    await _setup(hass, aioclient_mock, s1=zone)
    with pytest.raises(HomeAssistantError, match="Nothing was changed"):
        await _preset(hass, "none")
    assert _puts(aioclient_mock) == []
