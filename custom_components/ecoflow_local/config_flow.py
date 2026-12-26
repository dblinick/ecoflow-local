"""Config flow for EcoFlow Local."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback

from .const import (
    CONF_ALLOWED_IPS,
    CONF_ENABLE_EXTRA_BATTERY,
    CONF_PORT,
    DEFAULT_ALLOWED_IPS,
    DEFAULT_ENABLE_EXTRA_BATTERY,
    DEFAULT_PORT,
    DOMAIN,
)
from .mqtt_server import parse_allowed_networks


def _validate_allowed_ips(raw: str) -> str:
    """Validate comma-separated IP/CIDR allowlist text and normalize spacing."""
    networks = parse_allowed_networks(raw)
    return ", ".join(str(net) for net in networks)


class EcoFlowLocalConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for EcoFlow Local."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow handler for an existing config entry."""
        return EcoFlowLocalOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            port = int(user_input[CONF_PORT])
            raw_ips = str(user_input.get(CONF_ALLOWED_IPS, DEFAULT_ALLOWED_IPS))
            try:
                allowed_ips = _validate_allowed_ips(raw_ips)
            except ValueError:
                errors[CONF_ALLOWED_IPS] = "invalid_allowed_ips"
            else:
                await self.async_set_unique_id(f"ecoflow_local_{port}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"EcoFlow Local (:{port})",
                    data={
                        CONF_PORT: port,
                        CONF_ALLOWED_IPS: allowed_ips,
                        CONF_ENABLE_EXTRA_BATTERY: bool(
                            user_input.get(
                                CONF_ENABLE_EXTRA_BATTERY,
                                DEFAULT_ENABLE_EXTRA_BATTERY,
                            )
                        ),
                    },
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_PORT, default=DEFAULT_PORT): vol.All(
                    vol.Coerce(int), vol.Range(min=1024, max=65535)
                ),
                vol.Optional(
                    CONF_ALLOWED_IPS,
                    default=DEFAULT_ALLOWED_IPS,
                ): str,
                vol.Optional(
                    CONF_ENABLE_EXTRA_BATTERY,
                    default=DEFAULT_ENABLE_EXTRA_BATTERY,
                ): bool,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)


class EcoFlowLocalOptionsFlow(OptionsFlow):
    """Handle options updates for an existing EcoFlow Local entry."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        current_ips = self.config_entry.options.get(
            CONF_ALLOWED_IPS,
            self.config_entry.data.get(CONF_ALLOWED_IPS, DEFAULT_ALLOWED_IPS),
        )
        current_extra = bool(
            self.config_entry.options.get(
                CONF_ENABLE_EXTRA_BATTERY,
                self.config_entry.data.get(
                    CONF_ENABLE_EXTRA_BATTERY, DEFAULT_ENABLE_EXTRA_BATTERY
                ),
            )
        )

        if user_input is not None:
            raw_ips = str(user_input.get(CONF_ALLOWED_IPS, DEFAULT_ALLOWED_IPS))
            try:
                allowed_ips = _validate_allowed_ips(raw_ips)
            except ValueError:
                errors[CONF_ALLOWED_IPS] = "invalid_allowed_ips"
            else:
                return self.async_create_entry(
                    title="",
                    data={
                        CONF_ALLOWED_IPS: allowed_ips,
                        CONF_ENABLE_EXTRA_BATTERY: bool(
                            user_input.get(CONF_ENABLE_EXTRA_BATTERY, current_extra)
                        ),
                    },
                )

        schema = vol.Schema(
            {
                vol.Optional(CONF_ALLOWED_IPS, default=current_ips): str,
                vol.Optional(CONF_ENABLE_EXTRA_BATTERY, default=current_extra): bool,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
