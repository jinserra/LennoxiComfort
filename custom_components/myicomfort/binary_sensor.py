"""Binary sensors for Lennox iComfort / AirEase Comfort Sync thermostat zones."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import LennoxConfigEntry
from .coordinator import LennoxCoordinator
from .entity import LennoxZoneEntity, enabled_zones, zone_name


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LennoxConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the connectivity sensor of every enabled zone."""
    async_add_entities(
        LennoxConnectedSensor(coordinator, zone, zone_name(entry, coordinator, zone))
        for coordinator in entry.runtime_data.coordinators
        for zone in enabled_zones(coordinator)
    )


class LennoxConnectedSensor(LennoxZoneEntity, BinarySensorEntity):
    """Whether the cloud can currently reach the thermostat."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: LennoxCoordinator, zone: int, name: str) -> None:
        """Initialise the binary sensor."""
        # Stays available while the thermostat is unreachable: that is its purpose.
        super().__init__(coordinator, zone, name, "connected", always_available=True)

    @property
    def is_on(self) -> bool | None:
        """Return True when the cloud reports the thermostat as connected.

        Unlike the climate entity this has no grace period: it follows every poll.
        """
        status = self._status
        if status is None or status.connection_status is None:
            return None
        return status.connection_status == "GOOD"
