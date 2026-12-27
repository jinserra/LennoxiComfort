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
    schedule_name: str | None
    zone_enabled: bool = True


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


def parse_active_schedule_name(schedules: Any, selection: Any) -> str | None:
    """Return the name of the selected program schedule, if it can be determined.

    The cloud sends all schedules in one string, e.g. ``1|Name^2|Name^...``;
    ``Program_Schedule_Selection`` is assumed to be the id of the active one.
    That mapping has not been confirmed against live data.
    """
    if not isinstance(schedules, str) or selection is None:
        return None
    for entry in schedules.split("^"):
        schedule_id, separator, name = entry.partition("|")
        if separator and schedule_id.strip() == str(selection):
            return name.strip() or None
    return None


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
            schedule_name=parse_active_schedule_name(
                raw.get("Schedule_Name"), raw.get("Program_Schedule_Selection")
            ),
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

    async def async_set_away(self, gateway_sn: str, away: bool) -> None:
        """Turn away mode on or off for a system."""
        await self._request(
            "PUT",
            "SetAwayModeNew",
            params={"gatewaysn": gateway_sn, "awaymode": int(away)},
        )
