"""Next-pickup sensors for Republic Services."""

from __future__ import annotations

from datetime import date
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
import homeassistant.util.dt as dt_util

from .const import (
    CART_CONTAINER_ID,
    CART_KEY,
    CART_NAME,
    CART_NEXT_SERVICE,
    CONF_ACCOUNT_ID,
    CONF_CARTS,
    DOMAIN,
)
from .coordinator import RepublicCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: RepublicCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    entities = [
        RepublicNextPickupSensor(coordinator, entry, cart)
        for cart in entry.data.get(CONF_CARTS, [])
    ]
    async_add_entities(entities)


class RepublicNextPickupSensor(CoordinatorEntity[RepublicCoordinator], SensorEntity):
    """Next scheduled pickup date for one cart."""

    _attr_device_class = SensorDeviceClass.DATE
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: RepublicCoordinator,
        entry: ConfigEntry,
        cart: dict[str, Any],
    ) -> None:
        super().__init__(coordinator)
        self._cart = cart
        self._container_id = cart[CART_CONTAINER_ID]
        self._attr_unique_id = f"{entry.entry_id}_{cart[CART_KEY]}_next_pickup"
        self._attr_name = f"{cart[CART_NAME]} next pickup"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(entry.data[CONF_ACCOUNT_ID]))},
            name="Republic Services",
            manufacturer="Republic Services",
        )

    @property
    def native_value(self) -> date | None:
        data = (self.coordinator.data or {}).get(self._container_id, {})
        raw = data.get(CART_NEXT_SERVICE)
        if not raw:
            return None
        parsed = dt_util.parse_date(raw)
        return parsed

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = (self.coordinator.data or {}).get(self._container_id, {})
        return {
            "cart": self._cart[CART_KEY],
            "container_id": self._container_id,
            "last_serviced": data.get("last_serviced"),
            "last_route_status": data.get("last_route_status"),
            "route_suspended": data.get("route_suspended"),
        }
