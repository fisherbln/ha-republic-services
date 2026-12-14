"""Constants for the Republic Services integration."""

from __future__ import annotations

DOMAIN = "republic_services"

# --- Auth0 / OAuth (Republic's public SPA client) --------------------------
# These are the same values the republicservices.com web app uses. They are not
# secrets: the client is a public PKCE client. The per-user secret is the
# refresh token, which is stored in the config entry, never here.
AUTH_DOMAIN = "https://my.republicservices.com"
TOKEN_URL = f"{AUTH_DOMAIN}/oauth/token"
AUTHORIZE_URL = f"{AUTH_DOMAIN}/authorize"
CLIENT_ID = "bkJ9bYB0BG0y5gCSST5WZ62O9ZSqSAbM"
REDIRECT_URI = "https://www.republicservices.com/auth"
AUDIENCE = "https://rscom-rsa"
SCOPE = "openid profile email offline_access"

# --- API -------------------------------------------------------------------
API_BASE = "https://www.republicservices.com"
# A browser-like UA keeps us clear of any naive bot filtering. The API itself
# authorises on the Bearer token, not the UA.
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"
)

# Refresh the access token when it has less than this many seconds of life left.
ACCESS_TOKEN_MIN_REMAINING = 300
# Access tokens last 24h; we also refresh on this cadence to keep the rotating
# refresh-token family alive and to detect its death early.
KEEPALIVE_INTERVAL_HOURS = 12
# How often the coordinator refreshes pickup data.
COORDINATOR_INTERVAL_HOURS = 6
# Give up on any single call to Republic after this long.
REQUEST_TIMEOUT_SECONDS = 30

# --- Config entry keys -----------------------------------------------------
CONF_REFRESH_TOKEN = "refresh_token"
CONF_ACCOUNT_ID = "account_id"
CONF_SITE_ID = "site_id"
CONF_CARTS = "carts"  # list of cart dicts (see below)
CONF_LAST_REPORTS = "last_reports"  # {container_id: "YYYY-MM-DD"}

# Each cart dict:
#   key                -> stable friendly key (trash/recycle/yard_cart/yard_bags)
#   name               -> display name
#   container_id       -> e.g. "30000004"
#   info_pro_container_id -> e.g. "10000000010000104"
#   product_description -> e.g. "YARD WASTE CART 95/96 GAL"
CART_KEY = "key"
CART_NAME = "name"
CART_CONTAINER_ID = "container_id"
CART_INFOPRO_ID = "info_pro_container_id"
CART_PRODUCT_DESC = "product_description"
CART_NEXT_SERVICE = "next_service_days"

# --- Service ---------------------------------------------------------------
SERVICE_REPORT_MISSED_PICKUP = "report_missed_pickup"
ATTR_CART = "cart"
ATTR_NOTE = "note"

# Event fired after a report is filed (for automations / notifications).
EVENT_REPORT_FILED = "republic_services_report_filed"

# One-click reconnect: the bookmarklet posts a fresh token to this webhook.
CONF_WEBHOOK_ID = "webhook_id"
EVENT_RECONNECTED = "republic_services_reconnected"
EVENT_RECONNECT_FAILED = "republic_services_reconnect_failed"
# Ignore webhook posts that arrive faster than this (each one costs a sign-in).
WEBHOOK_MIN_INTERVAL_SECONDS = 10

REQUEST_TYPE_MISSED_PICKUP = "missed-pickup"

# Links shown in the UI text (passed as placeholders; hassfest keeps URLs out of
# strings.json).
REPUBLIC_SIGN_IN_URL = "https://www.republicservices.com/account/dashboard"
DOCS_URL = "https://github.com/fisherbln/ha-republic-services"
TOKEN_DOCS_URL = f"{DOCS_URL}#getting-a-token"
REAUTH_DOCS_URL = f"{DOCS_URL}#re-authenticating"
UI_LINKS = {"republic_url": REPUBLIC_SIGN_IN_URL, "docs_url": TOKEN_DOCS_URL}
