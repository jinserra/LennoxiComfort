"""Shared helpers for the entities of a thermostat zone."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import LennoxConfigEntry
from .api import ZoneStatus
from .const import CONF_ZONE_NAMES, DOMAIN
from .coordinator import LennoxCoordinator


def zone_unique_id(coordinator: LennoxCoordinator, zone: int) -> str:
    """Return the unique id of a zone: <gateway serial>z<zone>."""
    return f"{coordinator.system.gateway_sn}z{zone}"


def enabled_zones(coordinator: LennoxCoordinator) -> dict[int, ZoneStatus]:
    """Return the enabled zones of a system."""
    return {z: s for z, s in (coordinator.data or {}).items() if s.zone_enabled}


def zone_name(
    entry: LennoxConfigEntry, coordinator: LennoxCoordinator, zone: int
) -> str:
    """Return the name of a zone: the YAML name if imported, else from the cloud."""
    unique_id = zone_unique_id(coordinator, zone)
    names: dict[str, str] = entry.data.get(CONF_ZONE_NAMES, {})
    if unique_id in names:
        return names[unique_id]
    system = coordinator.system
    status = coordinator.data[zone]
    if len(enabled_zones(coordinator)) == 1:
        return system.name or status.name or unique_id
    return " ".join(p for p in (system.name, status.name) if p) or unique_id


def zone_device_info(
    coordinator: LennoxCoordinator, zone: int, name: str
) -> DeviceInfo:
    """Return the device shared by all entities of a zone."""
    return DeviceInfo(
        identifiers={(DOMAIN, zone_unique_id(coordinator, zone))},
        name=name,
        manufacturer="Lennox / AirEase",
        sw_version=coordinator.system.firmware,
    )


class LennoxZoneEntity(CoordinatorEntity[LennoxCoordinator]):
    """Base class for the sensors of a zone."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: LennoxCoordinator,
        zone: int,
        name: str,
        key: str,
        *,
        always_available: bool = False,
    ) -> None:
        """Initialise the entity."""
        super().__init__(coordinator)
        self._zone = zone
        self._always_available = always_available
        self._attr_unique_id = f"{zone_unique_id(coordinator, zone)}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = zone_device_info(coordinator, zone, name)

    @property
    def _status(self) -> ZoneStatus | None:
        return (self.coordinator.data or {}).get(self._zone)

    @property
    def available(self) -> bool:
        """Return True if the zone is present and, unless exempt, reachable."""
        return (
            super().available
            and self._status is not None
            and (self._always_available or self.coordinator.zone_connected(self._zone))
        )
