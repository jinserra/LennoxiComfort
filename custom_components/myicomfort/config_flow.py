"""Config flow for the Lennox iComfort / AirEase Comfort Sync integration."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
)

from . import LennoxConfigEntry
from .api import AuthError, CannotConnect, LennoxICloudClient, LennoxICloudError, System
from .const import (
    CONF_MAX_TEMP,
    CONF_MIN_TEMP,
    CONF_SCAN_INTERVAL,
    CONF_SERVICE,
    CONF_ZONE_LIMITS,
    CONF_ZONE_NAMES,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    SERVICE_LENNOX,
    SERVICE_TITLES,
    SERVICES,
)

_LOGGER = logging.getLogger(__name__)

_IMPORT_LOCK = "import_lock"

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Required(CONF_SERVICE, default=SERVICE_LENNOX): SelectSelector(
            SelectSelectorConfig(
                options=SERVICES, translation_key=CONF_SERVICE, mode="dropdown"
            )
        ),
    }
)


def _unique_id(service: str, username: str) -> str:
    return f"{service.lower()}:{username.strip().lower()}"


def _title(service: str) -> str:
    return SERVICE_TITLES.get(service, SERVICE_TITLES[SERVICE_LENNOX])


async def _validate(
    hass, username: str, password: str, service: str
) -> list[System]:
    """Log in and return the account's systems. Raises AuthError/CannotConnect."""
    client = LennoxICloudClient(
        async_get_clientsession(hass), username, password, service
    )
    systems = await client.async_get_systems()
    if not systems:
        raise LennoxICloudError("No systems found on this account")
    return systems


class LennoxConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    async def _async_check(
        self, user_input: dict[str, Any]
    ) -> tuple[list[System] | None, str | None]:
        try:
            systems = await _validate(
                self.hass,
                user_input[CONF_USERNAME],
                user_input[CONF_PASSWORD],
                user_input[CONF_SERVICE],
            )
        except AuthError:
            return None, "invalid_auth"
        except CannotConnect:
            return None, "cannot_connect"
        except LennoxICloudError:
            return None, "no_systems"
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Unexpected exception")
            return None, "unknown"
        return systems, None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(
                _unique_id(user_input[CONF_SERVICE], user_input[CONF_USERNAME])
            )
            self._abort_if_unique_id_configured()
            _, error = await self._async_check(user_input)
            if error is None:
                return self.async_create_entry(
                    title=_title(user_input[CONF_SERVICE]), data=user_input
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start re-authentication."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new password."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]}
            _, error = await self._async_check(data)
            if error is None:
                return self.async_update_reload_and_abort(entry, data=data)
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            description_placeholders={CONF_USERNAME: entry.data[CONF_USERNAME]},
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import one climate platform entry from YAML.

        Every YAML entry is one zone. Entries of the same account are merged into
        a single config entry, and the YAML names are kept for the entities.
        """
        # Concurrent imports of the same account must not race each other.
        lock = self.hass.data.setdefault(f"{DOMAIN}_{_IMPORT_LOCK}", asyncio.Lock())
        async with lock:
            data = {
                CONF_USERNAME: import_data[CONF_USERNAME],
                CONF_PASSWORD: import_data[CONF_PASSWORD],
                CONF_SERVICE: import_data.get(CONF_SERVICE, SERVICE_LENNOX).lower(),
            }
            unique_id = _unique_id(data[CONF_SERVICE], data[CONF_USERNAME])
            await self.async_set_unique_id(unique_id, raise_on_progress=False)
            existing = self.hass.config_entries.async_entry_for_domain_unique_id(
                DOMAIN, unique_id
            )

            # An entry that is already running needs no cloud login: the YAML only
            # runs again because its lines have not been removed yet.
            if existing is not None and existing.state is ConfigEntryState.LOADED:
                systems = [c.system for c in existing.runtime_data.coordinators]
            else:
                systems, error = await self._async_check(data)
                if error is not None or systems is None:
                    if existing is not None:
                        # The account is configured; a failed check now is not an
                        # import failure worth a repair issue.
                        return self.async_abort(reason="already_configured")
                    return self.async_abort(reason=error or "unknown")

            system_index = import_data.get("system", 0)
            if system_index >= len(systems):
                # Do not guess: a name or limits stored on the wrong thermostat
                # would go unnoticed.
                return self.async_abort(reason="invalid_system")
            uid = f"{systems[system_index].gateway_sn}z{import_data.get('zone', 0)}"
            names = {uid: import_data["name"]}
            limits = {
                key: import_data[key]
                for key in (CONF_MIN_TEMP, CONF_MAX_TEMP)
                if key in import_data
            }
            zone_limits = {uid: limits} if limits else {}

            if existing is not None:
                merged_names = {**names, **existing.data.get(CONF_ZONE_NAMES, {})}
                merged_limits = {**zone_limits, **existing.data.get(CONF_ZONE_LIMITS, {})}
                if merged_names != existing.data.get(CONF_ZONE_NAMES) or (
                    merged_limits != existing.data.get(CONF_ZONE_LIMITS, {})
                ):
                    self.hass.config_entries.async_update_entry(
                        existing,
                        data={
                            **existing.data,
                            CONF_ZONE_NAMES: merged_names,
                            CONF_ZONE_LIMITS: merged_limits,
                        },
                    )
                return self.async_abort(reason="already_configured")

            return self.async_create_entry(
                title=_title(data[CONF_SERVICE]),
                data={**data, CONF_ZONE_NAMES: names, CONF_ZONE_LIMITS: zone_limits},
            )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: LennoxConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return LennoxOptionsFlow()


class LennoxOptionsFlow(OptionsFlow):
    """Options: polling interval and optional temperature limits."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        errors: dict[str, str] = {}
        if user_input is not None:
            low, high = user_input.get(CONF_MIN_TEMP), user_input.get(CONF_MAX_TEMP)
            if low is not None and high is not None and low >= high:
                errors["base"] = "min_not_below_max"
            else:
                return self.async_create_entry(
                    data={k: v for k, v in user_input.items() if v is not None}
                )
        temp = NumberSelector(NumberSelectorConfig(mode=NumberSelectorMode.BOX, step=0.5))
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL,
                        max=MAX_SCAN_INTERVAL,
                        step=1,
                        unit_of_measurement="s",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(CONF_MIN_TEMP): temp,
                vol.Optional(CONF_MAX_TEMP): temp,
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input or self.config_entry.options
            ),
            errors=errors,
        )
