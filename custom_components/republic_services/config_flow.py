"""Config flow for Republic Services."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import RepublicApi, RepublicApiError, RepublicAuth, RepublicAuthError
from .const import (
    CART_CONTAINER_ID,
    CART_INFOPRO_ID,
    CART_KEY,
    CART_NAME,
    CART_PRODUCT_DESC,
    CONF_ACCOUNT_ID,
    CONF_CARTS,
    CONF_REFRESH_TOKEN,
    CONF_SITE_ID,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


def _cart_key(product_description: str) -> str:
    pd = (product_description or "").upper()
    if "RECYCLE" in pd:
        return "recycle"
    if "YARD" in pd and "CART" in pd:
        return "yard_cart"
    if "YARD" in pd or "ORGANIC" in pd:
        return "yard_bags"
    return "trash"


def _friendly_name(product_description: str) -> str:
    return " ".join(w.capitalize() for w in (product_description or "Cart").split())


async def _discover(
    session, refresh_token: str
) -> tuple[str, dict[str, Any]]:
    """Validate the token and discover account/site/carts.

    Returns (rotated_refresh_token, entry_data_minus_refresh).
    Raises RepublicAuthError / RepublicApiError on failure.
    """

    async def _noop(_t: str) -> None:
        return None

    auth = RepublicAuth(session, refresh_token, _noop)
    await auth.async_get_access_token()  # rotates the token
    api = RepublicApi(session, auth)

    user = await api.async_get_user()
    accounts = user.get("accounts") or []

    # Choose the account that actually has residential containers.
    chosen_account = None
    chosen_site = None
    carts: list[dict[str, Any]] = []
    for account in accounts:
        account_id = account.get("accountId")
        if not account_id:
            continue
        sites = await api.async_get_sites(account_id)
        for site in sites:
            addr = site.get("siteAddress", {})
            lat = addr.get("latitude")
            lng = addr.get("longitude")
            if lat is None or lng is None:
                continue
            profiles = await api.async_get_service_profiles(lat, lng)
            residential = [
                p
                for p in profiles
                if (p.get("containerCategory") or "").lower() == "residential"
                and p.get("containerId")
                and p.get("infoProContainerId")
            ]
            if residential:
                chosen_account = account_id
                chosen_site = site
                carts = [
                    {
                        CART_KEY: _cart_key(p.get("productDescription", "")),
                        CART_NAME: _friendly_name(p.get("productDescription", "")),
                        CART_CONTAINER_ID: p["containerId"],
                        CART_INFOPRO_ID: p["infoProContainerId"],
                        CART_PRODUCT_DESC: p.get("productDescription", ""),
                    }
                    for p in residential
                ]
                break
        if chosen_account:
            break

    if not chosen_account or not chosen_site or not carts:
        raise RepublicApiError(
            "Signed in, but no residential trash service was found on this account."
        )

    # De-duplicate cart keys (two yard items would collide).
    seen: dict[str, int] = {}
    for cart in carts:
        base = cart[CART_KEY]
        if base in seen:
            seen[base] += 1
            cart[CART_KEY] = f"{base}_{seen[base]}"
        else:
            seen[base] = 1

    addr = chosen_site.get("siteAddress", {})
    data = {
        CONF_ACCOUNT_ID: chosen_account,
        CONF_SITE_ID: chosen_site.get("siteId"),
        CONF_CARTS: carts,
        "latitude": addr.get("latitude"),
        "longitude": addr.get("longitude"),
        "address_line1": addr.get("addressLine1", ""),
    }
    return auth.refresh_token, data


class RepublicConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Republic Services."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            session = async_get_clientsession(self.hass)
            token = user_input[CONF_REFRESH_TOKEN].strip()
            try:
                rotated, data = await _discover(session, token)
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
                rotated, data = await _discover(session, token)
            except RepublicAuthError:
                errors["base"] = "invalid_auth"
            except RepublicApiError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data={**entry.data, CONF_REFRESH_TOKEN: rotated, **data},
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_REFRESH_TOKEN): str}),
            errors=errors,
        )
