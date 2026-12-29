"""Tests for using the thermostat's own temperature limits."""

from datetime import timedelta

import pytest

from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from pytest_homeassistant.common import async_fire_time_changed

from custom_components.myicomfort.api import LENNOX_SERVICE_URL
from custom_components.myicomfort.const import PROGRAM_SCAN_INTERVAL

from .test_climate import _mock_cloud, _poll, _puts, _setup
from .test_programs import CLIMATE, _zone

BASE = LENNOX_SERVICE_URL
HEAT, COOL, HEAT_COOL, OFF = 1, 2, 3, 0


async def _ready(hass, aioclient_mock, mode=HEAT_COOL, options=None):
    await _setup(hass, aioclient_mock, options=options, s1=_zone(Operation_Mode=mode))
    await hass.async_block_till_done(wait_background_tasks=True)


def _range(hass):
    attrs = hass.states.get(CLIMATE).attributes
    return attrs["min_temp"], attrs["max_temp"]


async def _set(hass, **temps):
    await hass.services.async_call(
        "climate", "set_temperature", {"entity_id": CLIMATE, **temps}, blocking=True)


@pytest.mark.parametrize(
    ("mode", "expected"),
    [(HEAT, (40, 73)), (4, (40, 73)), (COOL, (69, 90)), (HEAT_COOL, (40, 90)), (OFF, (40, 90))],
)
async def test_dial_range_follows_the_thermostat_and_mode(hass, aioclient_mock, mode, expected):
    await _ready(hass, aioclient_mock, mode)
    assert _range(hass) == expected


async def test_dial_range_changes_with_the_mode(hass, aioclient_mock):
    await _ready(hass, aioclient_mock)
    await _poll(hass, aioclient_mock, _zone(Operation_Mode=HEAT), 61)
    assert _range(hass) == (40, 73)


@pytest.mark.parametrize(("mode", "expected"), [(HEAT_COOL, (40, 90)), (HEAT, (40, 73))])
async def test_thermostat_limits_override_configured_ones(hass, aioclient_mock, mode, expected):
    await _ready(hass, aioclient_mock, mode, {"min_temp": 50, "max_temp": 85})
    assert _range(hass) == expected


async def test_separate_limits_are_attributes(hass, aioclient_mock):
    await _ready(hass, aioclient_mock)
    attrs = hass.states.get(CLIMATE).attributes
    assert [attrs[k] for k in ("heat_min", "heat_max", "cool_min", "cool_max")] == [40, 73, 69, 99]


@pytest.mark.parametrize(
    ("low", "high", "reason"),
    [(74, 85, "heat to 74"), (60, 68, "cool to 68"), (70, 74, "less than 5 apart")],
)
async def test_out_of_range_change_is_refused(hass, aioclient_mock, low, high, reason):
    await _ready(hass, aioclient_mock)
    with pytest.raises(HomeAssistantError, match=reason):
        await _set(hass, target_temp_low=low, target_temp_high=high)
    assert _puts(aioclient_mock) == []


async def test_single_mode_ignores_the_other_set_point(hass, aioclient_mock):
    # Heat 72 is fine in heat mode, whatever the unused cool point is.
    zone = _zone(Operation_Mode=HEAT, Cool_Set_Point=74.0)
    await _setup(hass, aioclient_mock, s1=zone)
    await hass.async_block_till_done(wait_background_tasks=True)
    await _set(hass, temperature=72)
    assert _puts(aioclient_mock)[0][2]["Heat_Set_Point"] == 72


async def test_configured_limits_are_used_until_the_thermostat_gives_its_own(hass, aioclient_mock):
    for sn in ("TEST000001", "TEST000002"):
        aioclient_mock.get(f"{BASE}GetGatewayInfo?gatewaysn={sn}&TempUnit=0", status=503)
    await _ready(hass, aioclient_mock, options={"min_temp": 50, "max_temp": 85})
    assert _range(hass) == (50, 85)
    assert hass.states.get(CLIMATE).attributes["heat_min"] is None
    await _set(hass, target_temp_low=66, target_temp_high=80)  # still works
    assert len(_puts(aioclient_mock)) == 1

    aioclient_mock.clear_requests()
    _mock_cloud(aioclient_mock)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=PROGRAM_SCAN_INTERVAL + 60))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert _range(hass) == (40, 90)


async def test_thermostat_limits_are_kept_when_a_later_read_fails(hass, aioclient_mock):
    await _ready(hass, aioclient_mock, options={"min_temp": 50, "max_temp": 85})
    aioclient_mock.clear_requests()
    for sn in ("TEST000001", "TEST000002"):
        aioclient_mock.get(f"{BASE}GetGatewayInfo?gatewaysn={sn}&TempUnit=0", status=503)
    _mock_cloud(aioclient_mock)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=PROGRAM_SCAN_INTERVAL + 60))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert any("GetGatewayInfo" in str(c[1]) for c in aioclient_mock.mock_calls)
    assert _range(hass) == (40, 90)
