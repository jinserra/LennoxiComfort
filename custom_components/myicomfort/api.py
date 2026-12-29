"""Async client for the Lennox iComfort / AirEase Comfort Sync cloud API.

Based on the ``myicomfort`` library (MIT License) by Jacob Southard
(github.com/thevoltagesource/myicomfort), which is based on the work of
Jerome Avondo (github.com/ut666). This version is asynchronous, applies request
timeouts, reports typed errors, and returns all zones of a system from a single
status request.

Cloud API notes (from the library and observed responses):
  Pref_Temp_Units: 0 = F, 1 = C
  Operation_Mode:  0 = off, 1 = heat, 2 = cool, 3 = heat/cool, 4 = emergency heat
  Fan_Mode:        0 = auto, 1 = on, 2 = circulate
  System_Status:   0 = idle, 1 = heating, 2 = cooling, 3 = system waiting
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import re
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

LENNOX_SERVICE_URL = "https://services.myicomfort.com/DBAcessService.svc/"
AIREASE_SERVICE_URL = "https://services.mycomfortsync.com/DBAcessService.svc/"

SERVICE_URLS = {"lennox": LENNOX_SERVICE_URL, "airease": AIREASE_SERVICE_URL}

DEFAULT_TIMEOUT = 15

# Fixed safety limits in degrees F. Nothing outside them is ever sent, whatever the
# cloud, the configuration or an automation says.
SAFE_HEAT_LOW_F = 40.0
SAFE_HEAT_HIGH_F = 80.0
SAFE_COOL_LOW_F = 60.0
SAFE_COOL_HIGH_F = 90.0

# Program_Schedule_Mode. The selection is reported in both modes.
PROGRAM_MODE_MANUAL = "0"
PROGRAM_MODE_ON = "1"
# Names with a meaning of their own in the preset list or the program selector.
RESERVED_PROGRAM_NAMES = ("none", "away", "manual")

_DOTNET_DATE = re.compile(r"/Date\((-?\d+)([+-]\d{4})?\)/")


class LennoxICloudError(Exception):
    """Base error for the Lennox cloud API."""


class AuthError(LennoxICloudError):
    """The cloud rejected the username or password."""


class CannotConnect(LennoxICloudError):
    """The cloud could not be reached or returned an error."""


@dataclass(frozen=True)
class System:
    """A gateway (system) on the account."""

    index: int
    gateway_sn: str
    name: str | None
    status: str | None
    firmware: str | None


@dataclass(frozen=True)
class Program:
    """A program (schedule) stored on the thermostat."""

    number: int
    name: str


@dataclass(frozen=True)
class ProgramSettings:
    """The values the cloud reports for a program.

    The cloud gives one set per program, without times. A program can have several
    periods, and it is unknown which one these values belong to.
    """

    heat_set_point: float
    cool_set_point: float
    fan_mode: int


def _safety_limits(unit: int) -> tuple[float, float, float, float]:
    """Return the lowest and highest heat, then cool, set point in a unit."""
    limits = (SAFE_HEAT_LOW_F, SAFE_HEAT_HIGH_F, SAFE_COOL_LOW_F, SAFE_COOL_HIGH_F)
    if unit == 1:
        return tuple((value - 32) / 1.8 for value in limits)
    return limits


def safety_problem(heat: float, cool: float, unit: int) -> str | None:
    """Return why set points break the safety limits, or None if they do not.

    Both are checked in every mode, because every write sends both.
    """
    heat_low, heat_high, cool_low, cool_high = _safety_limits(unit)
    # Written so that NaN fails every check.
    if not heat >= heat_low:
        return f"heat to {heat:g} is below the safety limit of {heat_low:.3g}"
    if not heat <= heat_high:
        return f"heat to {heat:g} is above the safety limit of {heat_high:.3g}"
    if not cool >= cool_low:
        return f"cool to {cool:g} is below the safety limit of {cool_low:.3g}"
    if not cool <= cool_high:
        return f"cool to {cool:g} is above the safety limit of {cool_high:.3g}"
    return None


def _require_safe(heat: float, cool: float, unit: int) -> None:
    if problem := safety_problem(heat, cool, unit):
        raise LennoxICloudError(problem)


def safe_range(low: float, high: float, op_mode: int, unit: int) -> tuple[float, float]:
    """Narrow the range of the dial in a mode to the safety limits."""
    heat_low, heat_high, cool_low, cool_high = _safety_limits(unit)
    if op_mode == 2:
        return max(low, cool_low), min(high, cool_high)
    if op_mode in (1, 4):
        return max(low, heat_low), min(high, heat_high)
    return max(low, heat_low), min(high, cool_high)


@dataclass(frozen=True)
class SetPointLimits:
    """The set points the thermostat accepts."""

    heat_low: float
    heat_high: float
    cool_low: float
    cool_high: float
    dead_band: float

    def range_for(self, op_mode: int) -> tuple[float, float]:
        """Return the lowest and highest set point that can be used in a mode."""
        if op_mode in (1, 4):
            return self.heat_low, self.heat_high
        if op_mode == 2:
            return self.cool_low, self.cool_high
        return self.heat_low, self.cool_high

    def problem(self, heat: float, cool: float, op_mode: int = 3) -> str | None:
        """Return why the set points are not acceptable, or None if they are.

        In a heat-only or cool-only mode just the set point in use is checked.
        """
        # Written so that NaN fails every check.
        if op_mode != 2 and not self.heat_low <= heat <= self.heat_high:
            return f"heat to {heat:g} is outside {self.heat_low:g} to {self.heat_high:g}"
        if op_mode not in (1, 4) and not self.cool_low <= cool <= self.cool_high:
            return f"cool to {cool:g} is outside {self.cool_low:g} to {self.cool_high:g}"
        if op_mode not in (1, 2, 4) and not cool - heat >= self.dead_band:
            return f"heat to {heat:g} and cool to {cool:g} are less than {self.dead_band:g} apart"
        return None


@dataclass(frozen=True)
class ZoneStatus:
    """Current status and settings of one zone."""

    gateway_sn: str
    zone: int
    name: str | None
    system_status: int
    op_mode: int
    fan_mode: int
    away_mode: int
    temperature_units: int
    indoor_temperature: float
    indoor_humidity: float
    heat_set_point: float
    cool_set_point: float
    connection_status: str | None
    last_reported: datetime | None
    program_schedule_selection: int | None
    program_schedule_mode: str | None
    programs: tuple[Program, ...] = ()
    zone_enabled: bool = True

    @property
    def schedule_name(self) -> str | None:
        """Return the name of the selected program, whether or not it is running."""
        for program in self.programs:
            if program.number == self.program_schedule_selection:
                return program.name
        return None

    @property
    def running_program(self) -> str | None:
        """Return the name of the program that is running, None in manual mode."""
        if self.program_schedule_mode != PROGRAM_MODE_ON:
            return None
        return self.schedule_name


def parse_dotnet_date(value: Any, gmt_to_local: Any) -> datetime | None:
    """Convert a WCF ``/Date(ms+0000)/`` stamp to an aware UTC datetime.

    Observed behaviour: the epoch value is the thermostat's *local* wall-clock
    time labelled as UTC, and ``GMT_To_Local`` is the offset in seconds (negative
    west of Greenwich). Real UTC is therefore ``epoch - GMT_To_Local``. It is not
    known whether ``GMT_To_Local`` follows daylight saving time, so treat the
    result as informational.
    """
    if not isinstance(value, str):
        return None
    match = _DOTNET_DATE.fullmatch(value)
    if match is None:
        return None
    try:
        offset = int(gmt_to_local)
    except (TypeError, ValueError):
        offset = 0
    seconds = int(match.group(1)) / 1000 - offset
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def parse_programs(schedules: Any) -> tuple[Program, ...]:
    """Return the thermostat's programs from the cloud's ``0|Name^1|Name^...`` string.

    Names are what the user picks from, so a repeated or reserved name gets the
    program number added.
    """
    if not isinstance(schedules, str):
        return ()
    programs: list[Program] = []
    numbers: set[int] = set()
    taken = set(RESERVED_PROGRAM_NAMES)
    for entry in schedules.split("^"):
        raw_number, separator, name = entry.partition("|")
        number, name = _optional_int(raw_number), name.strip()
        if not separator or number is None or number in numbers or not name:
            continue
        if name.lower() in taken:
            name = f"{name} (program {number})"
        numbers.add(number)
        taken.add(name.lower())
        programs.append(Program(number, name))
    return tuple(programs)


def _parse_zone(raw: dict[str, Any]) -> ZoneStatus:
    """Build a ZoneStatus from one tStatInfo entry."""
    try:
        return ZoneStatus(
            gateway_sn=str(raw["GatewaySN"]),
            zone=int(raw["Zone_Number"]),
            name=raw.get("Zone_Name"),
            system_status=int(raw["System_Status"]),
            op_mode=int(raw["Operation_Mode"]),
            fan_mode=int(raw["Fan_Mode"]),
            away_mode=int(raw["Away_Mode"]),
            temperature_units=int(raw["Pref_Temp_Units"]),
            indoor_temperature=float(raw["Indoor_Temp"]),
            indoor_humidity=float(raw["Indoor_Humidity"]),
            heat_set_point=float(raw["Heat_Set_Point"]),
            cool_set_point=float(raw["Cool_Set_Point"]),
            connection_status=raw.get("ConnectionStatus"),
            last_reported=parse_dotnet_date(
                raw.get("DateTime_Mark"), raw.get("GMT_To_Local")
            ),
            program_schedule_selection=_optional_int(
                raw.get("Program_Schedule_Selection")
            ),
            program_schedule_mode=_optional_str(raw.get("Program_Schedule_Mode")),
            programs=parse_programs(raw.get("Schedule_Name")),
            zone_enabled=str(raw.get("Zone_Enabled", 1)) != "0",
        )
    except (KeyError, TypeError, ValueError) as err:
        raise LennoxICloudError(f"Unexpected zone data: {err!r}") from err


def _optional_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _optional_str(value: Any) -> str | None:
    return None if value is None else str(value)


class LennoxICloudClient:
    """Client for the Lennox iComfort / AirEase Comfort Sync cloud."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str,
        service: str = "lennox",
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        """Initialise the client."""
        self._session = session
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        self._auth_header = {"Authorization": f"Basic {token}"}
        self._username = username
        self._base_url = SERVICE_URLS.get(service.lower(), LENNOX_SERVICE_URL)
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        # Temperature unit requested per gateway; learned from the thermostat.
        self._units: dict[str, int] = {}

    async def _request(
        self,
        method: str,
        endpoint: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Send a request and return the decoded JSON body."""
        try:
            async with self._session.request(
                method,
                self._base_url + endpoint,
                params=params,
                json=json,
                headers={**self._auth_header, **(headers or {})},
                timeout=self._timeout,
            ) as resp:
                if resp.status == 401:
                    raise AuthError("Username or password incorrect")
                if resp.status != 200:
                    raise CannotConnect(f"Cloud service returned HTTP {resp.status}")
                return await resp.json(content_type=None)
        except LennoxICloudError:
            raise
        # aiohttp errors can carry the request headers (the login) and the URL (the
        # serial number or username), so only the error type may reach the logs.
        except (aiohttp.ClientError, TimeoutError) as err:
            raise CannotConnect(
                f"Cannot reach cloud service: {type(err).__name__}"
            ) from None
        except ValueError as err:
            raise CannotConnect(
                f"Invalid response from cloud service: {type(err).__name__}"
            ) from None

    async def async_get_systems(self) -> list[System]:
        """Return the systems (gateways) on the account."""
        data = await self._request(
            "GET", "GetSystemsInfo", params={"UserId": self._username}
        )
        systems = data.get("Systems") if isinstance(data, dict) else None
        if not isinstance(systems, list):
            raise LennoxICloudError("Unexpected system data")
        result = []
        for index, raw in enumerate(systems):
            try:
                result.append(
                    System(
                        index=index,
                        gateway_sn=str(raw["Gateway_SN"]),
                        name=raw.get("System_Name"),
                        status=raw.get("Status"),
                        firmware=raw.get("Firmware_Ver"),
                    )
                )
            except (KeyError, TypeError) as err:
                raise LennoxICloudError(f"Unexpected system data: {err!r}") from err
        return result

    async def _fetch_zones(self, gateway_sn: str, unit: int) -> list[ZoneStatus]:
        data = await self._request(
            "GET",
            "GetTStatInfoList",
            params={"gatewaysn": gateway_sn, "TempUnit": unit},
        )
        zones = data.get("tStatInfo") if isinstance(data, dict) else None
        if not isinstance(zones, list):
            raise LennoxICloudError("Unexpected status data")
        return [_parse_zone(raw) for raw in zones]

    async def async_get_status(self, gateway_sn: str) -> list[ZoneStatus]:
        """Return the status of every zone on a system.

        The cloud returns temperatures in the unit requested, so the first call
        for a gateway may need a second request once the thermostat's preferred
        unit is known. The unit is remembered afterwards.
        """
        unit = self._units.get(gateway_sn, 0)
        zones = await self._fetch_zones(gateway_sn, unit)
        preferred = zones[0].temperature_units if zones else unit
        if preferred != unit:
            self._units[gateway_sn] = preferred
            zones = await self._fetch_zones(gateway_sn, preferred)
        else:
            self._units[gateway_sn] = unit
        return zones

    async def async_set_tstat(
        self,
        gateway_sn: str,
        zone: int,
        *,
        heat_set_point: float,
        cool_set_point: float,
        fan_mode: int,
        op_mode: int,
        temperature_units: int,
    ) -> None:
        """Push set points and modes for one zone.

        The cloud expects the full set of values on every write.
        """
        _require_safe(heat_set_point, cool_set_point, temperature_units)
        await self._request(
            "PUT",
            "SetTStatInfo",
            json={
                "Cool_Set_Point": cool_set_point,
                "Heat_Set_Point": heat_set_point,
                "Fan_Mode": fan_mode,
                "Operation_Mode": op_mode,
                "Pref_Temp_Units": temperature_units,
                "Zone_Number": zone,
                "GatewaySN": gateway_sn,
            },
            headers={
                "contentType": "application/x-www-form-urlencoded",
                "requestContentType": "application/json; charset=utf-8",
            },
        )

    async def async_get_program(
        self, gateway_sn: str, number: int, unit: int
    ) -> ProgramSettings:
        """Return the values the cloud reports for one program."""
        data = await self._request(
            "GET",
            "GetProgramInfo",
            params={"gatewaysn": gateway_sn, "ScheduleNum": number, "TempUnit": unit},
        )
        # An unknown program comes back as HTTP 200 with zeros and no ReturnStatus.
        # Those zeros must never be sent to the thermostat.
        if (
            not isinstance(data, dict)
            or data.get("ReturnStatus") != "SUCCESS"
            or _optional_int(data.get("ScheduleNum")) != number
        ):
            raise LennoxICloudError(f"No data for program {number}")
        try:
            return ProgramSettings(
                heat_set_point=float(data["Heat_Set_Point"]),
                cool_set_point=float(data["Cool_Set_Point"]),
                fan_mode=int(data["Fan_Mode"]),
            )
        except (KeyError, TypeError, ValueError) as err:
            raise LennoxICloudError(f"Unexpected program data: {err!r}") from err

    async def async_get_limits(self, gateway_sn: str, unit: int) -> SetPointLimits:
        """Return the set point limits of the thermostat."""
        data = await self._request(
            "GET", "GetGatewayInfo", params={"gatewaysn": gateway_sn, "TempUnit": unit}
        )
        if not isinstance(data, dict) or data.get("ReturnStatus") != "SUCCESS":
            raise LennoxICloudError("No temperature limits received")
        try:
            limits = SetPointLimits(
                heat_low=float(data["Heat_Set_Point_Low_Limit"]),
                heat_high=float(data["Heat_Set_Point_High_Limit"]),
                cool_low=float(data["Cool_Set_Point_Low_Limit"]),
                cool_high=float(data["Cool_Set_Point_High_Limit"]),
                dead_band=float(data["Heat_Cool_Dead_Band"]),
            )
        except (KeyError, TypeError, ValueError) as err:
            raise LennoxICloudError(f"Unexpected temperature limits: {err!r}") from err
        # All zeros is how the cloud answers when it has no data.
        if not (
            limits.heat_low < limits.heat_high
            and limits.cool_low < limits.cool_high
            and limits.dead_band >= 0
        ):
            raise LennoxICloudError("Unusable temperature limits received")
        return limits

    async def async_set_program(
        self,
        gateway_sn: str,
        zone: int,
        *,
        program_mode: str,
        program: int,
        heat_set_point: float,
        cool_set_point: float,
        fan_mode: int,
        op_mode: int,
        temperature_units: int,
    ) -> None:
        """Run a program, or go to manual mode with the given values."""
        _require_safe(heat_set_point, cool_set_point, temperature_units)
        data = await self._request(
            "PUT",
            "SetProgramInfoNew",
            json={
                "Cool_Set_Point": cool_set_point,
                "Heat_Set_Point": heat_set_point,
                "Fan_Mode": fan_mode,
                "Operation_Mode": op_mode,
                "Pref_Temp_Units": temperature_units,
                "Program_Schedule_Mode": program_mode,
                "Program_Schedule_Selection": program,
                "Zone_Number": zone,
                "GatewaySN": gateway_sn,
            },
            headers={
                "contentType": "application/x-www-form-urlencoded",
                "requestContentType": "application/json; charset=utf-8",
            },
        )
        result = data.get("ReturnStatus") if isinstance(data, dict) else None
        # Observed on a successful switch: 1. Reads answer SUCCESS instead.
        if result is not None and str(result) not in ("1", "SUCCESS"):
            raise LennoxICloudError("The cloud refused the program change")

    async def async_set_away(self, gateway_sn: str, away: bool) -> None:
        """Turn away mode on or off for a system."""
        await self._request(
            "PUT",
            "SetAwayModeNew",
            params={"gatewaysn": gateway_sn, "awaymode": int(away)},
        )
