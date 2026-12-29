"""Program selector for Lennox iComfort / AirEase Comfort Sync thermostat zones."""

from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import LennoxConfigEntry
from .api import PROGRAM_MODE_MANUAL
from .coordinator import LennoxCoordinator, LennoxProgramCoordinator
from .entity import LennoxZoneEntity, enabled_zones, zone_name

OPTION_MANUAL = "manual"
FAN_MODES = {0: "auto", 1: "on", 2: "circulate"}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LennoxConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add a program selector for every enabled zone that has programs."""
    data = entry.runtime_data
    async_add_entities(
        LennoxProgramSelect(
            coordinator, programs, zone, zone_name(entry, coordinator, zone)
        )
        for coordinator, programs in zip(
            data.coordinators, data.program_coordinators, strict=True
        )
        for zone, status in enabled_zones(coordinator).items()
        if status.programs
    )


class LennoxProgramSelect(LennoxZoneEntity, SelectEntity):
    """Choose the program a zone runs, or manual mode."""

    def __init__(
        self,
        coordinator: LennoxCoordinator,
        programs: LennoxProgramCoordinator,
        zone: int,
        name: str,
    ) -> None:
        """Initialise the selector."""
        super().__init__(coordinator, zone, name, "program")
        self._programs = programs

    async def async_added_to_hass(self) -> None:
        """Also update when the program values have been read."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self._programs.async_add_listener(self.async_write_ha_state)
        )

    @property
    def options(self) -> list[str]:
        """Return manual mode and the thermostat's own programs."""
        status = self._status
        programs = status.programs if status else ()
        return [OPTION_MANUAL, *(program.name for program in programs)]

    @property
    def current_option(self) -> str | None:
        """Return the running program. Away mode does not change it."""
        status = self._status
        if status is None:
            return None
        if status.program_schedule_mode == PROGRAM_MODE_MANUAL:
            return OPTION_MANUAL
        return status.running_program

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the values the cloud reports for each program."""
        status = self._status
        values = self._programs.data or {}
        return {
            "programs": {
                program.name: {
                    "heat_to": values[program.number].heat_set_point,
                    "cool_to": values[program.number].cool_set_point,
                    "fan_mode": FAN_MODES.get(values[program.number].fan_mode),
                }
                for program in (status.programs if status else ())
                if program.number in values
            }
        }

    async def async_select_option(self, option: str) -> None:
        """Run a program or go to manual mode."""
        async with self.coordinator.current_settings(self._zone, "program") as status:
            if status is None:
                return
            if status.away_mode:
                # Unlike the preset, this does not show away mode, so do not end it
                # silently: an automation could heat an empty house.
                raise HomeAssistantError("Away mode is on. Turn it off first.")
            if option == OPTION_MANUAL:
                await self.coordinator.async_run_manual(status)
            else:
                await self.coordinator.async_run_program(status, option)
