"""Tests for the fixed safety limits: heat 40 to 80 F, cool 60 to 90 F."""

import pytest

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.myicomfort.api import (
    LENNOX_SERVICE_URL,
    LennoxICloudClient,
    LennoxICloudError,
)

from .test_climate import LIMITS, _puts, _setup
from .test_programs import CLIMATE, _mock_switch, _preset, _zone

BASE = LENNOX_SERVICE_URL
UNSAFE = [(39.9, 85.0), (0.0, 0.0), (80.1, 90.0), (50.0, 59.9), (66.0, 90.1),
          (float("nan"), 85.0), (66.0, float("nan"))]
# Limits that would allow far too much, as if the cloud reported them wrongly.
LOOSE = {**LIMITS, "Heat_Set_Point_Low_Limit": 1.0, "Heat_Set_Point_High_Limit": 120.0,
         "Cool_Set_Point_Low_Limit": 1.0, "Cool_Set_Point_High_Limit": 120.0}


async def _ready(hass, aioclient_mock, limits, zone=None, options=None):
    for sn in ("TEST000001", "TEST000002"):
        aioclient_mock.get(f"{BASE}GetGatewayInfo?gatewaysn={sn}&TempUnit=0", **limits)
    await _setup(hass, aioclient_mock, s1=zone, options=options)
    await hass.async_block_till_done(wait_background_tasks=True)


def _write(client, kind, heat, cool, unit=0):
    values = {"heat_set_point": heat, "cool_set_point": cool, "fan_mode": 0,
              "op_mode": 3, "temperature_units": unit}
    if kind == "program":
        return client.async_set_program("SN", 0, program_mode="1", program=1, **values)
    return client.async_set_tstat("SN", 0, **values)


@pytest.mark.parametrize("kind", ["program", "settings"])
@pytest.mark.parametrize(("heat", "cool"), UNSAFE)
async def test_client_never_sends_unsafe_values(hass, aioclient_mock, kind, heat, cool):
    client = LennoxICloudClient(async_get_clientsession(hass), "user", "pw")
    with pytest.raises(LennoxICloudError, match="safety limit"):
        await _write(client, kind, heat, cool)
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize("kind", ["program", "settings"])
@pytest.mark.parametrize(
    ("heat", "cool", "unit"), [(40, 60, 0), (80, 90, 0), (4.5, 16, 1), (26.5, 32, 1)])
async def test_client_sends_values_at_the_limits(hass, aioclient_mock, kind, heat, cool, unit):
    aioclient_mock.put(f"{BASE}SetTStatInfo", json={})
    aioclient_mock.put(f"{BASE}SetProgramInfoNew", json={})
    client = LennoxICloudClient(async_get_clientsession(hass), "user", "pw")
    await _write(client, kind, heat, cool, unit)
    assert aioclient_mock.call_count == 1


@pytest.mark.parametrize(("heat", "cool"), [(4, 30), (27, 32), (15, 15.5), (20, 32.5)])
async def test_limits_also_hold_in_celsius(hass, aioclient_mock, heat, cool):
    client = LennoxICloudClient(async_get_clientsession(hass), "user", "pw")
    with pytest.raises(LennoxICloudError, match="safety limit"):
        await _write(client, "settings", heat, cool, unit=1)


@pytest.mark.parametrize("limits", [{"status": 503}, {"json": LOOSE}])
@pytest.mark.parametrize(("low", "high"), [(81, 90), (45, 59), (66, 91)])
async def test_unsafe_change_is_refused_whatever_the_cloud_reports(
    hass, aioclient_mock, limits, low, high
):
    await _ready(hass, aioclient_mock, limits)
    # Home Assistant itself refuses what is off the dial, before our check runs.
    with pytest.raises(HomeAssistantError, match="safety limit|Accepted range is"):
        await hass.services.async_call(
            "climate", "set_temperature",
            {"entity_id": CLIMATE, "target_temp_low": low, "target_temp_high": high}, blocking=True)
    assert _puts(aioclient_mock) == []


async def test_unsafe_program_is_refused_before_away_ends(hass, aioclient_mock):
    away = _zone(Away_Mode=1)
    await _ready(hass, aioclient_mock, {"json": LOOSE}, zone=away)
    _mock_switch(aioclient_mock, away, {"Heat_Set_Point": 85.0, "Cool_Set_Point": 90.0},
                 {"json": LOOSE})
    with pytest.raises(HomeAssistantError, match="Nothing was changed.*safety limit"):
        await _preset(hass, "Summer")
    assert _puts(aioclient_mock) == []


@pytest.mark.parametrize("limits", [{"status": 503}, {"json": LOOSE}])
@pytest.mark.parametrize(
    ("mode", "expected"), [(1, (40, 80)), (2, (60, 90)), (3, (40, 90)), (0, (40, 90))])
async def test_dial_stays_within_the_safety_limits(hass, aioclient_mock, limits, mode, expected):
    await _ready(hass, aioclient_mock, limits, zone=_zone(Operation_Mode=mode),
                 options={"min_temp": 30, "max_temp": 110})
    attrs = hass.states.get(CLIMATE).attributes
    assert (attrs["min_temp"], attrs["max_temp"]) == expected
