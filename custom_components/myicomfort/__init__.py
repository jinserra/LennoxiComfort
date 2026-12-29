"""The Lennox iComfort / AirEase Comfort Sync integration."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import AuthError, CannotConnect, LennoxICloudClient, LennoxICloudError
from .const import CONF_SCAN_INTERVAL, CONF_SERVICE, DEFAULT_SCAN_INTERVAL
from .coordinator import LennoxCoordinator, LennoxProgramCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.SELECT,
    Platform.SENSOR,
]


@dataclass
class LennoxData:
    """Runtime data of a config entry."""

    client: LennoxICloudClient
    coordinators: list[LennoxCoordinator]
    # Program values, in the same order as coordinators.
    program_coordinators: list[LennoxProgramCoordinator]
    # Configuration the entities were built from; used to decide when to reload.
    snapshot: tuple


type LennoxConfigEntry = ConfigEntry[LennoxData]


def _snapshot(entry: ConfigEntry) -> tuple:
    return (dict(entry.data), dict(entry.options))


async def async_setup_entry(hass: HomeAssistant, entry: LennoxConfigEntry) -> bool:
    """Set up one Lennox / AirEase account."""
    client = LennoxICloudClient(
        async_get_clientsession(hass),
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        entry.data[CONF_SERVICE],
    )
    try:
        systems = await client.async_get_systems()
    except AuthError as err:
        raise ConfigEntryAuthFailed("Username or password incorrect") from err
    except (CannotConnect, LennoxICloudError) as err:
        raise ConfigEntryNotReady(str(err)) from err

    interval = timedelta(
        seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    )
    coordinators = [
        LennoxCoordinator(hass, entry, client, system, interval) for system in systems
    ]
    for coordinator in coordinators:
        await coordinator.async_config_entry_first_refresh()

    program_coordinators = [
        LennoxProgramCoordinator(hass, entry, coordinator)
        for coordinator in coordinators
    ]
    entry.runtime_data = LennoxData(
        client, coordinators, program_coordinators, _snapshot(entry)
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    # Read in the background: the program values are extra and must not delay startup.
    for program_coordinator in program_coordinators:
        entry.async_create_background_task(
            hass, program_coordinator.async_refresh(), f"{program_coordinator.name} refresh"
        )
    return True


async def _async_entry_updated(hass: HomeAssistant, entry: LennoxConfigEntry) -> None:
    """Reload when the configuration the entities were built from changed."""
    if _snapshot(entry) != entry.runtime_data.snapshot:
        await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: LennoxConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
