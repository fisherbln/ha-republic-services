"""One-click reconnect: a personal bookmarklet posts a fresh token to a webhook.

Flow: you sign in at republicservices.com and click your "Reconnect" bookmark.
The bookmarklet mints a refresh token in that tab (silent sign-in, so no
captcha) and POSTs it to this integration's webhook. The handler checks that the
token belongs to the same Republic account, swaps it in, closes any pending
re-auth prompt and reloads the integration.

The webhook is registered BEFORE the integration signs in and is NOT removed
when setup fails, so it still works when the old sign-in is already dead at
start-up (which is exactly when it's needed).
"""

from __future__ import annotations

import json
import logging
import time

from aiohttp import web

from homeassistant.components import webhook
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import RepublicApiError, RepublicAuthError
from .const import (
    CLIENT_ID,
    CONF_ACCOUNT_ID,
    CONF_REFRESH_TOKEN,
    CONF_WEBHOOK_ID,
    DOMAIN,
    EVENT_RECONNECT_FAILED,
    EVENT_RECONNECTED,
    WEBHOOK_MIN_INTERVAL_SECONDS,
)
from .discovery import async_discover

_LOGGER = logging.getLogger(__name__)

_REGISTERED_KEY = f"{DOMAIN}_webhooks"
_LAST_ATTEMPT: dict[str, float] = {}

# Minified bookmarklet. __HA__ / __WH__ / __CID__ are filled in per install.
# It must run on www.republicservices.com: the silent sign-in answers only to
# that origin.
_BOOKMARKLET = (
    'javascript:(async()=>{const HA="__HA__",WH="__WH__";'
    'if(location.hostname!=="www.republicservices.com"){alert("Open www.republicservices.com, '
    'sign in, then click this bookmark on that tab.");return}'
    'const C="__CID__",R="https://www.republicservices.com/auth",A="https://my.republicservices.com",'
    'u=b=>btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\\+/g,"-").replace(/\\//g,"_").replace(/=+$/,""),'
    'v=u(crypto.getRandomValues(new Uint8Array(32))),'
    'h=u(await crypto.subtle.digest("SHA-256",new TextEncoder().encode(v))),'
    'q=new URLSearchParams({client_id:C,response_type:"code",redirect_uri:R,audience:"https://rscom-rsa",'
    'scope:"openid profile email offline_access",code_challenge:h,code_challenge_method:"S256",'
    'prompt:"none",response_mode:"web_message",state:"ha",nonce:"ha"}),'
    'p=await new Promise(res=>{let d=0;function m(e){if(e.origin!==A)return;const x=e.data&&e.data.response;'
    'if(x&&(x.code||x.error)){d=1;window.removeEventListener("message",m);res(x)}}'
    'window.addEventListener("message",m);const f=document.createElement("iframe");f.style.display="none";'
    'f.src=A+"/authorize?"+q.toString();document.body.appendChild(f);'
    'setTimeout(()=>{if(!d){window.removeEventListener("message",m);res({error:"timeout"})}},1e4)});'
    'if(!p.code){alert("You are not signed in to Republic Services on this tab. Sign in, then click the bookmark again.");return}'
    'const r=await fetch(A+"/oauth/token",{method:"POST",headers:{"Content-Type":"application/json"},'
    'body:JSON.stringify({grant_type:"authorization_code",client_id:C,code:p.code,code_verifier:v,redirect_uri:R})}),'
    'j=await r.json();if(!j.refresh_token){alert("Republic did not return a token (HTTP "+r.status+"). Try again in a minute.");return}'
    'try{await fetch(HA+"/api/webhook/"+WH,{method:"POST",mode:"no-cors",headers:{"Content-Type":"text/plain"},'
    'body:JSON.stringify({refresh_token:j.refresh_token})})}'
    'catch(e){alert("Could not reach Home Assistant at "+HA+". Are you online?");return}'
    'alert("Sent to Home Assistant. You will get a notification when it reconnects.")})();'
)


def build_bookmarklet(ha_url: str, webhook_id: str) -> str:
    """Return this install's personal Reconnect bookmarklet."""
    return (
        _BOOKMARKLET.replace("__HA__", ha_url.rstrip("/"))
        .replace("__WH__", webhook_id)
        .replace("__CID__", CLIENT_ID)
    )


@callback
def async_ensure_webhook_id(hass: HomeAssistant, entry: ConfigEntry) -> str:
    """Give the entry a webhook ID if it doesn't have one yet."""
    webhook_id = entry.data.get(CONF_WEBHOOK_ID)
    if not webhook_id:
        webhook_id = webhook.async_generate_id()
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_WEBHOOK_ID: webhook_id}
        )
    return webhook_id


@callback
def async_ensure_webhook(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Register the entry's reconnect webhook once (survives failed setups)."""
    webhook_id = async_ensure_webhook_id(hass, entry)
    registered: set[str] = hass.data.setdefault(_REGISTERED_KEY, set())
    if webhook_id in registered:
        return
    webhook.async_register(
        hass,
        DOMAIN,
        "Republic Services reconnect",
        webhook_id,
        _async_handle_webhook,
        local_only=False,  # the bookmarklet calls in through the public URL
        allowed_methods=["POST"],
    )
    registered.add(webhook_id)


@callback
def async_remove_webhook(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unregister the entry's webhook (only when the entry is deleted)."""
    webhook_id = entry.data.get(CONF_WEBHOOK_ID)
    registered: set[str] = hass.data.setdefault(_REGISTERED_KEY, set())
    if webhook_id and webhook_id in registered:
        webhook.async_unregister(hass, webhook_id)
        registered.discard(webhook_id)


@callback
def _async_fail(
    hass: HomeAssistant, entry: ConfigEntry, reason: str, message: str
) -> None:
    _LOGGER.warning("Republic Services reconnect failed (%s): %s", reason, message)
    hass.bus.async_fire(
        EVENT_RECONNECT_FAILED,
        {"entry_title": entry.title, "reason": reason, "message": message},
    )


async def _async_handle_webhook(
    hass: HomeAssistant, webhook_id: str, request: web.Request
) -> web.Response:
    entry = next(
        (
            e
            for e in hass.config_entries.async_entries(DOMAIN)
            if e.data.get(CONF_WEBHOOK_ID) == webhook_id
        ),
        None,
    )
    if entry is None:
        return web.Response(status=404)

    # Each post costs a sign-in at Republic; don't let repeats hammer it.
    now = time.monotonic()
    if now - _LAST_ATTEMPT.get(entry.entry_id, 0.0) < WEBHOOK_MIN_INTERVAL_SECONDS:
        return web.Response(status=429)
    _LAST_ATTEMPT[entry.entry_id] = now

    try:
        payload = json.loads(await request.text() or "{}")
    except ValueError:
        payload = {}
    token = (
        str(payload.get("refresh_token", "")).strip()
        if isinstance(payload, dict)
        else ""
    )
    if not token:
        _async_fail(hass, entry, "no_token", "The request didn't contain a token.")
        return web.Response(status=400)

    try:
        rotated, data = await async_discover(async_get_clientsession(hass), token)
    except RepublicAuthError:
        _async_fail(
            hass,
            entry,
            "rejected",
            "Republic rejected the token. Sign in again on republicservices.com "
            "and click the bookmark once more.",
        )
        return web.Response(status=401)
    except RepublicApiError as err:
        _async_fail(hass, entry, "cannot_connect", str(err))
        return web.Response(status=502)

    if str(data[CONF_ACCOUNT_ID]) != str(entry.data[CONF_ACCOUNT_ID]):
        _async_fail(
            hass,
            entry,
            "wrong_account",
            "That token belongs to a different Republic Services account.",
        )
        return web.Response(status=403)

    # Keep the webhook ID, same-day report guard, etc.; refresh the rest.
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, **data, CONF_REFRESH_TOKEN: rotated}
    )

    # Close the re-auth prompt if one is open.
    for flow in hass.config_entries.flow.async_progress_by_handler(
        DOMAIN, match_context={"source": SOURCE_REAUTH}
    ):
        if flow.get("context", {}).get("entry_id") == entry.entry_id:
            hass.config_entries.flow.async_abort(flow["flow_id"])

    hass.config_entries.async_schedule_reload(entry.entry_id)
    _LOGGER.info("Republic Services reconnected through the bookmarklet")
    hass.bus.async_fire(EVENT_RECONNECTED, {"entry_title": entry.title})
    return web.Response(status=200, text="ok")
