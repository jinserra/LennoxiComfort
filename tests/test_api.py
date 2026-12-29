"""Tests for the async Lennox cloud client."""

import copy
from datetime import datetime, timezone
import traceback

import aiohttp
from multidict import CIMultiDict, CIMultiDictProxy
import pytest
from yarl import URL

from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.myicomfort.api import (
    AIREASE_SERVICE_URL,
    LENNOX_SERVICE_URL,
    AuthError,
    CannotConnect,
    LennoxICloudClient,
    LennoxICloudError,
    parse_dotnet_date,
    parse_programs,
)

from .conftest import load_fixture_json

BASE = LENNOX_SERVICE_URL
SN1 = "TEST000001"


def _client(hass, service="lennox"):
    return LennoxICloudClient(
        async_get_clientsession(hass), "user@example.com", "pw", service
    )


def _status_url(sn, unit):
    return f"{BASE}GetTStatInfoList?gatewaysn={sn}&TempUnit={unit}"


async def test_get_systems(hass, aioclient_mock):
    aioclient_mock.get(
        f"{BASE}GetSystemsInfo?UserId=user%40example.com",
        json=load_fixture_json("get_systems_info.json"),
    )
    systems = await _client(hass).async_get_systems()
    assert [(s.index, s.gateway_sn, s.name, s.status) for s in systems] == [
        (0, "TEST000001", "System 1", "GOOD"),
        (1, "TEST000002", "System 2", "GOOD"),
    ]


async def test_get_status_parses_zone(hass, aioclient_mock):
    payload = load_fixture_json("get_tstat_info_list_system1.json")
    aioclient_mock.get(_status_url(SN1, 0), json=payload)
    zones = await _client(hass).async_get_status(SN1)

    assert len(zones) == 1
    z = zones[0]
    raw = payload["tStatInfo"][0]
    assert (z.gateway_sn, z.zone) == (SN1, 0)
    assert z.heat_set_point == float(raw["Heat_Set_Point"])
    assert z.cool_set_point == float(raw["Cool_Set_Point"])
    assert z.indoor_temperature == float(raw["Indoor_Temp"])
    assert z.connection_status == "GOOD"
    # fixture stamp is epoch 1700000000 with GMT_To_Local -21600 -> +6 h
    assert z.last_reported == datetime.fromtimestamp(1700021600, tz=timezone.utc)
    assert len(aioclient_mock.mock_calls) == 1  # units already match: one request


async def test_unit_mismatch_refetches_once_then_remembers(hass, aioclient_mock):
    celsius = copy.deepcopy(load_fixture_json("get_tstat_info_list_system1.json"))
    celsius["tStatInfo"][0]["Pref_Temp_Units"] = "1"
    aioclient_mock.get(_status_url(SN1, 0), json=celsius)
    aioclient_mock.get(_status_url(SN1, 1), json=celsius)
    client = _client(hass)

    zones = await client.async_get_status(SN1)
    assert zones[0].temperature_units == 1
    assert len(aioclient_mock.mock_calls) == 2  # unit 0, then unit 1

    await client.async_get_status(SN1)
    assert len(aioclient_mock.mock_calls) == 3  # remembered: only unit 1


def test_parse_dotnet_date():
    # epoch is local wall-clock labelled UTC; real UTC = epoch - GMT_To_Local
    got = parse_dotnet_date("/Date(1700000000000+0000)/", -21600)
    assert got == datetime.fromtimestamp(1700021600, tz=timezone.utc)
    assert parse_dotnet_date("garbage", -21600) is None
    assert parse_dotnet_date(None, -21600) is None
    assert parse_dotnet_date("/Date(1700000000000+0000)/", None) == (
        datetime.fromtimestamp(1700000000, tz=timezone.utc)
    )


async def test_auth_error(hass, aioclient_mock):
    aioclient_mock.get(_status_url(SN1, 0), status=401)
    with pytest.raises(AuthError):
        await _client(hass).async_get_status(SN1)


async def test_http_error(hass, aioclient_mock):
    aioclient_mock.get(_status_url(SN1, 0), status=503)
    with pytest.raises(CannotConnect):
        await _client(hass).async_get_status(SN1)


async def test_timeout(hass, aioclient_mock):
    aioclient_mock.get(_status_url(SN1, 0), exc=TimeoutError())
    with pytest.raises(CannotConnect):
        await _client(hass).async_get_status(SN1)


async def test_invalid_json(hass, aioclient_mock):
    aioclient_mock.get(_status_url(SN1, 0), text="<html>not json</html>")
    with pytest.raises(CannotConnect):
        await _client(hass).async_get_status(SN1)


async def test_missing_field_is_reported(hass, aioclient_mock):
    payload = copy.deepcopy(load_fixture_json("get_tstat_info_list_system1.json"))
    del payload["tStatInfo"][0]["Indoor_Temp"]
    aioclient_mock.get(_status_url(SN1, 0), json=payload)
    with pytest.raises(LennoxICloudError):
        await _client(hass).async_get_status(SN1)


async def test_set_tstat_sends_full_payload(hass, aioclient_mock):
    aioclient_mock.put(f"{BASE}SetTStatInfo", json={})
    await _client(hass).async_set_tstat(
        SN1, 0, heat_set_point=68.0, cool_set_point=86.0, fan_mode=0,
        op_mode=3, temperature_units=0,
    )
    method, url, data, headers = aioclient_mock.mock_calls[0]
    assert method == "PUT" and url.path.endswith("SetTStatInfo")
    assert data == {
        "Cool_Set_Point": 86.0, "Heat_Set_Point": 68.0, "Fan_Mode": 0,
        "Operation_Mode": 3, "Pref_Temp_Units": 0, "Zone_Number": 0,
        "GatewaySN": SN1,
    }
    assert headers["requestContentType"].startswith("application/json")
    assert headers["Authorization"] == "Basic dXNlckBleGFtcGxlLmNvbTpwdw=="  # user@example.com:pw


async def test_set_away(hass, aioclient_mock):
    aioclient_mock.put(f"{BASE}SetAwayModeNew?gatewaysn={SN1}&awaymode=1", json={})
    await _client(hass).async_set_away(SN1, True)
    assert aioclient_mock.mock_calls[0][1].query == {"gatewaysn": SN1, "awaymode": "1"}


async def test_airease_uses_its_own_service_url(hass, aioclient_mock):
    aioclient_mock.get(
        f"{AIREASE_SERVICE_URL}GetSystemsInfo?UserId=user%40example.com",
        json=load_fixture_json("get_systems_info.json"),
    )
    assert len(await _client(hass, "airease").async_get_systems()) == 2


def test_parse_programs():
    names = [(p.number, p.name) for p in parse_programs("0|summer^1| winter ^2|spring fall")]
    assert names == [(0, "summer"), (1, "winter"), (2, "spring fall")]
    for bad in (None, "", "garbage", "x|summer", "1|", 7):
        assert parse_programs(bad) == ()
    # Names must be unique and must not clash with none, away and manual.
    names = [p.name for p in parse_programs("0|Away^1|winter^2|Winter^3|manual^1|again")]
    assert names == ["Away (program 0)", "winter", "Winter (program 2)", "manual (program 3)"]


async def test_unknown_program_is_an_error_not_zeros(hass, aioclient_mock):
    """The cloud answers HTTP 200 with zeros for a program that does not exist."""
    aioclient_mock.get(
        f"{BASE}GetProgramInfo?gatewaysn={SN1}&ScheduleNum=16&TempUnit=0",
        json={"GatewaySN": None, "ScheduleNum": 0, "Heat_Set_Point": 0.0,
              "Cool_Set_Point": 0.0, "Fan_Mode": 0, "ReturnStatus": None},
    )
    with pytest.raises(LennoxICloudError):
        await _client(hass).async_get_program(SN1, 16, 0)


async def test_zone_exposes_schedule_and_connection_fields(hass, aioclient_mock):
    aioclient_mock.get(_status_url(SN1, 0), json=load_fixture_json("get_tstat_info_list_system1.json"))
    zone = (await _client(hass).async_get_status(SN1))[0]
    assert zone.schedule_name == "Winter"  # Program_Schedule_Selection 1 in the fixture
    assert zone.program_schedule_selection == 1
    assert zone.connection_status == "GOOD"


@pytest.mark.parametrize("message", ["", "Redirected too often"])
async def test_connection_error_hides_login_and_serial(hass, aioclient_mock, message):
    """aiohttp puts the request headers and URL in its errors; ours must not."""
    login = "dXNlckBleGFtcGxlLmNvbTpwdw=="  # user@example.com:pw
    url = URL(_status_url(SN1, 0))
    headers = CIMultiDictProxy(CIMultiDict({"Authorization": f"Basic {login}"}))
    error = aiohttp.TooManyRedirects(
        aiohttp.RequestInfo(url, "GET", headers, url), (), message=message
    )
    assert login in repr(error)  # the danger this test guards against
    aioclient_mock.get(str(url), exc=error)
    with pytest.raises(CannotConnect) as raised:
        await _client(hass).async_get_status(SN1)
    logged = repr(raised.value) + "".join(traceback.format_exception(raised.value))
    assert login not in logged
    assert SN1 not in logged
    assert "TooManyRedirects" in str(raised.value)
