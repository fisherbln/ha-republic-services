"""Config flow for Republic Services."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.network import NoURLAvailableError, get_url

from .api import RepublicApiError, RepublicAuthError
from .const import CONF_ACCOUNT_ID, CONF_REFRESH_TOKEN, CONF_WEBHOOK_ID, DOMAIN
from .discovery import async_discover
from .reconnect import build_bookmarklet

_LOGGER = logging.getLogger(__name__)


class RepublicConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Republic Services."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return RepublicOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            session = async_get_clientsession(self.hass)
            token = user_input[CONF_REFRESH_TOKEN].strip()
            try:
                rotated, data = await async_discover(session, token)
            except RepublicAuthError:
                errors["base"] = "invalid_auth"
            except RepublicApiError as err:
                _LOGGER.warning("Republic Services setup failed: %s", err)
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(str(data[CONF_ACCOUNT_ID]))
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Republic Services ({data.get('address_line1') or data[CONF_ACCOUNT_ID]})",
                    data={CONF_REFRESH_TOKEN: rotated, **data},
                )

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_REFRESH_TOKEN): str}),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            session = async_get_clientsession(self.hass)
            token = user_input[CONF_REFRESH_TOKEN].strip()
            try:
                rotated, data = await async_discover(session, token)
            except RepublicAuthError:
                errors["base"] = "invalid_auth"
            except RepublicApiError as err:
                _LOGGER.warning("Republic Services re-auth failed: %s", err)
                errors["base"] = "cannot_connect"
            else:
                if str(data[CONF_ACCOUNT_ID]) != str(entry.data[CONF_ACCOUNT_ID]):
                    errors["base"] = "wrong_account"
                else:
                    return self.async_update_reload_and_abort(
                        entry,
                        data={**entry.data, **data, CONF_REFRESH_TOKEN: rotated},
                    )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_REFRESH_TOKEN): str}),
            errors=errors,
        )


class RepublicOptionsFlow(OptionsFlow):
    """'Configure' page: shows this install's personal Reconnect bookmarklet."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=dict(self.config_entry.options))

        webhook_id = self.config_entry.data.get(CONF_WEBHOOK_ID)
        if not webhook_id:
            # Set up at the next start; nothing to show yet.
            return self.async_abort(reason="not_ready")
        try:
            # The bookmarklet runs on an HTTPS page, so it can only reach an
            # HTTPS Home Assistant URL (an http:// one is blocked as mixed content).
            ha_url = get_url(
                self.hass,
                allow_internal=False,
                require_ssl=True,
                prefer_external=True,
            )
        except NoURLAvailableError:
            return self.async_abort(reason="no_url")

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({}),
            description_placeholders={
                "bookmarklet": build_bookmarklet(ha_url, webhook_id),
                "ha_url": ha_url,
            },
        )
