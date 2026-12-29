"""Data update coordinator for Lennox iComfort / AirEase Comfort Sync systems."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import logging
import time
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    PROGRAM_MODE_MANUAL,
    PROGRAM_MODE_ON,
    AuthError,
    CannotConnect,
    LennoxICloudClient,
    LennoxICloudError,
    ProgramSettings,
    SetPointLimits,
    System,
    ZoneStatus,
    safety_problem,
)
from .const import DOMAIN, PROGRAM_SCAN_INTERVAL

_LOGGER = logging.getLogger(__name__)

# The cloud reports this when it has lost contact with the thermostat.
CONNECTION_BAD = "BAD"
# Consecutive BAD polls before a zone is treated as unavailable. A single bad
# reading is common and usually clears on the next poll.
BAD_POLLS_BEFORE_UNAVAILABLE = 2
# How long a value we wrote is kept on screen while the cloud still reports the
# old one. The cloud needs up to about one poll to reflect a change.
PENDING_TIMEOUT = 90.0
# Consecutive polls the cloud must reject the login before we ask for a new password.
# Home Assistant stops polling at that point, so one false rejection must not count.
AUTH_FAILURES_BEFORE_REAUTH = 3


# The cloud shows a change at once, but the thermostat only gets it some time later:
# a change sent 17 s after another was lost on a real thermostat, and one picked up
# after about 35 s. So wait this long between changes, or until the last is confirmed.
WRITE_GAP = 45.0
# How often to look again while waiting for that, or for contact to return.
WAIT_STEP = 10.0
CONTACT_RETRIES = 2
# How long after a change the thermostat may still report the old values.
CHANGE_GRACE = 90.0

CHANGE_WAITING = "waiting"
CHANGE_CONFIRMED = "confirmed"
CHANGE_NOT_APPLIED = "not applied"

FIELD_NAMES = {
    "heat_set_point": "heat temperature",
    "cool_set_point": "cool temperature",
    "fan_mode": "fan mode",
    "op_mode": "heat/cool mode",
    "away_mode": "away mode",
    "program_schedule_mode": "program",
    "program_schedule_selection": "program",
}


def _now() -> float:
    return time.monotonic()


async def _sleep(seconds: float) -> None:
    await asyncio.sleep(seconds)


@dataclass
class _Change:
    """A change the thermostat has not confirmed yet."""

    expected: dict[str, Any]
    written: float
    # Report stamp seen right after the write. The cloud sets it itself on a write,
    # so only a later one comes from the thermostat.
    baseline: datetime | None = None

    def missing(self, status: ZoneStatus) -> list[str]:
        """Return the names of the values the status does not show."""
        names = []
        for field, value in self.expected.items():
            actual = getattr(status, field)
            if field.endswith("set_point"):
                same = abs(actual - value) <= 0.5  # the thermostat may round
            else:
                same = actual == value
            if not same and FIELD_NAMES[field] not in names:
                names.append(FIELD_NAMES[field])
        return names


class LennoxCoordinator(DataUpdateCoordinator[dict[int, ZoneStatus]]):
    """Poll one system (gateway) and expose all of its zones, keyed by zone number."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: LennoxICloudClient,
        system: System,
        update_interval: timedelta,
    ) -> None:
        """Initialise the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} system {system.index}",
            update_interval=update_interval,
        )
        self.client = client
        self.system = system
        self._connection: dict[int, str | None] = {}
        self._bad_polls: dict[int, int] = {}
        # zone -> field -> (value written, expiry). Overlaid on polled data until
        # the cloud reports the same value or the entry expires.
        self._pending: dict[int, dict[str, tuple[Any, float]]] = {}
        self._auth_failures = 0
        # The thermostat's own limits, None until they have been read.
        self.limits: SetPointLimits | None = None
        # Held while settings are read, changed and written back, because every write
        # sends the full settings and would undo another write running alongside it.
        self.write_lock = asyncio.Lock()
        self._last_write: float | None = None
        # Newest request per zone and kind of change; older waiting ones are dropped.
        self._newest: dict[tuple[int, str], object] = {}
        self._changes: dict[int, _Change] = {}
        # Outcome of the last change per zone, for the climate entity.
        self.change_status: dict[int, str] = {}

    async def _async_update_data(self) -> dict[int, ZoneStatus]:
        try:
            zones = await self.client.async_get_status(self.system.gateway_sn)
        except AuthError as err:
            self._auth_failures += 1
            if self._auth_failures < AUTH_FAILURES_BEFORE_REAUTH:
                raise UpdateFailed(
                    f"Login rejected ({self._auth_failures} of "
                    f"{AUTH_FAILURES_BEFORE_REAUTH} before asking for a new password)"
                ) from err
            raise ConfigEntryAuthFailed("Username or password incorrect") from err
        except (CannotConnect, LennoxICloudError) as err:
            raise UpdateFailed(str(err)) from err
        self._auth_failures = 0
        self._log_connection_changes(zones)
        self._count_bad_polls(zones)
        self._check_changes(zones)
        return {zone.zone: zone for zone in self._overlay_pending(zones)}

    async def async_read_before_write(self) -> None:
        """Fetch the current settings, so a write does not send outdated ones.

        Raises LennoxICloudError. Not counted as a poll for the connection status.
        """
        zones = await self.client.async_get_status(self.system.gateway_sn)
        self._check_changes(zones)
        self.async_set_updated_data(
            {zone.zone: zone for zone in self._overlay_pending(zones)}
        )

    @asynccontextmanager
    async def current_settings(
        self, zone: int, kind: str
    ) -> AsyncIterator[ZoneStatus | None]:
        """Read the settings afresh and keep other writes out until this one is done.

        The cloud expects the full settings on every write, so writing from the last
        poll could undo a change made at the thermostat since then.

        Yields None if a newer change of the same kind came in while this one was
        waiting its turn: there is nothing left to do then.
        """
        key, request = (zone, kind), object()
        self._newest[key] = request
        async with self.write_lock:
            while self._newest[key] is request and self._gap_left(zone) > 0:
                await _sleep(min(WAIT_STEP, self._gap_left(zone)))
                await self._async_read_or_refuse()
            if self._newest[key] is not request:
                yield None
                return
            yield await self._async_status_in_contact(zone)

    def _gap_left(self, zone: int) -> float:
        """Return how long to wait before the next write."""
        if self._last_write is None:
            return 0
        if zone not in self._changes and self.change_status.get(zone) == CHANGE_CONFIRMED:
            return 0
        return self._last_write + WRITE_GAP - _now()

    async def _async_read_or_refuse(self, refusal: str = "Nothing was changed") -> None:
        try:
            await self.async_read_before_write()
        except LennoxICloudError as err:
            raise HomeAssistantError(
                f"{refusal}: could not read the current settings: {err}"
            ) from err

    async def _async_status_in_contact(
        self, zone: int, refusal: str = "Nothing was changed"
    ) -> ZoneStatus:
        """Return fresh settings, or refuse if the cloud cannot reach the thermostat.

        The cloud accepts changes without contact and shows them as done, but they
        can get lost. A single bad reading is common, so look again first.
        """
        for attempt in range(CONTACT_RETRIES + 1):
            if attempt:
                await _sleep(WAIT_STEP)
            await self._async_read_or_refuse(refusal)
            status = self.data.get(zone)
            if status is None:
                raise HomeAssistantError("Thermostat data is not available")
            if status.connection_status in (None, "GOOD"):
                return status
        raise HomeAssistantError(f"{refusal}: Lennox has lost contact with the thermostat")

    @asynccontextmanager
    async def _writing(self) -> AsyncIterator[None]:
        """Note the time of a write, also of a failed one: it may have arrived."""
        try:
            yield
        finally:
            self._last_write = _now()

    async def async_write_settings(self, status: ZoneStatus, **changes: Any) -> None:
        """Send set points and modes. The caller holds the write lock."""
        sent = {
            "heat_set_point": status.heat_set_point,
            "cool_set_point": status.cool_set_point,
            "fan_mode": status.fan_mode,
            "op_mode": status.op_mode,
            **changes,
        }
        try:
            async with self._writing():
                await self.client.async_set_tstat(
                    status.gateway_sn,
                    status.zone,
                    temperature_units=status.temperature_units,
                    **sent,
                )
        except LennoxICloudError as err:
            raise HomeAssistantError(f"Could not update thermostat: {err}") from err
        self.apply_changes([status.zone], **changes)
        # Earlier changes that are still open were sent along, with today's values.
        earlier = self._changes.get(status.zone)
        expected = {
            field: sent.get(field, value)
            for field, value in (earlier.expected if earlier else {}).items()
        }
        await self._async_track([status.zone], {**expected, **changes})

    async def _async_track(self, zones: Iterable[int], expected: dict[str, Any]) -> None:
        """Watch whether the thermostat takes over a change that was just written."""
        for zone in list(zones):
            if self.data[zone].last_reported is None:
                continue  # without report times nothing can be confirmed
            self._changes[zone] = _Change(dict(expected), _now())
            self.change_status[zone] = CHANGE_WAITING
        try:
            await self.async_read_before_write()  # sets the baseline
        except LennoxICloudError:
            self.async_update_listeners()  # the next poll sets it

    def _check_changes(self, zones: list[ZoneStatus]) -> None:
        """Compare what the thermostat reports with the changes that were written.

        There is no time limit: the thermostat mostly reports when something changes
        and can be quiet for hours, so silence does not mean that a change was lost.
        """
        for status in zones:
            change = self._changes.get(status.zone)
            if change is None or status.last_reported is None:
                continue
            if change.baseline is None:
                change.baseline = status.last_reported
                continue
            age = _now() - change.written
            reported = (
                status.connection_status in (None, "GOOD")
                and status.last_reported > change.baseline
            )
            missing = change.missing(status)
            if reported and not missing:
                self._finish_change(status.zone, CHANGE_CONFIRMED, None)
            elif reported and age >= CHANGE_GRACE:
                self._finish_change(
                    status.zone,
                    CHANGE_NOT_APPLIED,
                    f"The thermostat did not keep the last change ({', '.join(missing)}). "
                    "It may have been lost, or changed since at the thermostat or by its "
                    "program. It was not sent again.",
                )

    def _finish_change(self, zone: int, outcome: str, warning: str | None) -> None:
        del self._changes[zone]
        self.change_status[zone] = outcome
        note = f"{DOMAIN}_change_{self.config_entry.entry_id}_{self.system.index}z{zone}"
        if warning is None:
            persistent_notification.async_dismiss(self.hass, note)
            return
        # What was written is no longer the best guess: show what the cloud says.
        self._pending.pop(zone, None)
        _LOGGER.warning("System %s zone %s: %s", self.system.index, zone, warning)
        persistent_notification.async_create(
            self.hass, warning, title="Lennox thermostat", notification_id=note
        )

    async def async_set_away(self, away: bool) -> None:
        """Turn away mode on or off. The caller holds the write lock."""
        try:
            async with self._writing():
                await self.client.async_set_away(self.system.gateway_sn, away)
        except LennoxICloudError as err:
            raise HomeAssistantError(f"Could not set away mode: {err}") from err
        # Away mode is a property of the whole system, not of one zone.
        self.apply_changes(self.data, away_mode=int(away))
        await self._async_track(self.data, {"away_mode": int(away)})

    async def async_run_program(self, status: ZoneStatus, name: str) -> None:
        """Run a program by name, ending away mode. The caller holds the write lock."""
        number = next((p.number for p in status.programs if p.name == name), None)
        if number is None:
            raise HomeAssistantError(f"The thermostat has no program named {name}")
        # The request carries the program's own values. Read them before anything is
        # changed, so a failure leaves the thermostat as it was.
        try:
            settings = await self.client.async_get_program(
                status.gateway_sn, number, status.temperature_units
            )
        except LennoxICloudError as err:
            raise HomeAssistantError(
                f"Nothing was changed: could not read program {name}: {err}"
            ) from err
        await self._async_check_values(
            status, settings.heat_set_point, settings.cool_set_point, settings.fan_mode
        )
        if status.away_mode:
            await self.async_set_away(False)
            while (left := self._gap_left(status.zone)) > 0:
                await _sleep(min(WAIT_STEP, left))
                await self._async_read_or_refuse("Away was ended, but the program not changed")
            status = await self._async_status_in_contact(
                status.zone, "Away was ended, but the program not changed"
            )
        await self._async_write_program(
            status,
            program_schedule_mode=PROGRAM_MODE_ON,
            program_schedule_selection=number,
            heat_set_point=settings.heat_set_point,
            cool_set_point=settings.cool_set_point,
            fan_mode=settings.fan_mode,
        )

    async def async_run_manual(self, status: ZoneStatus) -> None:
        """Stop the program, keeping its current values. The caller holds the write lock."""
        if status.program_schedule_mode == PROGRAM_MODE_MANUAL:
            return
        if status.program_schedule_selection is None:
            raise HomeAssistantError("The thermostat did not report its program")
        await self._async_check_values(
            status, status.heat_set_point, status.cool_set_point, status.fan_mode
        )
        await self._async_write_program(
            status,
            program_schedule_mode=PROGRAM_MODE_MANUAL,
            program_schedule_selection=status.program_schedule_selection,
            heat_set_point=status.heat_set_point,
            cool_set_point=status.cool_set_point,
            fan_mode=status.fan_mode,
        )

    async def async_read_limits(self, unit: int) -> SetPointLimits:
        """Read the thermostat's limits and show them. Raises LennoxICloudError."""
        limits = await self.client.async_get_limits(self.system.gateway_sn, unit)
        if limits != self.limits:
            self.limits = limits
            self.async_update_listeners()
        return limits

    async def _async_check_values(
        self, status: ZoneStatus, heat: float, cool: float, fan_mode: int
    ) -> None:
        """Refuse values the thermostat should not get, before anything is changed."""
        if problem := safety_problem(heat, cool, status.temperature_units):
            raise HomeAssistantError(f"Nothing was changed: {problem}")
        try:
            limits = await self.async_read_limits(status.temperature_units)
        except LennoxICloudError as err:
            raise HomeAssistantError(
                f"Nothing was changed: could not read the temperature limits: {err}"
            ) from err
        problem = limits.problem(heat, cool)
        if problem is None and fan_mode not in (0, 1, 2):
            problem = f"unknown fan mode {fan_mode}"
        if problem is not None:
            raise HomeAssistantError(f"Nothing was changed: {problem}")

    async def _async_write_program(self, status: ZoneStatus, **values: Any) -> None:
        try:
            async with self._writing():
                await self.client.async_set_program(
                    status.gateway_sn,
                    status.zone,
                    program_mode=values["program_schedule_mode"],
                    program=values["program_schedule_selection"],
                    heat_set_point=values["heat_set_point"],
                    cool_set_point=values["cool_set_point"],
                    fan_mode=values["fan_mode"],
                    op_mode=status.op_mode,
                    temperature_units=status.temperature_units,
                )
        except LennoxICloudError as err:
            raise HomeAssistantError(f"Could not change the program: {err}") from err
        self.apply_changes([status.zone], **values)
        if values["program_schedule_mode"] == PROGRAM_MODE_ON:
            # The period that is running may have other values than the cloud lists.
            values = {k: v for k, v in values.items() if k.startswith("program_")}
        await self._async_track([status.zone], values)

    def _overlay_pending(self, zones: list[ZoneStatus]) -> list[ZoneStatus]:
        """Keep values we wrote until the cloud confirms them (or they expire).

        Without this a poll that lands before the cloud has applied a write puts
        the old value back, and the next write would send that old value again.
        """
        now = _now()
        result = []
        for status in zones:
            pending = self._pending.get(status.zone)
            if pending:
                pending = {
                    field: (value, expiry)
                    for field, (value, expiry) in pending.items()
                    if getattr(status, field) != value and expiry > now
                }
                self._pending[status.zone] = pending
                if pending:
                    status = replace(
                        status, **{f: value for f, (value, _) in pending.items()}
                    )
            result.append(status)
        return result

    def apply_changes(self, zones: Iterable[int], **changes: Any) -> None:
        """Show values that were just written to the cloud and publish them.

        Only values that differ from the cloud's are held as pending. Holding the
        rest would hide a change made at the thermostat, and the next write would
        then undo it.
        """
        expiry = _now() + PENDING_TIMEOUT
        data = dict(self.data)
        for zone in zones:
            if zone not in data:
                continue
            pending = self._pending.setdefault(zone, {})
            for field, value in changes.items():
                if field in pending or getattr(data[zone], field) != value:
                    pending[field] = (value, expiry)
            data[zone] = replace(data[zone], **changes)
        self.async_set_updated_data(data)

    def _count_bad_polls(self, zones: list[ZoneStatus]) -> None:
        """Track consecutive polls in which the cloud reported each zone as BAD."""
        for zone in zones:
            if zone.connection_status == CONNECTION_BAD:
                self._bad_polls[zone.zone] = self._bad_polls.get(zone.zone, 0) + 1
            else:
                self._bad_polls[zone.zone] = 0

    def zone_connected(self, zone: int) -> bool:
        """Return False once the cloud has reported a zone BAD for several polls in a row."""
        return self._bad_polls.get(zone, 0) < BAD_POLLS_BEFORE_UNAVAILABLE

    def _log_connection_changes(self, zones: list[ZoneStatus]) -> None:
        """Log when the cloud reports a thermostat as not connected, and when it recovers."""
        for zone in zones:
            previous = self._connection.get(zone.zone)
            current = zone.connection_status
            if current == previous:
                continue
            self._connection[zone.zone] = current
            if current not in (None, "GOOD"):
                _LOGGER.warning(
                    "System %s zone %s reports connection status %s",
                    self.system.index,
                    zone.zone,
                    current,
                )
            elif previous not in (None, "GOOD"):
                _LOGGER.info(
                    "System %s zone %s connection status is back to %s",
                    self.system.index,
                    zone.zone,
                    current,
                )


class LennoxProgramCoordinator(DataUpdateCoordinator[dict[int, ProgramSettings]]):
    """Read the values of every program of a system now and then, keyed by number.

    Also refreshes the temperature limits. The thermostat entities keep working if
    this fails.
    """

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, main: LennoxCoordinator
    ) -> None:
        """Initialise the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} system {main.system.index} programs",
            update_interval=timedelta(seconds=PROGRAM_SCAN_INTERVAL),
        )
        self._main = main

    async def _async_update_data(self) -> dict[int, ProgramSettings]:
        zones = list(self._main.data.values())
        if not zones:
            return {}
        numbers = {p.number for zone in zones for p in zone.programs}
        unit = zones[0].temperature_units
        try:
            await self._main.async_read_limits(unit)
            return {
                number: await self._main.client.async_get_program(
                    self._main.system.gateway_sn, number, unit
                )
                for number in sorted(numbers)
            }
        except LennoxICloudError as err:
            raise UpdateFailed(str(err)) from err
