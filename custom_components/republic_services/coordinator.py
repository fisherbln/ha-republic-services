"""Data update coordinator for Republic Services."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import RepublicApi, RepublicApiError, RepublicAuthError
from .const import (
    CART_CONTAINER_ID,
    CART_INFOPRO_ID,
    CART_NEXT_SERVICE,
    COORDINATOR_INTERVAL_HOURS,
    CONF_ACCOUNT_ID,
    CONF_CARTS,
    CONF_SITE_ID,
    DOMAIN,
)
from .issues import async_raise_auth_issue

_LOGGER = logging.getLogger(__name__)


class RepublicCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Polls next-pickup and last-serviced data for each cart."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, api: RepublicApi
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(hours=COORDINATOR_INTERVAL_HOURS),
        )
        self.entry = entry
        self.api = api

    @property
    def carts(self) -> list[dict[str, Any]]:
        return self.entry.data.get(CONF_CARTS, [])

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        account_id = self.entry.data[CONF_ACCOUNT_ID]
        site_id = self.entry.data[CONF_SITE_ID]
        try:
            # The first API call here also refreshes the access token, keeping
            # the rotating refresh-token family alive. Container records carry
            # nextServiceDays for every cart.
            containers = await self.api.async_get_containers(account_id, site_id)
        except RepublicAuthError as err:
            async_raise_auth_issue(self.hass, self.entry, str(err))
            raise ConfigEntryAuthFailed(str(err)) from err
        except RepublicApiError as err:
            raise UpdateFailed(str(err)) from err

        by_container = {c.get("infoProContainerId"): c for c in containers}
        result: dict[str, dict[str, Any]] = {}
        for cart in self.carts:
            info_pro = cart[CART_INFOPRO_ID]
            profile = by_container.get(info_pro, {})
            next_days = profile.get("nextServiceDays") or []
            entry: dict[str, Any] = {
                CART_NEXT_SERVICE: next_days[0] if next_days else None,
                "route_suspended": any(
                    rd.get("isRouteSuspended")
                    for rd in profile.get("routeDetails", [])
                ),
            }
            # Latest serviced date, best-effort (don't fail the whole update).
            try:
                history = await self.api.async_get_service_history(info_pro)
                serviced = [h for h in history if h.get("status") == "SERVICED"]
                if serviced:
                    entry["last_serviced"] = serviced[0].get("routeDate")
                    entry["last_route_status"] = serviced[0].get("routeStatus")
            except RepublicApiError:
                pass
            result[cart[CART_CONTAINER_ID]] = entry
        return result
