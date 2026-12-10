"""Repairs issue + error log for an expired Republic Services sign-in."""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

REAUTH_DOCS_URL = (
    "https://github.com/fisherbln/ha-republic-services#re-authenticating"
)


def _issue_id(entry: ConfigEntry) -> str:
    return f"auth_expired_{entry.entry_id}"


def async_raise_auth_issue(
    hass: HomeAssistant, entry: ConfigEntry, reason: str
) -> None:
    """Log an error and show a Repairs issue (idempotent)."""
    _LOGGER.error(
        "Republic Services sign-in expired for '%s'; missed-pickup reports "
        "can't be filed until it is re-authenticated (%s)",
        entry.title,
        reason,
    )
    ir.async_create_issue(
        hass,
        DOMAIN,
        _issue_id(entry),
        is_fixable=False,
        is_persistent=False,
        severity=ir.IssueSeverity.ERROR,
        translation_key="auth_expired",
        translation_placeholders={"entry_title": entry.title},
        learn_more_url=REAUTH_DOCS_URL,
    )


def async_clear_auth_issue(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the Repairs issue once the sign-in works again."""
    ir.async_delete_issue(hass, DOMAIN, _issue_id(entry))
