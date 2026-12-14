"""Config flow for Republic Services."""

from __future__ import annotations

import html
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
from homeassistant.helpers.network import NoURLAvailableError
from homeassistant.helpers.selector import (
    BooleanSelector,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import RepublicApiError, RepublicAuthError, RepublicWrongAccountError
from .const import (
    CONF_ACCOUNT_ID,
    CONF_REFRESH_TOKEN,
    CONF_SITE_ID,
    CONF_WEBHOOK_ID,
    DOMAIN,
    UI_LINKS,
)
from .discovery import async_discover
from .reconnect import (
    async_bookmark_page_link,
    async_regenerate_webhook,
    bookmarklet_ha_url,
    build_bookmarklet,
)

_LOGGER = logging.getLogger(__name__)

# Tokens are pasted into a password box so they aren't left on screen.
TOKEN_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_REFRESH_TOKEN): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        )
    }
)
CONF_REGENERATE = "regenerate"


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
            data_schema=TOKEN_SCHEMA,
            errors=errors,
            description_placeholders=UI_LINKS,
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
            verified: list[str] = []

            async def _keep(rotated: str) -> None:
                verified.append(rotated)

            try:
                rotated, data = await async_discover(
                    session,
                    token,
                    expected_account_id=str(entry.data[CONF_ACCOUNT_ID]),
                    expected_site_id=entry.data.get(CONF_SITE_ID),
                    on_account_verified=_keep,
                )
            except RepublicAuthError:
                errors["base"] = "invalid_auth"
            except RepublicWrongAccountError:
                errors["base"] = "wrong_account"
            except RepublicApiError as err:
                if not verified:
                    _LOGGER.warning("Republic Services re-auth failed: %s", err)
                    errors["base"] = "cannot_connect"
                else:
                    # The token works for this account; only the cart refresh
                    # failed. Save the token (it's single-use) and keep the carts.
                    _LOGGER.warning(
                        "Republic Services re-auth: kept the new sign-in, but the "
                        "cart list couldn't be refreshed (%s)",
                        err,
                    )
                    return self.async_update_reload_and_abort(
                        entry,
                        data={**entry.data, CONF_REFRESH_TOKEN: verified[-1]},
                    )
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data={**entry.data, **data, CONF_REFRESH_TOKEN: rotated},
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=TOKEN_SCHEMA,
            errors=errors,
            description_placeholders=UI_LINKS,
        )


class RepublicOptionsFlow(OptionsFlow):
    """'Configure' page: this install's personal Reconnect bookmarklet."""

    def _placeholders(self, ha_url: str) -> dict[str, str]:
        return {
            "bookmarklet": build_bookmarklet(
                ha_url, self.config_entry.data[CONF_WEBHOOK_ID]
            ),
            "bookmark_page": (page := async_bookmark_page_link(self.hass, self.config_entry)),
            # HTML lives here, not in strings.json (hassfest forbids it there).
            # target=_blank makes the dialog open it in a new tab instead of
            # routing inside the Home Assistant app.
            "bookmark_link": (
                f'<a href="{html.escape(page, quote=True)}" target="_blank" '
                'rel="noopener">open your bookmark page</a>'
            ),
            "ha_url": ha_url,
            **UI_LINKS,
        }

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            if user_input.get(CONF_REGENERATE):
                async_regenerate_webhook(self.hass, self.config_entry)
                return await self.async_step_regenerated()
            return self.async_create_entry(data=dict(self.config_entry.options))

        webhook_id = self.config_entry.data.get(CONF_WEBHOOK_ID)
        if not webhook_id:
            # Set up at the next start; nothing to show yet.
            return self.async_abort(reason="not_ready")
        try:
            ha_url = bookmarklet_ha_url(self.hass)
        except NoURLAvailableError:
            return self.async_abort(reason="no_url")

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {vol.Optional(CONF_REGENERATE, default=False): BooleanSelector()}
            ),
            description_placeholders=self._placeholders(ha_url),
        )

    async def async_step_regenerated(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the bookmarklet for the new address."""
        if user_input is not None:
            return self.async_create_entry(data=dict(self.config_entry.options))
        try:
            ha_url = bookmarklet_ha_url(self.hass)
        except NoURLAvailableError:
            return self.async_abort(reason="no_url")
        return self.async_show_form(
            step_id="regenerated",
            data_schema=vol.Schema({}),
            description_placeholders=self._placeholders(ha_url),
        )
