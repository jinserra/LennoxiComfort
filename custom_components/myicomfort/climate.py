"""
Lennox iComfort WiFi Climate Component for Home Assisant.

By Jacob Southard (github.com/thevoltagesource)
Based on the work of Jerome Avondo (github.com/ut666)

Tested against Home Assistant Version: 2026.12.3

Notes:
  The away mode set points can only be set on the thermostat.  The code below
  prevents changing set points when in away mode so there are no surprises
  when leaving away mode.

Issues:

Ideas/Future:

Change log:
  20261222 - Version 4.0.0: set up through the UI (one config entry per
             account, every enabled zone). Existing YAML entries are imported
             once and can then be removed. Options: poll interval and optional
             min/max temperature.
  20261222 - Rewritten on top of an async client and a per-system
             DataUpdateCoordinator (one status request per system, timeouts,
             entities become unavailable when the cloud fails). The myicomfort
             library is no longer used. Entity unique_ids are unchanged.
  20261222 - Home Assistant deprecates temperature_unit, current_temperature,
             target_temperature, target_temperature_low and
             target_temperature_high on climate entities (removed in HA
             2027.11). Renamed them to their native_* equivalents.
  20240417 - Auxiliary heater is deprecated in HA COre 2024.4
             Removed ClimateEntityFeature.AUX_HEAT from SUPPORTED_FLAGS
             Removed is_aux_heat property, turn_aux_heat_on/turn_aux_heat_off methods
  20240103 - Changed const CURRENT_HVAC_* to use HVACAction.*
             Changed const HVAC_MODE_* to use HVACMode.*
             Changed const SUPPORT_* to use ClimateEntityFeature.*
             Changed const TEMP_* to use UnitOfTemperature.*
  20221130 - Create unique_id property which is generated as the seystem serial
             number and the zone  <sn>z<zone>.
  20211207 - Map api state = 3 (system waiting) as CURRENT_HVAC_IDLE. Add 
             item system_waiting to extra_device_attributes as (boolean) True
             when state = 3 otherwise False.
  20211206 - Added SUPPORT_AUX_HEAT. Made required changes to integration to 
             handle aux/emergency heat mode. API also required changes so the
             required version was updated (>= v0.5.x).
             also updated to support this mode.
  20210609 - Bug Fix - Changed set_temperature logic to handle the way HomeKit
             updates set points. Changed changed device_state_attributes to
             extras_state_attributes to match climate platform change in 
             HA 2021.4
  20210507 - Update manifest.json file to add required items.
  20200620 - Changed from ClimateDevice to CliemateEntity to support new
             climate standard introduced in HA v0.110.
  20200222 - Bump API version number.
  20191222 - Bug fix - bump API version which addressed a zone selection bug.         
  20191221 - Added support for AirEase thermostats.           
  20190721 - Added ability to select cloud service (Lennox or AirEase).
             Now verifies cloud API connection before adding entity to HA.
             Requires myicomfort API v0.3.0 or higher
  20190720 - Changed code to be HA Climate 1.0 compliant. The climate
             integration was redesigned in Home Assistant 0.96.
  20190505 - Moved requirements to manifest.json. Bumped API requirement to
             myicomfort=0.2.1
  20190314 - Changeed climate.const import to match HA change. Changed layout
             to match new HA 0.88 architecture.
  20190127 - Fixed items flagged by flask8 and pylint
  20190125 - Switched reliance from local api file to PyPI hosted myicomfort
             project. Moved import statement and added REQUIREMENTS variable
             to match HA coding standards.
  20190111 - Cleaned up code.
  20181211 - Changed state() to return item from list of STATE_* constants so
             the state will display in Lovelace. Removed manual entry of
             current humidity in device attributes as 0.83 does this natively
             now.
  20181202 - Updated to work with changes made to API. Added configurable min
             and max temp properties.
  20181129 - Added TEMP_UNITS list and created property for temperature_unit to
             report units used by tstat.
  20181126 - Switched fan and op modes to report/accept HA STATE constants so
             component meets current HA standards. This change fixes
             compactibility with the Lovelace thermostate card. Cleaned up
             notes/documentation.
  20181125 - Cleaned up and simplified code. Using _api properties directly
             instead of copying to other variables.
  20181124 - Changed Away Mode response to fit current standards.
  20180218 - Initial commit. Provides sensor data and allows control of all
             manual modes.

"""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

import homeassistant.helpers.config_validation as cv
from homeassistant.components.climate import ClimateEntity, PLATFORM_SCHEMA
from homeassistant.components.climate.const import (
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    FAN_AUTO,
    FAN_ON,
    PRESET_AWAY,
    PRESET_NONE,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import (
    ATTR_TEMPERATURE,
    CONF_PASSWORD,
    CONF_USERNAME,
    UnitOfTemperature,
)
from homeassistant.config_entries import SOURCE_IMPORT
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import LennoxConfigEntry
from .api import (
    PROGRAM_MODE_MANUAL,
    ZoneStatus,
    safe_range,
    safety_problem,
)
from .const import (
    CONF_MAX_TEMP,
    CONF_MIN_TEMP,
    CONF_ZONE_LIMITS,
    DOMAIN,
)
from .coordinator import LennoxCoordinator
from .entity import enabled_zones, zone_device_info, zone_name, zone_unique_id

_LOGGER = logging.getLogger(__name__)

# HA doesn't have a 'circulate' mode defined for fan.
FAN_CIRCULATE = "Circulate"

SUPPORT_FLAGS = (
    ClimateEntityFeature.TARGET_TEMPERATURE
    | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
    | ClimateEntityFeature.PRESET_MODE
    | ClimateEntityFeature.FAN_MODE
)

FAN_MODES = [FAN_AUTO, FAN_ON, FAN_CIRCULATE]

HVAC_MODES = [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.HEAT_COOL]

HVAC_ACTIONS = [HVACAction.IDLE, HVACAction.HEATING, HVACAction.COOLING]

TEMP_UNITS = [UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.CELSIUS]

IMPORT_FAILURE_REASONS = (
    "invalid_auth",
    "cannot_connect",
    "no_systems",
    "unknown",
    "invalid_system",
)

PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend(
    {
        vol.Required(CONF_USERNAME): cv.string,
        vol.Required(CONF_PASSWORD): cv.string,
        vol.Required("name"): cv.string,
        vol.Optional("system", default=0): cv.positive_int,
        vol.Optional("zone", default=0): cv.positive_int,
        vol.Optional("min_temp"): vol.Coerce(float),
        vol.Optional("max_temp"): vol.Coerce(float),
        vol.Optional("cloud_svc", default="lennox"): cv.string,
    }
)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Import a YAML climate platform entry into a config entry.

    YAML configuration is only read to migrate it. Once imported, the YAML lines
    can be removed.
    """
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=config
    )
    imported = (
        result["type"] is FlowResultType.CREATE_ENTRY
        or result.get("reason") == "already_configured"
    )
    if imported:
        # A failed import from an earlier start must not linger once one works.
        for reason in IMPORT_FAILURE_REASONS:
            ir.async_delete_issue(
                hass, DOMAIN, f"deprecated_yaml_import_failed_{reason}"
            )
    if result["type"] is FlowResultType.ABORT and result["reason"] != "already_configured":
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"deprecated_yaml_import_failed_{result['reason']}",
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="yaml_import_failed",
            translation_placeholders={"reason": result["reason"]},
        )
        return
    ir.async_create_issue(
        hass,
        DOMAIN,
        "deprecated_yaml",
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LennoxConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add a climate entity for every enabled zone of the account."""
    limits: dict[str, dict[str, float]] = entry.data.get(CONF_ZONE_LIMITS, {})
    entities = []
    for coordinator in entry.runtime_data.coordinators:
        for zone in enabled_zones(coordinator):
            # Limits set in the options apply to every zone and win over the
            # per-zone limits imported from YAML.
            zone_limits = limits.get(zone_unique_id(coordinator, zone), {})
            min_temp = entry.options.get(CONF_MIN_TEMP, zone_limits.get(CONF_MIN_TEMP))
            max_temp = entry.options.get(CONF_MAX_TEMP, zone_limits.get(CONF_MAX_TEMP))
            entities.append(
                LennoxClimate(
                    coordinator,
                    zone,
                    zone_name(entry, coordinator, zone),
                    min_temp,
                    max_temp,
                )
            )
    async_add_entities(entities)


class LennoxClimate(CoordinatorEntity[LennoxCoordinator], ClimateEntity):
    """Class for a Lennox iComfort WiFi thermostat zone."""

    _attr_supported_features = SUPPORT_FLAGS
    _attr_hvac_modes = HVAC_MODES
    _attr_fan_modes = FAN_MODES
    _attr_has_entity_name = False

    def __init__(
        self,
        coordinator: LennoxCoordinator,
        zone: int,
        name: str,
        min_temp: float | None,
        max_temp: float | None,
    ) -> None:
        """Initialize the climate device."""
        super().__init__(coordinator)
        self._zone = zone
        self._attr_name = name
        self._min_temp = min_temp
        self._max_temp = max_temp
        # Same unique id as the original integration: <gateway serial>z<zone>.
        self._attr_unique_id = f"{coordinator.system.gateway_sn}z{zone}"
        self._attr_device_info = zone_device_info(coordinator, zone, name)

    @property
    def _status(self) -> ZoneStatus | None:
        return (self.coordinator.data or {}).get(self._zone)

    @property
    def available(self) -> bool:
        """Return True if the zone is present and the cloud can reach the thermostat.

        The cloud keeps serving the last values it received while a thermostat is
        offline, so a sustained connection status of BAD is treated as unavailable
        (see LennoxCoordinator.zone_connected for the grace period).
        """
        return (
            super().available
            and self._status is not None
            and self.coordinator.zone_connected(self._zone)
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return device specific state attributes."""
        status = self._status
        if status is None:
            return {"system_waiting": False}
        limits = self.coordinator.limits
        return {
            "system_waiting": status.system_status == 3,
            # Diagnostics reported by the cloud
            "connection_status": status.connection_status,
            "program_schedule_mode": status.program_schedule_mode,
            "program_schedule_selection": status.program_schedule_selection,
            "schedule_name": status.schedule_name,
            # Whether the thermostat itself has confirmed the last change.
            "last_change": self.coordinator.change_status.get(self._zone),
            "heat_min": limits.heat_low if limits else None,
            "heat_max": limits.heat_high if limits else None,
            "cool_min": limits.cool_low if limits else None,
            "cool_max": limits.cool_high if limits else None,
            # DateTime_Mark is local wall time labelled UTC; it is converted to UTC
            # using GMT_To_Local from the same response. It is unknown whether the
            # cloud adjusts GMT_To_Local for daylight saving time, so this value
            # may be an hour off during part of the year.
            "last_reported": (
                status.last_reported.isoformat() if status.last_reported else None
            ),
        }

    @property
    def native_temperature_unit(self) -> str:
        """Return the unit of measurement."""
        status = self._status
        return TEMP_UNITS[status.temperature_units if status else 0]

    def _temp_range(self) -> tuple[float, float]:
        """Return the range of the dial.

        The thermostat's own limits for the current mode. Limits set in the options
        or imported from YAML are only used until those have been read.
        """
        limits, status = self.coordinator.limits, self._status
        if limits is None or status is None:
            low = super().min_temp if self._min_temp is None else self._min_temp
            high = super().max_temp if self._max_temp is None else self._max_temp
        else:
            low, high = limits.range_for(status.op_mode)
        if status is None:
            return low, high
        return safe_range(low, high, status.op_mode, status.temperature_units)

    @property
    def min_temp(self) -> float:
        """Return the minimum temperature."""
        return self._temp_range()[0]

    @property
    def max_temp(self) -> float:
        """Return the maximum temperature."""
        return self._temp_range()[1]

    @property
    def native_target_temperature(self) -> float | None:
        """Return the temperature we try to reach."""
        status = self._status
        if status is None:
            return None
        if status.op_mode in (1, 4):
            return status.heat_set_point
        if status.op_mode == 2:
            return status.cool_set_point
        return None

    @property
    def native_current_temperature(self) -> float | None:
        """Return the current temperature."""
        status = self._status
        return status.indoor_temperature if status else None

    @property
    def native_target_temperature_high(self) -> float | None:
        """Return the highbound target temperature we try to reach."""
        status = self._status
        if status is not None and status.op_mode == 3:
            return max(status.heat_set_point, status.cool_set_point)
        return None

    @property
    def native_target_temperature_low(self) -> float | None:
        """Return the lowbound target temperature we try to reach."""
        status = self._status
        if status is not None and status.op_mode == 3:
            return min(status.heat_set_point, status.cool_set_point)
        return None

    @property
    def current_humidity(self) -> float | None:
        """Return the current humidity."""
        status = self._status
        return status.indoor_humidity if status else None

    @property
    def hvac_mode(self) -> HVACMode | None:
        """Return the current hvac operation mode."""
        status = self._status
        if status is None:
            return None
        if status.op_mode == 4:
            return HVACMode.HEAT
        return HVAC_MODES[status.op_mode] if 0 <= status.op_mode < len(HVAC_MODES) else None

    @property
    def hvac_action(self) -> HVACAction | None:
        """Return the current hvac state/action."""
        status = self._status
        if status is None:
            return None
        if status.system_status == 3:
            return HVACAction.IDLE
        if 0 <= status.system_status < len(HVAC_ACTIONS):
            return HVAC_ACTIONS[status.system_status]
        return None

    @property
    def preset_modes(self) -> list[str]:
        """Return none (manual), away and the thermostat's own programs."""
        status = self._status
        programs = [p.name for p in status.programs] if status else []
        return [PRESET_NONE, PRESET_AWAY, *programs]

    @property
    def preset_mode(self) -> str | None:
        """Return away, the running program, or none in manual mode."""
        status = self._status
        if status is None:
            return None
        if status.away_mode == 1:
            return PRESET_AWAY
        if status.program_schedule_mode == PROGRAM_MODE_MANUAL:
            return PRESET_NONE
        return status.running_program

    @property
    def fan_mode(self) -> str | None:
        """Return the current fan mode."""
        status = self._status
        if status is None or not 0 <= status.fan_mode < len(FAN_MODES):
            return None
        return FAN_MODES[status.fan_mode]

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set new target temperature(s)."""
        temperature = kwargs.get(ATTR_TEMPERATURE)
        low = kwargs.get(ATTR_TARGET_TEMP_LOW)
        high = kwargs.get(ATTR_TARGET_TEMP_HIGH)
        async with self.coordinator.current_settings(self._zone, "temperature") as status:
            if status is None or status.away_mode:
                return
            heat, cool = status.heat_set_point, status.cool_set_point

            if temperature is not None and status.op_mode != 3:
                if status.op_mode == 2:
                    cool = temperature
                elif status.op_mode in (1, 4):
                    heat = temperature
            elif low is not None or high is not None:
                values = [v for v in (low, high) if v is not None]
                if low is not None and high is not None:
                    heat, cool = min(values), max(values)
                elif low is not None:
                    heat = low
                else:
                    cool = high
            # The dial has one range, but heat and cool have limits of their own.
            problem = safety_problem(heat, cool, status.temperature_units)
            if problem is None and (limits := self.coordinator.limits):
                problem = limits.problem(heat, cool, status.op_mode)
            if problem is not None:
                raise ServiceValidationError(f"Nothing was changed: {problem}")
            await self.coordinator.async_write_settings(
                status, heat_set_point=heat, cool_set_point=cool
            )

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set new fan mode."""
        async with self.coordinator.current_settings(self._zone, "fan") as status:
            if status is None or status.away_mode:
                return
            await self.coordinator.async_write_settings(
                status, fan_mode=FAN_MODES.index(fan_mode)
            )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set new hvac operation mode."""
        async with self.coordinator.current_settings(self._zone, "mode") as status:
            if status is None or status.away_mode:
                return
            await self.coordinator.async_write_settings(
                status, op_mode=HVAC_MODES.index(hvac_mode)
            )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set away mode, run a program, or go to manual mode.

        Choosing none while away only ends away mode, so coming home does not also
        stop the program. Choosing it again stops the program.
        """
        async with self.coordinator.current_settings(self._zone, "program") as status:
            if status is None:
                return
            if preset_mode == PRESET_AWAY:
                await self.coordinator.async_set_away(True)
            elif preset_mode != PRESET_NONE:
                await self.coordinator.async_run_program(status, preset_mode)
            elif status.away_mode:
                await self.coordinator.async_set_away(False)
            else:
                await self.coordinator.async_run_manual(status)
