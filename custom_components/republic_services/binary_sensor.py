"""Connection-health binary sensor for Republic Services."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
import homeassistant.util.dt as dt_util

from .const import CONF_ACCOUNT_ID, DOMAIN
from .coordinator import RepublicCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: RepublicCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    async_add_entities([RepublicConnectionSensor(coordinator, entry)])


class RepublicConnectionSensor(
    CoordinatorEntity[RepublicCoordinator], BinarySensorEntity
):
    """On when the account connection (token) is healthy."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_has_entity_name = True
    _attr_name = "Account connection"
    _attr_entity_category = None

    def __init__(
        self, coordinator: RepublicCoordinator, entry: ConfigEntry
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_connection"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(entry.data[CONF_ACCOUNT_ID]))},
            name="Republic Services",
            manufacturer="Republic Services",
        )

    @property
    def available(self) -> bool:
        # This sensor reports the sign-in itself, so it stays available and
        # reads "off" when the sign-in dies (a CoordinatorEntity would
        # otherwise go "unavailable" exactly when it matters).
        return True

    @property
    def is_on(self) -> bool:
        # Only a rejected refresh token turns this off; a Republic outage or a
        # network blip does not.
        return self.coordinator.api.auth.auth_ok is not False

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        last = self.coordinator.api.auth.last_refresh
        return {
            "last_token_refresh": (
                dt_util.utc_from_timestamp(last).isoformat() if last else None
            ),
            "last_data_update_ok": self.coordinator.last_update_success,
        }
