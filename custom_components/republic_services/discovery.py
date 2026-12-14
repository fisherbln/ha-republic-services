"""Validate a refresh token and discover the account, site and carts."""

from __future__ import annotations

from typing import Any

import aiohttp

from .api import RepublicApi, RepublicApiError, RepublicAuth
from .const import (
    CART_CONTAINER_ID,
    CART_INFOPRO_ID,
    CART_KEY,
    CART_NAME,
    CART_PRODUCT_DESC,
    CONF_ACCOUNT_ID,
    CONF_CARTS,
    CONF_SITE_ID,
)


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


async def async_discover(
    session: aiohttp.ClientSession, refresh_token: str
) -> tuple[str, dict[str, Any]]:
    """Sign in with the token and find the account that has residential carts.

    The token is single-use: signing in rotates it, so the caller must store the
    returned token, not the one it passed in.

    Returns (rotated_refresh_token, entry_data_without_the_token).
    Raises RepublicAuthError if Republic rejects the token, RepublicApiError
    otherwise.
    """

    async def _noop(_t: str) -> None:
        return None

    auth = RepublicAuth(session, refresh_token, _noop)
    await auth.async_get_access_token()  # rotates the token
    api = RepublicApi(session, auth)

    user = await api.async_get_user()
    accounts = user.get("accounts") or []

    chosen_account = None
    chosen_site: dict[str, Any] | None = None
    carts: list[dict[str, Any]] = []
    for account in accounts:
        account_id = account.get("accountId")
        if not account_id:
            continue
        sites = await api.async_get_sites(account_id)
        for site in sites:
            site_id = site.get("siteId")
            if not site_id:
                continue
            containers = await api.async_get_containers(account_id, site_id)
            residential = [
                c
                for c in containers
                if (c.get("containerCategory") or "").lower() == "residential"
                and c.get("containerId")
                and c.get("infoProContainerId")
            ]
            if residential:
                chosen_account = account_id
                chosen_site = site
                carts = [
                    {
                        CART_KEY: _cart_key(c.get("productDescription", "")),
                        CART_NAME: _friendly_name(c.get("productDescription", "")),
                        CART_CONTAINER_ID: c["containerId"],
                        CART_INFOPRO_ID: c["infoProContainerId"],
                        CART_PRODUCT_DESC: c.get("productDescription", ""),
                    }
                    for c in residential
                ]
                break
        if chosen_account:
            break

    if not chosen_account or not chosen_site or not carts:
        raise RepublicApiError(
            "Signed in, but no residential trash service was found on this account."
        )

    # Two items of the same kind would collide on their key.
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
