"""End-to-end tests for republic_services against a fake Republic API."""
import base64, json, shutil, subprocess, time

import pytest
from homeassistant.config_entries import ConfigEntryState, SOURCE_REAUTH
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events

from custom_components.republic_services.const import (
    DOMAIN, CONF_REFRESH_TOKEN, CONF_WEBHOOK_ID, TOKEN_URL,
    EVENT_RECONNECTED, EVENT_RECONNECT_FAILED, EVENT_REPORT_FILED,
)

API = "https://www.republicservices.com"
ACCT, SITE = "100000000001", "20000001"
CARTS = [
    {"key": "trash", "name": "Waste Cart 64/65 Gal", "container_id": "30000001",
     "info_pro_container_id": "10000000010000101", "product_description": "WASTE CART 64/65 GAL"},
    {"key": "yard_cart", "name": "Yard Waste Cart 95/96 Gal", "container_id": "30000004",
     "info_pro_container_id": "10000000010000104", "product_description": "YARD WASTE CART 95/96 GAL"},
]
CONTAINERS = [
    {"containerCategory": "Residential", "containerId": c["container_id"],
     "infoProContainerId": c["info_pro_container_id"],
     "productDescription": c["product_description"], "nextServiceDays": ["2026-12-16"]}
    for c in CARTS
]

def jwt():
    b = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{b({})}.{b({'exp': time.time() + 86400, 'iat': time.time()})}.sig"

def entry_data(token="rt-old"):
    return {CONF_REFRESH_TOKEN: token, "account_id": ACCT, "site_id": SITE, "carts": CARTS,
            "latitude": "40.0", "longitude": "-90.0", "address_line1": "123 EXAMPLE ST"}

def mock_token_ok(aioclient_mock, new="rt-rotated"):
    aioclient_mock.post(TOKEN_URL, json={"access_token": jwt(), "refresh_token": new, "expires_in": 86400})

def mock_token_dead(aioclient_mock):
    aioclient_mock.post(TOKEN_URL, status=403, json={"error": "invalid_grant", "error_description": "Unknown or invalid refresh token."})

def mock_account(aioclient_mock, acct=ACCT):
    aioclient_mock.get(f"{API}/api/v2/mr/users/default?refresh=false",
                       json={"data": {"accounts": [{"accountId": acct}],
                                      "contact": {"firstName": "Pat", "lastName": "Example",
                                                  "emails": [{"email": "pat@example.com", "type": "Primary"}],
                                                  "phones": [{"areaCode": "555", "phoneNumber": "0100", "type": "Mobile"}]}}})
    aioclient_mock.get(f"{API}/api/v1/mr/accounts/{acct}/sites?pageNumber=1&pageSize=1000&refresh=false",
                       json={"data": [{"siteId": SITE, "siteAddress": {"addressLine1": "123 EXAMPLE ST", "latitude": "40.0", "longitude": "-90.0"}}]})
    aioclient_mock.post(f"{API}/api/v2/mr/accounts/{acct}/sites/{SITE}/containers", json={"data": CONTAINERS})
    aioclient_mock.post(f"{API}/api/v1/pickup/service-history",
                        json={"data": {"serviceHistory": [{"status": "SERVICED", "routeDate": "2026-12-09", "routeStatus": "ROUTE_COMPLETED"}]}})

def conn_entity(hass):
    [eid] = [s.entity_id for s in hass.states.async_all("binary_sensor") if "republic" in s.entity_id]
    return eid


async def test_setup_ok(hass: HomeAssistant, aioclient_mock):
    mock_token_ok(aioclient_mock); mock_account(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data=entry_data(), unique_id=ACCT)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_REFRESH_TOKEN] == "rt-rotated", "rotated token must be persisted"
    assert entry.data.get(CONF_WEBHOOK_ID), "webhook id must be created"
    assert hass.states.get(conn_entity(hass)).state == "on"
    nxt = [s for s in hass.states.async_all("sensor") if "republic" in s.entity_id]
    assert len(nxt) == 2 and all(s.state == "2026-12-16" for s in nxt)


async def test_dead_token_raises_issue_and_keeps_webhook(hass: HomeAssistant, aioclient_mock, hass_client_no_auth):
    mock_token_dead(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data={**entry_data(), CONF_WEBHOOK_ID: "wh-test-1"}, unique_id=ACCT)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"auth_expired_{entry.entry_id}") is not None
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN, match_context={"source": SOURCE_REAUTH})
    assert len(flows) == 1, "re-auth prompt must be open"
    # The webhook must still answer even though setup failed.
    client = await hass_client_no_auth()
    resp = await client.post("/api/webhook/wh-test-1", data="{}", headers={"Content-Type": "text/plain"})
    assert resp.status == 400  # handler ran (no token in body)


async def test_webhook_reconnect_end_to_end(hass: HomeAssistant, aioclient_mock, hass_client_no_auth):
    mock_token_dead(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data={**entry_data(), CONF_WEBHOOK_ID: "wh-test-2"}, unique_id=ACCT)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR

    # Republic now accepts the fresh token the bookmarklet sends.
    aioclient_mock.clear_requests()
    mock_token_ok(aioclient_mock, new="rt-after-reconnect"); mock_account(aioclient_mock)
    events = async_capture_events(hass, EVENT_RECONNECTED)

    client = await hass_client_no_auth()
    resp = await client.post("/api/webhook/wh-test-2", data=json.dumps({"refresh_token": "rt-from-bookmarklet"}),
                             headers={"Content-Type": "text/plain"})
    assert resp.status == 200
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED, "entry must reload and come back"
    assert entry.data[CONF_REFRESH_TOKEN] == "rt-after-reconnect"
    assert entry.data[CONF_WEBHOOK_ID] == "wh-test-2", "webhook id must survive"
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"auth_expired_{entry.entry_id}") is None, "repair must clear"
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN, match_context={"source": SOURCE_REAUTH}), "re-auth prompt must close"
    assert len(events) == 1
    assert hass.states.get(conn_entity(hass)).state == "on"


async def test_webhook_rejects_other_account(hass: HomeAssistant, aioclient_mock, hass_client_no_auth):
    mock_token_ok(aioclient_mock); mock_account(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data={**entry_data(), CONF_WEBHOOK_ID: "wh-test-3"}, unique_id=ACCT)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    before = dict(entry.data)

    aioclient_mock.clear_requests()
    mock_token_ok(aioclient_mock, new="rt-stranger"); mock_account(aioclient_mock, acct="900000000009")
    events = async_capture_events(hass, EVENT_RECONNECT_FAILED)
    client = await hass_client_no_auth()
    resp = await client.post("/api/webhook/wh-test-3", data=json.dumps({"refresh_token": "someone-elses"}),
                             headers={"Content-Type": "text/plain"})
    assert resp.status == 403
    await hass.async_block_till_done()
    assert entry.data[CONF_REFRESH_TOKEN] == before[CONF_REFRESH_TOKEN], "must not swap in a stranger's token"
    assert events and events[0].data["reason"] == "wrong_account"


async def test_webhook_rate_limit_and_unknown_id(hass: HomeAssistant, aioclient_mock, hass_client_no_auth):
    mock_token_ok(aioclient_mock); mock_account(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data={**entry_data(), CONF_WEBHOOK_ID: "wh-test-4"}, unique_id=ACCT)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_client_no_auth()
    r1 = await client.post("/api/webhook/wh-test-4", data="{}", headers={"Content-Type": "text/plain"})
    r2 = await client.post("/api/webhook/wh-test-4", data="{}", headers={"Content-Type": "text/plain"})
    assert r1.status == 400 and r2.status == 429
    r3 = await client.post("/api/webhook/not-a-real-id", data="{}", headers={"Content-Type": "text/plain"})
    assert r3.status == 200  # HA's own behaviour for unknown webhooks; handler never runs


async def test_options_flow_shows_bookmarklet(hass: HomeAssistant, aioclient_mock, tmp_path):
    await hass.config.async_update(external_url="https://ha.example.org")
    mock_token_ok(aioclient_mock); mock_account(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data={**entry_data(), CONF_WEBHOOK_ID: "wh-test-5"}, unique_id=ACCT)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "form" and result["step_id"] == "init"
    bm = result["description_placeholders"]["bookmarklet"]
    assert bm.startswith("javascript:") and "https://ha.example.org" in bm and "wh-test-5" in bm
    assert "__HA__" not in bm and "__WH__" not in bm and "__CID__" not in bm
    assert 'state:"ha"' not in bm and "state:s" in bm, "state must be random per sign-in"
    assert "location.origin!==O" in bm and "f.remove()" in bm
    assert "no-cors" not in bm, "the bookmarklet must read Home Assistant's reply"
    assert "%" not in bm, "browsers percent-decode javascript: URLs"
    js = tmp_path / "bookmarklet.js"
    js.write_text(bm[len("javascript:"):])
    if shutil.which("node"):
        assert subprocess.run(["node", "--check", str(js)]).returncode == 0, "bookmarklet must be valid JS"
    done = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert done["type"] == "create_entry"


async def test_options_flow_needs_https_url(hass: HomeAssistant, aioclient_mock):
    mock_token_ok(aioclient_mock); mock_account(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data={**entry_data(), CONF_WEBHOOK_ID: "wh-test-6"}, unique_id=ACCT)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "abort" and result["reason"] == "no_url"


async def test_report_service(hass: HomeAssistant, aioclient_mock):
    mock_token_ok(aioclient_mock); mock_account(aioclient_mock)
    aioclient_mock.post(f"{API}/api/v1/mr/accounts/{ACCT}/create-case", json={"data": {"confirmationReference": "CONF123"}})
    entry = MockConfigEntry(domain=DOMAIN, data=entry_data(), unique_id=ACCT)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    events = async_capture_events(hass, EVENT_REPORT_FILED)
    resp = await hass.services.async_call(DOMAIN, "report_missed_pickup", {"cart": "yard_cart", "note": "t"},
                                          blocking=True, return_response=True)
    assert resp["confirmation"] == "CONF123" and resp["cart"] == "yard_cart"
    body = [c for c in aioclient_mock.mock_calls if str(c[1]).endswith("/create-case")][0][2]
    assert body["requestType"] == "missed-pickup" and body["containerId"] == "30000004" and body["siteId"] == SITE
    assert body["poNumber"] == "Pat Example" and body["email"] == "pat@example.com" and body["phoneNumber"] == "5550100"
    assert len(events) == 1
    # Same cart again today is refused locally.
    with pytest.raises(Exception):
        await hass.services.async_call(DOMAIN, "report_missed_pickup", {"cart": "yard_cart"}, blocking=True, return_response=True)


async def test_reauth_form_rejects_other_account(hass: HomeAssistant, aioclient_mock):
    mock_token_dead(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data={**entry_data(), CONF_WEBHOOK_ID: "wh-test-7"}, unique_id=ACCT)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN, match_context={"source": SOURCE_REAUTH})
    aioclient_mock.clear_requests()
    mock_token_ok(aioclient_mock); mock_account(aioclient_mock, acct="900000000009")
    res = await hass.config_entries.flow.async_configure(flow["flow_id"], {CONF_REFRESH_TOKEN: "x"})
    assert res["type"] == "form" and res["errors"] == {"base": "wrong_account"}


# --- v0.1.5 ---------------------------------------------------------------

OTHER = "100000000002"


async def _setup_dead(hass, aioclient_mock, wh):
    mock_token_dead(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data={**entry_data(), CONF_WEBHOOK_ID: wh}, unique_id=ACCT)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    aioclient_mock.clear_requests()
    return entry


async def _post(hass_client_no_auth, wh, body=None, **headers):
    client = await hass_client_no_auth()
    return await client.post(f"/api/webhook/{wh}", data=json.dumps(body) if body else "{}",
                             headers={"Content-Type": "text/plain", **headers})


async def test_reconnect_uses_the_pinned_account(hass: HomeAssistant, aioclient_mock, hass_client_no_auth):
    """A login with two accounts: the entry's account is used, not the first listed."""
    entry = await _setup_dead(hass, aioclient_mock, "wh-pin")
    mock_token_ok(aioclient_mock, new="rt-pinned")
    aioclient_mock.get(f"{API}/api/v2/mr/users/default?refresh=false",
                       json={"data": {"accounts": [{"accountId": OTHER}, {"accountId": ACCT}], "contact": {}}})
    other_site = "29999999"
    aioclient_mock.get(f"{API}/api/v1/mr/accounts/{OTHER}/sites?pageNumber=1&pageSize=1000&refresh=false",
                       json={"data": [{"siteId": other_site, "siteAddress": {"addressLine1": "9 ELSEWHERE"}}]})
    aioclient_mock.post(f"{API}/api/v2/mr/accounts/{OTHER}/sites/{other_site}/containers", json={"data": CONTAINERS})
    mock_account(aioclient_mock)  # the entry's own account (its users mock is shadowed by the one above)
    resp = await _post(hass_client_no_auth, "wh-pin", {"refresh_token": "fresh"})
    assert resp.status == 200
    await hass.async_block_till_done()
    assert entry.data["account_id"] == ACCT and entry.data["site_id"] == SITE
    assert entry.data[CONF_REFRESH_TOKEN] == "rt-pinned"
    assert not any(f"/accounts/{OTHER}/" in str(c[1]) for c in aioclient_mock.mock_calls), \
        "the other account must not even be looked at"


async def test_reconnect_keeps_token_when_cart_lookup_fails(hass: HomeAssistant, aioclient_mock, hass_client_no_auth):
    entry = await _setup_dead(hass, aioclient_mock, "wh-keep")
    events = async_capture_events(hass, EVENT_RECONNECTED)
    mock_token_ok(aioclient_mock, new="rt-kept")
    aioclient_mock.get(f"{API}/api/v1/mr/accounts/{ACCT}/sites?pageNumber=1&pageSize=1000&refresh=false",
                       status=500, text="<html>oops</html>")
    mock_account(aioclient_mock)  # its sites mock is shadowed by the 500 above
    resp = await _post(hass_client_no_auth, "wh-keep", {"refresh_token": "fresh"})
    assert resp.status == 200
    await hass.async_block_till_done()
    assert entry.data[CONF_REFRESH_TOKEN] == "rt-kept", "a verified token must never be lost"
    assert entry.data["carts"] == CARTS, "existing carts are kept"
    assert entry.state is ConfigEntryState.LOADED and len(events) == 1


async def test_webhook_reply_is_readable_by_republic_page(  # HA adds CORS for webhooks
hass: HomeAssistant, aioclient_mock, hass_client_no_auth):
    entry = await _setup_dead(hass, aioclient_mock, "wh-cors")
    mock_token_ok(aioclient_mock); mock_account(aioclient_mock)
    resp = await _post(hass_client_no_auth, "wh-cors", {"refresh_token": "fresh"},
                       Origin="https://www.republicservices.com")
    assert resp.status == 200 and await resp.text() == "reconnected"
    assert resp.headers.get("Access-Control-Allow-Origin") == "https://www.republicservices.com"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def test_webhook_ignores_disabled_entry(hass: HomeAssistant, aioclient_mock, hass_client_no_auth):
    mock_token_ok(aioclient_mock); mock_account(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data={**entry_data(), CONF_WEBHOOK_ID: "wh-off"}, unique_id=ACCT)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    from homeassistant.config_entries import ConfigEntryDisabler
    await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    calls = len(aioclient_mock.mock_calls)
    resp = await _post(hass_client_no_auth, "wh-off", {"refresh_token": "fresh"})
    assert resp.status == 404
    assert len(aioclient_mock.mock_calls) == calls, "a disabled entry must not sign in"


async def test_options_can_replace_the_reconnect_address(hass: HomeAssistant, aioclient_mock, hass_client_no_auth):
    await hass.config.async_update(external_url="https://ha.example.org")
    mock_token_ok(aioclient_mock); mock_account(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data={**entry_data(), CONF_WEBHOOK_ID: "wh-old"}, unique_id=ACCT)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"regenerate": True})
    assert result["type"] == "form" and result["step_id"] == "regenerated"
    new_id = entry.data[CONF_WEBHOOK_ID]
    assert new_id != "wh-old" and new_id in result["description_placeholders"]["bookmarklet"]
    old = await _post(hass_client_no_auth, "wh-old", {"refresh_token": "x"})
    assert old.status == 200 and await old.text() != "reconnected", "old address must be gone"
    new = await _post(hass_client_no_auth, new_id)
    assert new.status == 400, "new address must answer"
    done = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert done["type"] == "create_entry"


async def test_history_auth_error_starts_reauth(hass: HomeAssistant, aioclient_mock):
    from unittest.mock import patch
    from custom_components.republic_services.api import RepublicApi, RepublicAuthError
    mock_token_ok(aioclient_mock); mock_account(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data=entry_data(), unique_id=ACCT)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    with patch.object(RepublicApi, "async_get_service_history", side_effect=RepublicAuthError("dead")):
        await coordinator.async_refresh()
        await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"auth_expired_{entry.entry_id}") is not None
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN, match_context={"source": SOURCE_REAUTH})


async def test_non_json_reply_is_a_clean_error(hass: HomeAssistant, aioclient_mock):
    mock_token_ok(aioclient_mock)
    aioclient_mock.get(f"{API}/api/v2/mr/users/default?refresh=false", text="<html>maintenance</html>")
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_REFRESH_TOKEN: "t"})
    assert result["type"] == "form" and result["errors"] == {"base": "cannot_connect"}


async def test_timeout_is_transient(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.post(TOKEN_URL, exc=TimeoutError())
    entry = MockConfigEntry(domain=DOMAIN, data=entry_data(), unique_id=ACCT)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"auth_expired_{entry.entry_id}") is None


async def test_user_flow_creates_entry(hass: HomeAssistant, aioclient_mock):
    mock_token_ok(aioclient_mock, new="rt-first"); mock_account(aioclient_mock)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    field = result["data_schema"].schema
    [key] = list(field)
    assert field[key].config["type"] == "password"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_REFRESH_TOKEN: " t "})
    await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    assert result["data"][CONF_REFRESH_TOKEN] == "rt-first" and result["data"]["account_id"] == ACCT
    assert result["title"] == "Republic Services (123 EXAMPLE ST)"


# --- v0.1.6: bookmark page with Copy button ------------------------------

async def test_bookmark_page(hass: HomeAssistant, aioclient_mock, hass_client, hass_client_no_auth,
                             hass_access_token, hass_read_only_access_token):
    import html as _html
    from yarl import URL
    from homeassistant.components.http.auth import async_sign_path
    await hass.config.async_update(external_url="https://ha.example.org")
    mock_token_ok(aioclient_mock); mock_account(aioclient_mock)
    entry = MockConfigEntry(domain=DOMAIN, data={**entry_data(), CONF_WEBHOOK_ID: "wh-page"}, unique_id=ACCT)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # The Configure dialog links to the page with a signed, short-lived link.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    link = result["description_placeholders"]["bookmark_page"]
    assert link.startswith(f"/api/{DOMAIN}/bookmark/{entry.entry_id}?authSig=")

    # An admin (signed in) gets the page: draggable link, Copy button, escaped code.
    client = await hass_client()
    page = await client.get(f"/api/{DOMAIN}/bookmark/{entry.entry_id}")
    assert page.status == 200 and page.headers["Content-Type"].startswith("text/html")
    body = await page.text()
    assert 'id="copy"' in body and 'class="drag"' in body
    [href] = [l.split('href="', 1)[1].split('"', 1)[0] for l in body.splitlines() if 'class="drag"' in l]
    bm = _html.unescape(href)
    assert bm.startswith("javascript:") and "wh-page" in bm and "https://ha.example.org" in bm
    assert '"' not in href, "quotes must be escaped inside the attribute"
    assert page.headers.get("Cache-Control") == "no-store"

    # A signed link made for the admin opens without a sign-in.
    admin_rt = hass.auth.async_validate_access_token(hass_access_token)
    signed = async_sign_path(hass, f"/api/{DOMAIN}/bookmark/{entry.entry_id}", __import__("datetime").timedelta(minutes=5),
                             refresh_token_id=admin_rt.id)
    anon = await hass_client_no_auth()
    assert (await anon.get(signed)).status == 200
    # No signature: refused. Tampered signature: refused.
    assert (await anon.get(f"/api/{DOMAIN}/bookmark/{entry.entry_id}")).status == 401
    assert (await anon.get(str(URL(signed).with_query(authSig="x")))).status == 401
    # A non-admin user: refused.
    ro_rt = hass.auth.async_validate_access_token(hass_read_only_access_token)
    ro_signed = async_sign_path(hass, f"/api/{DOMAIN}/bookmark/{entry.entry_id}", __import__("datetime").timedelta(minutes=5),
                                refresh_token_id=ro_rt.id)
    assert (await anon.get(ro_signed)).status == 403
    # Unknown entry.
    assert (await client.get(f"/api/{DOMAIN}/bookmark/nope")).status == 404


async def test_bookmark_page_copy_button_runs(hass: HomeAssistant, tmp_path):
    """The page's script parses, and the page shows the code exactly."""
    import html as _html, re
    from custom_components.republic_services.reconnect import build_bookmarklet, render_bookmark_page
    bm = build_bookmarklet("https://ha.example.org", "wh-x")
    page = render_bookmark_page(bm)
    script = re.search(r"<script>(.*)</script>", page, re.S).group(1)
    js = tmp_path / "page.js"; js.write_text(script)
    if shutil.which("node"):
        assert subprocess.run(["node", "--check", str(js)]).returncode == 0
    ta = re.search(r'<textarea[^>]*>(.*)</textarea>', page, re.S).group(1)
    assert _html.unescape(ta) == bm
    assert "<script" not in ta
