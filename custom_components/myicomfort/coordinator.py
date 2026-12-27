"""Data update coordinator for Lennox iComfort / AirEase Comfort Sync systems."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import replace
from datetime import timedelta
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    AuthError,
    CannotConnect,
    LennoxICloudClient,
    LennoxICloudError,
    System,
    ZoneStatus,
)
from .const import DOMAIN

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


def _now() -> float:
    return time.monotonic()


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
        # Held while settings are read, changed and written back, because every write
        # sends the full settings and would undo another write running alongside it.
        self.write_lock = asyncio.Lock()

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
        return {zone.zone: zone for zone in self._overlay_pending(zones)}

    async def async_read_before_write(self) -> None:
        """Fetch the current settings, so a write does not send outdated ones.

        Raises LennoxICloudError. Not counted as a poll for the connection status.
        """
        zones = await self.client.async_get_status(self.system.gateway_sn)
        self.async_set_updated_data(
            {zone.zone: zone for zone in self._overlay_pending(zones)}
        )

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
