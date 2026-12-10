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

# --- Config entry keys -----------------------------------------------------
CONF_REFRESH_TOKEN = "refresh_token"
CONF_ACCOUNT_ID = "account_id"
CONF_SITE_ID = "site_id"
CONF_CARTS = "carts"  # list of cart dicts (see below)
CONF_LAST_REPORTS = "last_reports"  # {container_id: "YYYY-MM-DD"}

# Each cart dict:
#   key                -> stable friendly key (trash/recycle/yard_cart/yard_bags)
#   name               -> display name
#   container_id       -> e.g. "56890993"
#   info_pro_container_id -> e.g. "34604629410000104"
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

REQUEST_TYPE_MISSED_PICKUP = "missed-pickup"
