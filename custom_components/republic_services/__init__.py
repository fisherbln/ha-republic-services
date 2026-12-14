"""The Republic Services integration."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
import homeassistant.util.dt as dt_util

from .api import RepublicApi, RepublicApiError, RepublicAuth, RepublicAuthError
from .const import (
    ATTR_CART,
    ATTR_NOTE,
    CART_CONTAINER_ID,
    CART_INFOPRO_ID,
    CART_KEY,
    CART_NAME,
    CART_PRODUCT_DESC,
    CONF_ACCOUNT_ID,
    CONF_CARTS,
    CONF_LAST_REPORTS,
    CONF_REFRESH_TOKEN,
    CONF_SITE_ID,
    DOMAIN,
    EVENT_REPORT_FILED,
    KEEPALIVE_INTERVAL_HOURS,
    SERVICE_REPORT_MISSED_PICKUP,
)
from .coordinator import RepublicCoordinator
from .issues import async_clear_auth_issue, async_raise_auth_issue
from .reconnect import (
    async_ensure_bookmark_view,
    async_ensure_webhook,
    async_remove_webhook,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.SENSOR, Platform.BINARY_SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Republic Services from a config entry."""
    # The reconnect webhook goes up first and stays up even if sign-in fails
    # below: a dead sign-in is exactly when the one-click reconnect is needed.
    async_ensure_webhook(hass, entry)
    async_ensure_bookmark_view(hass)

    session = async_get_clientsession(hass)

    async def _save_refresh_token(new_token: str) -> None:
        """Persist the rotated refresh token into the config entry."""
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_REFRESH_TOKEN: new_token}
        )

    auth = RepublicAuth(
        session, entry.data[CONF_REFRESH_TOKEN], _save_refresh_token
    )
    api = RepublicApi(session, auth)

    # Validate the token up front; a dead token triggers the re-auth flow.
    try:
        await auth.async_get_access_token()
    except RepublicAuthError as err:
        async_raise_auth_issue(hass, entry, str(err))
        raise ConfigEntryAuthFailed(str(err)) from err
    except RepublicApiError as err:
        # Transient: let HA retry setup later.
        raise ConfigEntryNotReady(str(err)) from err

    # Signed in: clear any leftover "sign-in expired" repair.
    async_clear_auth_issue(hass, entry)

    coordinator = RepublicCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "api": api,
        "coordinator": coordinator,
    }

    # Keep the rotating refresh-token family alive and catch its death early.
    async def _keepalive(_now) -> None:
        try:
            await auth.async_keepalive()
        except RepublicAuthError as err:
            async_raise_auth_issue(hass, entry, str(err))
            coordinator.async_update_listeners()  # flip the connection sensor off now
            entry.async_start_reauth(hass)
        except RepublicApiError as err:
            _LOGGER.debug("Republic Services keep-alive transient error: %s", err)

    entry.async_on_unload(
        async_track_time_interval(
            hass, _keepalive, timedelta(hours=KEEPALIVE_INTERVAL_HOURS)
        )
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    _async_register_services(hass)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Deleting the integration also removes its webhook and any repair."""
    async_remove_webhook(hass, entry)
    async_clear_auth_issue(hass, entry)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        if not hass.data[DOMAIN]:
            hass.services.async_remove(DOMAIN, SERVICE_REPORT_MISSED_PICKUP)
    return unload_ok


def _pick_primary_email(contact: dict[str, Any]) -> str:
    emails = contact.get("emails") or []
    for e in emails:
        if (e.get("type") or "").lower() == "primary" or e.get("isPrimary"):
            return e.get("email", "")
    return emails[0].get("email", "") if emails else ""


def _pick_primary_phone(contact: dict[str, Any]) -> str:
    phones = contact.get("phones") or []
    for p in phones:
        if (p.get("type") or "").lower() in ("primary", "mobile", "home") or p.get(
            "isPrimary"
        ):
            return f"{p.get('areaCode', '')}{p.get('phoneNumber', '')}"
    if phones:
        p = phones[0]
        return f"{p.get('areaCode', '')}{p.get('phoneNumber', '')}"
    return ""


def _async_register_services(hass: HomeAssistant) -> None:
    """Register the report_missed_pickup service once."""
    if hass.services.has_service(DOMAIN, SERVICE_REPORT_MISSED_PICKUP):
        return

    async def _handle_report(call: ServiceCall) -> dict[str, Any]:
        cart_key = call.data[ATTR_CART]
        note = call.data.get(ATTR_NOTE, "")

        # Find the one entry that owns this cart (single-account setup, but be safe).
        for entry_id, store in hass.data.get(DOMAIN, {}).items():
            entry = hass.config_entries.async_get_entry(entry_id)
            if entry is None:
                continue
            cart = next(
                (c for c in entry.data.get(CONF_CARTS, []) if c[CART_KEY] == cart_key),
                None,
            )
            if cart is None:
                continue

            api: RepublicApi = store["api"]
            container_id = cart[CART_CONTAINER_ID]

            # Same-day guard: Republic rejects a second report for one cart on the
            # same day, and we don't want a sensor glitch to spam them.
            today = dt_util.now().strftime("%Y-%m-%d")
            last_reports = dict(entry.data.get(CONF_LAST_REPORTS, {}))
            if last_reports.get(container_id) == today:
                raise HomeAssistantError(
                    f"A missed-pickup report for '{cart[CART_NAME]}' was already "
                    f"filed today ({today})."
                )

            try:
                user = await api.async_get_user()
                sites = await api.async_get_sites(entry.data[CONF_ACCOUNT_ID])
                site = next(
                    (s for s in sites if s.get("siteId") == entry.data[CONF_SITE_ID]),
                    sites[0] if sites else {},
                )
                contact = user.get("contact") or {}
                po_number = (
                    f"{contact.get('firstName', '')} "
                    f"{contact.get('lastName', '')}"
                ).strip()[:35]

                result = await api.async_report_missed_pickup(
                    account_id=entry.data[CONF_ACCOUNT_ID],
                    site_id=entry.data[CONF_SITE_ID],
                    site_address=site.get("siteAddress") or {},
                    container_id=container_id,
                    info_pro_container_id=cart[CART_INFOPRO_ID],
                    product_description=cart[CART_PRODUCT_DESC],
                    po_number=po_number,
                    email=_pick_primary_email(contact),
                    phone=_pick_primary_phone(contact),
                    preferred_contact_method="email",
                    service_date=today,
                    note=note,
                )
            except RepublicAuthError as err:
                async_raise_auth_issue(hass, entry, str(err))
                store["coordinator"].async_update_listeners()
                entry.async_start_reauth(hass)
                raise HomeAssistantError(
                    "Republic Services sign-in expired; re-authenticate the "
                    "integration, then try again."
                ) from err
            except RepublicApiError as err:
                raise HomeAssistantError(
                    f"Republic Services rejected the report: {err}"
                ) from err

            # Record the same-day guard.
            last_reports[container_id] = today
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_LAST_REPORTS: last_reports}
            )

            confirmation = (
                result.get("confirmationReference")
                or result.get("caseId")
                or result.get("caseNumber")
                or result.get("serviceRequestId")
                or ""
            )
            payload = {
                "cart": cart_key,
                "cart_name": cart[CART_NAME],
                "confirmation": confirmation,
                "filed_date": today,
                "raw": result,
            }
            hass.bus.async_fire(EVENT_REPORT_FILED, payload)
            return payload

        raise HomeAssistantError(f"Unknown cart '{cart_key}'.")

    hass.services.async_register(
        DOMAIN,
        SERVICE_REPORT_MISSED_PICKUP,
        _handle_report,
        schema=vol.Schema(
            {
                vol.Required(ATTR_CART): cv.string,
                vol.Optional(ATTR_NOTE, default=""): cv.string,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
