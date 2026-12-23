"""Diagnostics for the Lennox iComfort / AirEase Comfort Sync integration."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from . import LennoxConfigEntry
from .const import CONF_ZONE_LIMITS, CONF_ZONE_NAMES

# zone_names and zone_limits are keyed by <gateway serial>z<zone>, so the keys themselves leak.
TO_REDACT = {
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_ZONE_NAMES,
    CONF_ZONE_LIMITS,
    "gateway_sn",
    "name",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: LennoxConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry, with credentials and serials redacted."""
    systems = []
    for coordinator in entry.runtime_data.coordinators:
        systems.append(
            {
                "system": asdict(coordinator.system),
                "zones": {
                    str(zone): asdict(status)
                    for zone, status in (coordinator.data or {}).items()
                },
            }
        )
    return async_redact_data(
        {
            "entry": {"data": dict(entry.data), "options": dict(entry.options)},
            "systems": systems,
        },
        TO_REDACT,
    )
