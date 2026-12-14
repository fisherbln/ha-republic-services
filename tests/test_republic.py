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
