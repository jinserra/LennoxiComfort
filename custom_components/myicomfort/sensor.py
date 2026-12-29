"""Sensors for Lennox iComfort / AirEase Comfort Sync thermostat zones."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import LennoxConfigEntry
from .api import ZoneStatus
from .coordinator import LennoxCoordinator
from .entity import LennoxZoneEntity, enabled_zones, zone_name

SYSTEM_STATUS = {0: "idle", 1: "heating", 2: "cooling", 3: "waiting"}
TEMP_UNITS = [UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.CELSIUS]


@dataclass(frozen=True, kw_only=True)
class LennoxSensorDescription(SensorEntityDescription):
    """Describes a zone sensor."""

    value_fn: Callable[[ZoneStatus], str | float | datetime | None]


SENSORS: tuple[LennoxSensorDescription, ...] = (
    LennoxSensorDescription(
        key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda s: s.indoor_temperature,
    ),
    LennoxSensorDescription(
        key="humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda s: s.indoor_humidity,
    ),
    LennoxSensorDescription(
        key="system_status",
        device_class=SensorDeviceClass.ENUM,
        options=list(SYSTEM_STATUS.values()),
        value_fn=lambda s: SYSTEM_STATUS.get(s.system_status),
    ),
    LennoxSensorDescription(
        key="last_reported",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        # May be an hour off if the cloud ignores daylight saving time (see api.py).
        value_fn=lambda s: s.last_reported,
    ),
    LennoxSensorDescription(
        key="schedule",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.running_program,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LennoxConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the sensors of every enabled zone."""
    async_add_entities(
        LennoxSensor(coordinator, zone, zone_name(entry, coordinator, zone), description)
        for coordinator in entry.runtime_data.coordinators
        for zone in enabled_zones(coordinator)
        for description in SENSORS
    )


class LennoxSensor(LennoxZoneEntity, SensorEntity):
    """A sensor of a thermostat zone."""

    entity_description: LennoxSensorDescription

    def __init__(
        self,
        coordinator: LennoxCoordinator,
        zone: int,
        name: str,
        description: LennoxSensorDescription,
    ) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, zone, name, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> str | float | datetime | None:
        """Return the sensor value."""
        status = self._status
        return self.entity_description.value_fn(status) if status else None

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the unit; temperatures use the thermostat's own unit."""
        if self.entity_description.device_class == SensorDeviceClass.TEMPERATURE:
            status = self._status
            return TEMP_UNITS[status.temperature_units if status else 0]
        return self.entity_description.native_unit_of_measurement
