"""One-click reconnect: a personal bookmarklet posts a fresh token to a webhook.

Flow: you sign in at republicservices.com and click your "Reconnect" bookmark.
The bookmarklet mints a refresh token in that tab (silent sign-in, so no
captcha) and POSTs it to this integration's webhook. The handler checks that the
token can see the same Republic account, swaps it in, closes any pending
re-auth prompt, reloads the integration, and answers with a status code the
bookmarklet turns into a plain message.

The webhook is registered BEFORE the integration signs in and is NOT removed
when setup fails, so it still works when the old sign-in is already dead at
start-up (which is exactly when it's needed).
"""

from __future__ import annotations

from datetime import timedelta
import html
import json
import logging
import time

from aiohttp import web

from homeassistant.components import webhook
from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.components.http.const import KEY_HASS_USER
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.network import NoURLAvailableError, get_url

from .api import RepublicApiError, RepublicAuthError, RepublicWrongAccountError
from .const import (
    CLIENT_ID,
    CONF_ACCOUNT_ID,
    CONF_REFRESH_TOKEN,
    CONF_SITE_ID,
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

# The bookmarklet, one statement per line for reading; build_bookmarklet()
# strips the line breaks. __HA__ / __WH__ / __CID__ are filled in per install.
# It must run on https://www.republicservices.com: the silent sign-in answers
# only to that origin. Every sign-in gets its own random state and nonce, and
# the hidden iframe is removed afterwards. Home Assistant already serves
# webhooks with CORS for any origin, so the bookmarklet can read the reply and
# say what happened. A real success says "reconnected": Home Assistant answers
# an unknown (replaced) webhook address with an empty 200.
# Keep "%" out of this code: browsers percent-decode javascript: URLs.
_BOOKMARKLET_SRC = r"""
(async()=>{const HA="__HA__",WH="__WH__",O="https://www.republicservices.com";
if(location.origin!==O){alert("Open www.republicservices.com, sign in, then click this bookmark on that tab.");return}
const C="__CID__",R=O+"/auth",A="https://my.republicservices.com",
u=b=>btoa(String.fromCharCode(...new Uint8Array(b))).replace(/\+/g,"-").replace(/\//g,"_").replace(/=+$/,""),
n=()=>u(crypto.getRandomValues(new Uint8Array(32))),
v=n(),s=n(),
h=u(await crypto.subtle.digest("SHA-256",new TextEncoder().encode(v))),
q=new URLSearchParams({client_id:C,response_type:"code",redirect_uri:R,audience:"https://rscom-rsa",
scope:"openid profile email offline_access",code_challenge:h,code_challenge_method:"S256",
prompt:"none",response_mode:"web_message",state:s,nonce:n()}),
f=document.createElement("iframe"),
p=await new Promise(res=>{let t;
function d(x){clearTimeout(t);window.removeEventListener("message",m);f.remove();res(x)}
function m(e){if(e.origin!==A)return;const x=e.data&&e.data.response;if(x&&x.state===s&&(x.code||x.error))d(x)}
window.addEventListener("message",m);f.style.display="none";f.src=A+"/authorize?"+q;
document.body.appendChild(f);t=setTimeout(()=>d({error:"timeout"}),1e4)});
if(!p.code){alert(p.error==="timeout"?"Republic Services didn't answer. Reload the page and click the bookmark again.":"You are not signed in to Republic Services on this tab. Sign in, then click the bookmark again.");return}
const r=await fetch(A+"/oauth/token",{method:"POST",headers:{"Content-Type":"application/json"},
body:JSON.stringify({grant_type:"authorization_code",client_id:C,code:p.code,code_verifier:v,redirect_uri:R})}),
j=await r.json().catch(()=>({}));
if(!j.refresh_token){alert("Republic did not return a token (HTTP "+r.status+"). Try again in a minute.");return}
const M={200:"Done: Home Assistant is reconnected to Republic Services.",
400:"Home Assistant didn't receive the sign-in. Click the bookmark again.",
401:"Republic rejected the new sign-in. Sign out, sign in again, then click the bookmark.",
403:"That sign-in can't see the Republic Services account set up in Home Assistant.",
404:"This bookmark is out of date. Copy the new one from the integration's Configure page.",
429:"Already reconnecting. Wait 10 seconds before trying again.",
502:"Home Assistant couldn't reach Republic Services. Try again in a few minutes."};
let x;try{x=await fetch(HA+"/api/webhook/"+WH,{method:"POST",headers:{"Content-Type":"text/plain"},
body:JSON.stringify({refresh_token:j.refresh_token})})}
catch(e){alert("Sent to Home Assistant, but couldn't read its reply. You'll get a notification if it reconnected. If not, check that "+HA+" opens from this computer, or copy a new bookmark from the Configure page.");return}
const y=await x.text().catch(()=>"");
alert(x.status===200&&y!=="reconnected"?M[404]:M[x.status]||"Home Assistant answered HTTP "+x.status+".")})();
"""

_BOOKMARKLET = "javascript:" + "".join(
    line.strip() for line in _BOOKMARKLET_SRC.strip().splitlines()
)

def build_bookmarklet(ha_url: str, webhook_id: str) -> str:
    """Return this install's personal Reconnect bookmarklet."""
    return (
        _BOOKMARKLET.replace("__HA__", ha_url.rstrip("/"))
        .replace("__WH__", webhook_id)
        .replace("__CID__", CLIENT_ID)
    )


def _reply(status: int, text: str = "") -> web.Response:
    return web.Response(status=status, text=text)


def bookmarklet_ha_url(hass: HomeAssistant) -> str:
    """The Home Assistant address the bookmarklet sends to.

    The bookmarklet runs on an HTTPS page, so it can only reach an HTTPS Home
    Assistant URL (an http:// one is blocked as mixed content). Raises
    NoURLAvailableError when there is none.
    """
    return get_url(hass, allow_internal=False, require_ssl=True, prefer_external=True)


# --- Bookmark page: Copy button and a link to drag to the bookmarks bar -----

_PAGE_PATH = f"/api/{DOMAIN}/bookmark/{{entry_id}}"
BOOKMARK_PAGE_LINK_MINUTES = 15
_PAGE_KEY = f"{DOMAIN}_bookmark_view"

_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Reconnect Republic bookmark</title>
<style>
:root{color-scheme:light dark;--fg:#1c1b1f;--muted:#5f5d66;--bg:#fafafa;--card:#fff;--line:#d9d7de;--accent:#03a9f4}
@media (prefers-color-scheme:dark){:root{--fg:#e6e1e5;--muted:#aaa6b0;--bg:#111;--card:#1c1b1f;--line:#3a3840}}
body{font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;color:var(--fg);background:var(--bg);margin:0;padding:24px}
main{max-width:640px;margin:0 auto}
h1{font-size:22px;margin:0 0 8px}
h2{font-size:17px;margin:0 0 8px}
p,li{color:var(--muted)} b{color:var(--fg)}
section{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin:16px 0}
.drag{display:inline-block;padding:10px 16px;border-radius:999px;background:var(--accent);color:#fff;font-weight:600;text-decoration:none;cursor:grab}
button{font:inherit;font-weight:600;padding:10px 18px;border-radius:999px;border:0;background:var(--accent);color:#fff;cursor:pointer}
textarea{width:100%;box-sizing:border-box;margin-top:12px;height:96px;font:12px/1.4 ui-monospace,Menlo,monospace;color:var(--fg);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:8px}
#status{margin-left:10px;font-weight:600;color:var(--fg)}
</style></head><body><main>
<h1>Your Reconnect Republic bookmark</h1>
<p>When Home Assistant's sign-in to Republic Services expires, sign in at
<b>republicservices.com</b> and click this bookmark on that tab. It reconnects
Home Assistant and tells you whether it worked.</p>
<section><h2>On a computer: drag it to your bookmarks bar</h2>
<p><a class="drag" id="bm" href="__BM__">Reconnect Republic</a></p>
<p id="draghint">Drag the blue button onto your bookmarks bar. (Clicking it here does nothing.)</p></section>
<section><h2>Or copy it</h2>
<button id="copy" type="button">Copy bookmark</button><span id="status" role="status"></span>
<p>Then bookmark any page, edit that bookmark, name it <b>Reconnect Republic</b>,
and paste over its URL. On iPhone: Share, Add Bookmark, then edit it in
Bookmarks and paste over the address.</p>
<textarea id="code" readonly aria-label="Bookmark code">__BM__</textarea></section>
<p>Keep this private: it contains your Home Assistant's reconnect address.</p>
</main><script>
(function(){
var code=document.getElementById("code"),status=document.getElementById("status");
function done(ok){status.textContent=ok?"Copied":"Press Cmd+C (or Ctrl+C) to copy";}
document.getElementById("copy").addEventListener("click",function(){
  code.focus();code.select();
  if(navigator.clipboard&&window.isSecureContext){
    navigator.clipboard.writeText(code.value).then(function(){done(true)},function(){done(document.execCommand("copy"))});
  }else{done(document.execCommand("copy"));}
});
document.getElementById("bm").addEventListener("click",function(e){
  e.preventDefault();document.getElementById("draghint").textContent="Drag the button onto your bookmarks bar instead of clicking it, or use Copy below.";
});
})();
</script></body></html>
"""


def render_bookmark_page(bookmarklet: str) -> str:
    """HTML page with the bookmarklet as a draggable link and a Copy button."""
    return _PAGE.replace("__BM__", html.escape(bookmarklet, quote=True))


@callback
def async_ensure_bookmark_view(hass: HomeAssistant) -> None:
    """Serve the bookmark page (once per Home Assistant run)."""
    if hass.data.get(_PAGE_KEY):
        return
    hass.http.register_view(BookmarkPageView())
    hass.data[_PAGE_KEY] = True


@callback
def async_bookmark_page_link(hass: HomeAssistant, entry: ConfigEntry) -> str:
    """A short-lived signed link to the entry's bookmark page.

    Signed for the admin who opened the Configure dialog, so the page opens in a
    new tab without signing in again.
    """
    return async_sign_path(
        hass,
        _PAGE_PATH.format(entry_id=entry.entry_id),
        timedelta(minutes=BOOKMARK_PAGE_LINK_MINUTES),
    )


class BookmarkPageView(HomeAssistantView):
    """GET the personal bookmark page (admins only)."""

    url = _PAGE_PATH
    name = f"api:{DOMAIN}:bookmark"
    requires_auth = True

    async def get(self, request: web.Request, entry_id: str) -> web.Response:
        hass = request.app[KEY_HASS]
        user = request.get(KEY_HASS_USER)
        if user is None or not user.is_admin:
            return web.Response(status=403, text="Only an administrator can open this page.")
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN or not entry.data.get(CONF_WEBHOOK_ID):
            return web.Response(status=404, text="Unknown Republic Services setup.")
        try:
            ha_url = bookmarklet_ha_url(hass)
        except NoURLAvailableError:
            return web.Response(
                status=409,
                text="Home Assistant has no HTTPS external URL. Set one under "
                "Settings > System > Network.",
            )
        return web.Response(
            text=render_bookmark_page(
                build_bookmarklet(ha_url, entry.data[CONF_WEBHOOK_ID])
            ),
            content_type="text/html",
            headers={"Cache-Control": "no-store"},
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
    """Unregister the entry's webhook (entry deleted, or address replaced)."""
    webhook_id = entry.data.get(CONF_WEBHOOK_ID)
    registered: set[str] = hass.data.setdefault(_REGISTERED_KEY, set())
    if webhook_id and webhook_id in registered:
        webhook.async_unregister(hass, webhook_id)
        registered.discard(webhook_id)
    _LAST_ATTEMPT.pop(entry.entry_id, None)


@callback
def async_regenerate_webhook(hass: HomeAssistant, entry: ConfigEntry) -> str:
    """Replace the reconnect address; the old bookmark stops working."""
    async_remove_webhook(hass, entry)
    webhook_id = webhook.async_generate_id()
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_WEBHOOK_ID: webhook_id}
    )
    async_ensure_webhook(hass, entry)
    return webhook_id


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
    if entry is None or entry.disabled_by is not None:
        return _reply(404)

    # Each post costs a sign-in at Republic; don't let repeats hammer it.
    now = time.monotonic()
    if now - _LAST_ATTEMPT.get(entry.entry_id, 0.0) < WEBHOOK_MIN_INTERVAL_SECONDS:
        return _reply(429)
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
        return _reply(400)

    saved: list[str] = []

    async def _save_verified_token(rotated: str) -> None:
        # Right account: keep the working token now, before the slower lookups.
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_REFRESH_TOKEN: rotated}
        )
        saved.append(rotated)

    try:
        rotated, data = await async_discover(
            async_get_clientsession(hass),
            token,
            expected_account_id=str(entry.data[CONF_ACCOUNT_ID]),
            expected_site_id=entry.data.get(CONF_SITE_ID),
            on_account_verified=_save_verified_token,
        )
    except RepublicAuthError:
        _async_fail(
            hass,
            entry,
            "rejected",
            "Republic rejected the token. Sign in again on republicservices.com "
            "and click the bookmark once more.",
        )
        return _reply(401)
    except RepublicWrongAccountError:
        _async_fail(
            hass,
            entry,
            "wrong_account",
            "That sign-in can't see the Republic Services account set up here.",
        )
        return _reply(403)
    except RepublicApiError as err:
        if not saved:
            _async_fail(hass, entry, "cannot_connect", str(err))
            return _reply(502)
        # The token is good and already stored; only the cart refresh failed.
        # Keep the carts we have and carry on.
        _LOGGER.warning(
            "Republic Services reconnected, but the cart list couldn't be "
            "refreshed (%s); keeping the existing carts",
            err,
        )
        rotated, data = saved[-1], {}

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
    return _reply(200, "reconnected")
