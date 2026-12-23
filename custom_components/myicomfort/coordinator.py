"""Data update coordinator for Lennox iComfort / AirEase Comfort Sync systems."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from collections.abc import Iterable
from dataclasses import replace
from datetime import timedelta
import logging
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    AuthError,
    CannotConnect,
    LennoxICloudClient,
    LennoxICloudError,
    System,
    ZoneStatus,
)

_LOGGER = logging.getLogger(__name__)

DOMAIN = "myicomfort"
DEFAULT_SCAN_INTERVAL = timedelta(seconds=60)

# The cloud reports this when it has lost contact with the thermostat.
CONNECTION_BAD = "BAD"
# Consecutive BAD polls before a zone is treated as unavailable. A single bad
# reading is common and usually clears on the next poll.
BAD_POLLS_BEFORE_UNAVAILABLE = 2
# How long a value we wrote is kept on screen while the cloud still reports the
# old one. The cloud needs up to about one poll to reflect a change.
PENDING_TIMEOUT = 90.0


def _now() -> float:
    return time.monotonic()


class LennoxCoordinator(DataUpdateCoordinator[dict[int, ZoneStatus]]):
    """Poll one system (gateway) and expose all of its zones, keyed by zone number."""

    def __init__(
        self,
        hass: HomeAssistant,
        client: LennoxICloudClient,
        system: System,
        update_interval: timedelta = DEFAULT_SCAN_INTERVAL,
    ) -> None:
        """Initialise the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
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

    async def _async_update_data(self) -> dict[int, ZoneStatus]:
        try:
            zones = await self.client.async_get_status(self.system.gateway_sn)
        except AuthError as err:
            raise UpdateFailed("Username or password incorrect") from err
        except (CannotConnect, LennoxICloudError) as err:
            raise UpdateFailed(str(err)) from err
        self._log_connection_changes(zones)
        self._count_bad_polls(zones)
        return {zone.zone: zone for zone in self._overlay_pending(zones)}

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
        """Show values that were just written to the cloud and publish them."""
        expiry = _now() + PENDING_TIMEOUT
        data = dict(self.data)
        for zone in zones:
            if zone not in data:
                continue
            pending = self._pending.setdefault(zone, {})
            for field, value in changes.items():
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


@dataclass
class Registry:
    """Clients and coordinators shared between platform setups."""

    clients: dict[tuple[str, str], LennoxICloudClient] = field(default_factory=dict)
    coordinators: dict[tuple[str, str, str], LennoxCoordinator] = field(
        default_factory=dict
    )
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def get_registry(hass: HomeAssistant) -> Registry:
    """Return the shared registry."""
    return hass.data.setdefault(DOMAIN, Registry())


async def async_get_coordinator(
    hass: HomeAssistant, username: str, password: str, service: str, system_index: int
) -> LennoxCoordinator:
    """Return the (shared) coordinator for one system of an account.

    Raises AuthError or CannotConnect from the client on failure.
    """
    registry = get_registry(hass)
    async with registry.lock:
        client_key = (service.lower(), username.lower())
        client = registry.clients.get(client_key)
        if client is None:
            client = LennoxICloudClient(
                async_get_clientsession(hass), username, password, service
            )
            registry.clients[client_key] = client

        systems = await client.async_get_systems()
        if not systems:
            raise LennoxICloudError("No systems found on this account")
        if system_index >= len(systems):
            _LOGGER.warning(
                "Specified system %s not found. Switching to first system", system_index
            )
            system_index = 0
        system = systems[system_index]

        key = (*client_key, system.gateway_sn)
        coordinator = registry.coordinators.get(key)
        if coordinator is None:
            coordinator = LennoxCoordinator(hass, client, system)
            await coordinator.async_refresh()
            if not coordinator.last_update_success:
                raise CannotConnect(
                    f"Initial update failed: {coordinator.last_exception}"
                )
            registry.coordinators[key] = coordinator
        return coordinator
