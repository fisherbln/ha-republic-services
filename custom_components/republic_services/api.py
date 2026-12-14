"""Republic Services API client with rotating refresh-token handling."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp

from .const import (
    ACCESS_TOKEN_MIN_REMAINING,
    API_BASE,
    CLIENT_ID,
    REQUEST_TIMEOUT_SECONDS,
    REQUEST_TYPE_MISSED_PICKUP,
    TOKEN_URL,
    USER_AGENT,
)

_LOGGER = logging.getLogger(__name__)


class RepublicAuthError(Exception):
    """Raised when the refresh token is rejected (family revoked / expired).

    This is terminal: the user must sign in again and supply a new refresh
    token. The integration surfaces it as a re-auth flow.
    """


class RepublicApiError(Exception):
    """Raised for non-auth API failures (network, 4xx/5xx on data calls)."""


class RepublicWrongAccountError(RepublicApiError):
    """The token works, but its login can't see the expected account."""


_TIMEOUT = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)


def _parse_json(text: str, what: str) -> Any:
    """Decode a JSON body; anything else (an HTML error page) is an API error."""
    if not text:
        return {}
    try:
        return json.loads(text)
    except ValueError as err:
        raise RepublicApiError(
            f"{what} returned something that isn't JSON: {text[:120]!r}"
        ) from err


def _unwrap(data: Any) -> Any:
    """Republic wraps most payloads in {"data": ...}."""
    if isinstance(data, dict) and "data" in data:
        return data["data"]
    return data


def _decode_jwt_exp(token: str) -> float | None:
    """Best-effort read of a JWT's exp claim (access tokens are JWTs)."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload))
        return float(data["exp"])
    except Exception:  # noqa: BLE001 - any malformed token just means "unknown"
        return None


class RepublicAuth:
    """Holds the token pair and refreshes it, serialising with a lock.

    Rotating refresh tokens are single-use: every refresh returns a NEW refresh
    token and invalidates the old one. Two concurrent refreshes would make
    Auth0 treat the second as token reuse and revoke the whole family, so all
    refreshes go through one lock, and each new refresh token is persisted via
    ``save_refresh_token`` BEFORE the call is considered complete.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        refresh_token: str,
        save_refresh_token: Callable[[str], Awaitable[None]],
    ) -> None:
        self._session = session
        self._refresh_token = refresh_token
        self._save_refresh_token = save_refresh_token
        self._access_token: str | None = None
        self._access_exp: float = 0.0
        self._lock = asyncio.Lock()
        # None = not tried yet, True = last refresh worked, False = token is dead.
        # Network blips and 5xx leave it unchanged, so an outage at Republic
        # never reads as an expired sign-in.
        self.auth_ok: bool | None = None
        self.last_refresh: float | None = None

    @property
    def refresh_token(self) -> str:
        return self._refresh_token

    async def async_get_access_token(self, *, force: bool = False) -> str:
        """Return a valid access token, refreshing if needed."""
        async with self._lock:
            now = time.time()
            if (
                not force
                and self._access_token
                and self._access_exp - now > ACCESS_TOKEN_MIN_REMAINING
            ):
                return self._access_token
            await self._async_refresh_locked()
            assert self._access_token is not None
            return self._access_token

    async def async_keepalive(self) -> None:
        """Force a refresh so the rotating refresh-token family stays alive."""
        await self.async_get_access_token(force=True)

    async def _async_refresh_locked(self) -> None:
        body = {
            "grant_type": "refresh_token",
            "client_id": CLIENT_ID,
            "refresh_token": self._refresh_token,
        }
        try:
            async with self._session.post(
                TOKEN_URL,
                json=body,
                headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
                timeout=_TIMEOUT,
            ) as resp:
                text = await resp.text()
                try:
                    data = json.loads(text)
                except ValueError:
                    data = {}
                if not isinstance(data, dict):
                    data = {}
                if resp.status != 200 or "access_token" not in data:
                    error = data.get("error", "")
                    # invalid_grant => the refresh token is dead for good.
                    if resp.status in (400, 403) and error in (
                        "invalid_grant",
                        "unauthorized_client",
                        "access_denied",
                    ):
                        self.auth_ok = False
                        raise RepublicAuthError(
                            f"Refresh token rejected ({error}): "
                            f"{data.get('error_description', '')}"
                        )
                    raise RepublicApiError(
                        f"Token refresh failed (HTTP {resp.status}): {text[:200]}"
                    )
        except (aiohttp.ClientError, TimeoutError) as err:
            # A network blip or timeout is not a dead token; surface as transient.
            raise RepublicApiError(
                f"Token refresh network error: {err or type(err).__name__}"
            ) from err

        self._access_token = data["access_token"]
        self._access_exp = _decode_jwt_exp(self._access_token) or (
            time.time() + float(data.get("expires_in", 3600))
        )
        self.auth_ok = True
        self.last_refresh = time.time()

        # Persist the rotated refresh token before returning. If rotation did
        # not occur (some tenants don't rotate), keep the existing one.
        new_refresh = data.get("refresh_token")
        if new_refresh and new_refresh != self._refresh_token:
            self._refresh_token = new_refresh
            await self._save_refresh_token(new_refresh)


class RepublicApi:
    """Authenticated client for the republicservices.com account API."""

    def __init__(self, session: aiohttp.ClientSession, auth: RepublicAuth) -> None:
        self._session = session
        self._auth = auth

    @property
    def auth(self) -> RepublicAuth:
        return self._auth

    async def _headers(self) -> dict[str, str]:
        token = await self._auth.async_get_access_token()
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }

    async def _request(
        self, method: str, path: str, *, json_body: Any | None = None
    ) -> Any:
        url = path if path.startswith("http") else f"{API_BASE}{path}"
        what = f"{method} {path}"
        try:
            async with self._session.request(
                method,
                url,
                headers=await self._headers(),
                json=json_body,
                timeout=_TIMEOUT,
            ) as resp:
                status, text = resp.status, await resp.text()
            if status == 401:
                # Token might have just expired mid-flight; one forced retry.
                await self._auth.async_get_access_token(force=True)
                async with self._session.request(
                    method,
                    url,
                    headers=await self._headers(),
                    json=json_body,
                    timeout=_TIMEOUT,
                ) as resp:
                    status, text = resp.status, await resp.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise RepublicApiError(
                f"{what} network error: {err or type(err).__name__}"
            ) from err
        if status >= 400:
            raise RepublicApiError(f"{what} -> HTTP {status}: {text[:300]}")
        return _parse_json(text, what)

    # --- Account discovery (used by the config flow) -----------------------

    async def async_get_user(self) -> dict[str, Any]:
        data = _unwrap(
            await self._request("GET", "/api/v2/mr/users/default?refresh=false")
        )
        return data if isinstance(data, dict) else {}

    async def async_get_sites(self, account_id: str) -> list[dict[str, Any]]:
        data = await self._request(
            "GET",
            f"/api/v1/mr/accounts/{account_id}/sites"
            "?pageNumber=1&pageSize=1000&refresh=false",
        )
        payload = _unwrap(data)
        if isinstance(payload, dict) and "sites" in payload:
            return payload["sites"]
        return payload if isinstance(payload, list) else []

    async def async_get_containers(
        self, account_id: str, site_id: str
    ) -> list[dict[str, Any]]:
        """Return the account/site container list (authoritative, not geo-matched).

        Mirrors the website's getContainersV2 call. Each item carries
        containerId, infoProContainerId, containerCategory, productDescription
        and nextServiceDays.
        """
        data = await self._request(
            "POST",
            f"/api/v2/mr/accounts/{account_id}/sites/{site_id}/containers",
            json_body={"containerStatus": "Open", "refresh": False, "includeDetails": True},
        )
        payload = _unwrap(data)
        return payload if isinstance(payload, list) else []

    # --- Pickup data (no auth strictly required, but we send it) -----------

    async def async_get_service_history(
        self, info_pro_container_id: str, container_category: str = "Residential"
    ) -> list[dict[str, Any]]:
        data = await self._request(
            "POST",
            "/api/v1/pickup/service-history",
            json_body={
                "ipContainerId": info_pro_container_id,
                "containerCategory": container_category,
                "refresh": True,
            },
        )
        payload = _unwrap(data)
        if not isinstance(payload, dict):
            return []
        history = payload.get("serviceHistory")
        return history if isinstance(history, list) else []

    # --- The point of the whole thing --------------------------------------

    async def async_report_missed_pickup(
        self,
        *,
        account_id: str,
        site_id: str,
        site_address: dict[str, Any],
        container_id: str,
        info_pro_container_id: str,
        product_description: str,
        po_number: str,
        email: str,
        phone: str,
        preferred_contact_method: str,
        service_date: str,  # YYYY-MM-DD, today in the home's timezone
        note: str = "",
    ) -> dict[str, Any]:
        """File a missed-pickup case, mirroring the site's create-case call."""
        payload = {
            "accountId": account_id,
            "infoProContainerId": info_pro_container_id,
            "containerId": container_id,
            "servicePlanDate": service_date,
            "requestType": REQUEST_TYPE_MISSED_PICKUP,
            "problem": "",
            "poNumber": po_number,
            "numberOfLifts": "1",
            "orderNote": note or "",
            "reasonCode": "1",
            "serviceCommitmentDate": service_date,
            "preferredContactMethod": preferred_contact_method,
            "description": product_description,
            "address": site_address,
            "email": email,
            "phoneNumber": phone,
            "requestedDate": service_date,
            "siteId": site_id,
        }
        data = await self._request(
            "POST",
            f"/api/v1/mr/accounts/{account_id}/create-case",
            json_body=payload,
        )
        result = _unwrap(data)
        return result if isinstance(result, dict) else {"response": result}
