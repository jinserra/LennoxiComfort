"""Tests for checking that changes really reach the thermostat."""

import asyncio

import pytest

from homeassistant.exceptions import HomeAssistantError

from custom_components.myicomfort.api import LENNOX_SERVICE_URL

from .test_climate import _mock_cloud, _poll, _puts, _setup
from .test_programs import CLIMATE, _names, _preset, _zone

BASE = LENNOX_SERVICE_URL


def _at(seconds, **changes):
    """Status with a report stamp this many seconds after the fixture's."""
    return _zone(DateTime_Mark=f"/Date({1700000000000 + seconds * 1000}+0000)/", **changes)


def _cloud(aioclient_mock, status):
    aioclient_mock.clear_requests()
    _mock_cloud(aioclient_mock, s1=status)


async def _fan(hass, mode="Circulate"):
    await hass.services.async_call(
        "climate", "set_fan_mode", {"entity_id": CLIMATE, "fan_mode": mode}, blocking=True)


def _change(hass):
    return hass.states.get(CLIMATE).attributes["last_change"]


def _notes(hass):
    """Return the messages of our notifications; their ids must not hold the serial."""
    notes = hass.data.get("persistent_notification", {})
    assert "TEST000001" not in str(notes)
    return [n["message"] for key, n in notes.items() if key.startswith("myicomfort_change_")]


async def _write_fan(hass, aioclient_mock):
    """Change the fan; the cloud shows it at once and stamps the status itself."""
    await _setup(hass, aioclient_mock, s1=_at(0))
    assert _change(hass) is None
    write = aioclient_mock
    _cloud(write, _at(0))
    entity = hass.data["climate"].get_entity(CLIMATE)
    real = entity.coordinator.client.async_set_tstat

    async def write_then_show(*args, **values):
        await real(*args, **values)
        _cloud(aioclient_mock, _at(100, Fan_Mode=2))

    entity.coordinator.client.async_set_tstat = write_then_show
    await _fan(hass)
    entity.coordinator.client.async_set_tstat = real


async def test_cloud_echo_is_not_a_confirmation(hass, aioclient_mock):
    await _write_fan(hass, aioclient_mock)
    assert _change(hass) == "waiting"
    await _poll(hass, aioclient_mock, _at(100, Fan_Mode=2), 61)
    assert _change(hass) == "waiting"
    # A later report while the cloud has no contact is not one either.
    await _poll(hass, aioclient_mock, _at(130, Fan_Mode=2, ConnectionStatus="BAD"), 130)
    assert _change(hass) == "waiting"
    await _poll(hass, aioclient_mock, _at(130, Fan_Mode=2), 200)
    assert _change(hass) == "confirmed"
    assert not _notes(hass)


async def test_lost_change_warns_and_is_not_sent_again(hass, aioclient_mock, clock):
    await _write_fan(hass, aioclient_mock)
    clock[0] += 660  # contact was lost for eleven minutes
    await _poll(hass, aioclient_mock, _at(700, Fan_Mode=0), 61)
    assert _change(hass) == "not applied"
    assert hass.states.get(CLIMATE).attributes["fan_mode"] == "auto"
    assert "fan mode" in _notes(hass)[0]
    assert _puts(aioclient_mock) == []

    # The next change that does arrive clears the warning.
    _cloud(aioclient_mock, _at(700))
    await _fan(hass)
    await _poll(hass, aioclient_mock, _at(800, Fan_Mode=2), 130)
    assert _change(hass) == "confirmed"
    assert not _notes(hass)


async def test_report_from_before_the_change_arrived_is_given_time(hass, aioclient_mock):
    await _write_fan(hass, aioclient_mock)
    await _poll(hass, aioclient_mock, _at(110, Fan_Mode=0), 61)
    assert _change(hass) == "waiting"
    assert not _notes(hass)
    await _poll(hass, aioclient_mock, _at(140, Fan_Mode=2), 130)
    assert _change(hass) == "confirmed"


async def test_silence_after_a_change_does_not_warn(hass, aioclient_mock, clock):
    """The thermostat mostly reports when something changes, so silence is normal."""
    await _write_fan(hass, aioclient_mock)
    clock[0] += 4 * 3600
    await _poll(hass, aioclient_mock, _at(100, Fan_Mode=2), 61)
    assert _change(hass) == "waiting"
    assert not _notes(hass)
    await _poll(hass, aioclient_mock, _at(14500, Fan_Mode=2), 130)
    assert _change(hass) == "confirmed"


async def test_lost_change_warns_after_a_long_silence(hass, aioclient_mock, clock):
    await _write_fan(hass, aioclient_mock)
    clock[0] += 4 * 3600
    await _poll(hass, aioclient_mock, _at(100, Fan_Mode=2), 61)
    assert not _notes(hass)
    await _poll(hass, aioclient_mock, _at(14500, Fan_Mode=0), 130)
    assert _change(hass) == "not applied"
    assert len(_notes(hass)) == 1


async def test_program_switch_is_judged_by_the_program_only(hass, aioclient_mock, clock):
    """The running period may have other temperatures than the cloud lists."""
    await _setup(hass, aioclient_mock, s1=_at(0))
    await _preset(hass, "Summer")
    clock[0] += 120
    await _poll(hass, aioclient_mock, _at(200, Program_Schedule_Selection=2, Heat_Set_Point=55), 61)
    assert _change(hass) == "confirmed"


async def test_lost_program_switch_warns(hass, aioclient_mock, clock):
    await _setup(hass, aioclient_mock, s1=_at(0))
    await _preset(hass, "Summer")
    clock[0] += 120
    await _poll(hass, aioclient_mock, _at(200), 61)
    assert _change(hass) == "not applied"
    assert "(program)" in _notes(hass)[0]


async def test_no_contact_refuses_changes(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    _cloud(aioclient_mock, _zone(ConnectionStatus="BAD"))
    for change in (_fan(hass), _preset(hass, "Summer"), _preset(hass, "away")):
        with pytest.raises(HomeAssistantError, match="Nothing was changed.*lost contact"):
            await change
    assert _puts(aioclient_mock) == []


async def test_short_loss_of_contact_is_waited_out(hass, aioclient_mock, clock, monkeypatch):
    from custom_components.myicomfort import coordinator

    await _setup(hass, aioclient_mock)
    _cloud(aioclient_mock, _zone(ConnectionStatus="BAD"))

    async def sleep(seconds):
        clock[0] += seconds
        _cloud(aioclient_mock, _zone())

    monkeypatch.setattr(coordinator, "_sleep", sleep)
    await _fan(hass)
    assert len(_puts(aioclient_mock)) == 1


async def test_changes_are_spaced_out(hass, aioclient_mock, clock):
    await _setup(hass, aioclient_mock)
    await _fan(hass)
    assert clock[0] == 0  # the first one goes at once
    await _fan(hass, "on")
    assert 44 <= clock[0] <= 46
    assert [c[2]["Fan_Mode"] for c in _puts(aioclient_mock)] == [2, 1]


async def test_gap_ends_once_the_thermostat_confirms(hass, aioclient_mock, clock):
    await _write_fan(hass, aioclient_mock)
    _cloud(aioclient_mock, _at(120, Fan_Mode=2))
    await _fan(hass, "on")
    assert clock[0] <= 10


async def test_ending_away_and_starting_a_program_are_spaced_out(hass, aioclient_mock, clock):
    await _setup(hass, aioclient_mock, s1=_zone(Away_Mode=1))
    await _preset(hass, "Summer")
    assert _names(aioclient_mock) == ["SetAwayModeNew", "SetProgramInfoNew"]
    assert clock[0] >= 44


async def test_newer_change_replaces_waiting_ones(hass, aioclient_mock):
    await _setup(hass, aioclient_mock)
    entity = hass.data["climate"].get_entity(CLIMATE)
    await entity.async_set_fan_mode("Circulate")
    await asyncio.gather(*(
        entity.async_set_temperature(target_temp_low=low, target_temp_high=85)
        for low in (60, 62, 64)))
    sent = [(c[2]["Heat_Set_Point"], c[2]["Fan_Mode"]) for c in _puts(aioclient_mock)]
    assert sent == [(67, 2), (64, 2)]
