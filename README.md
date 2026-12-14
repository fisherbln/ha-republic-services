# Republic Services — Home Assistant integration

Files a **missed-pickup report** with Republic Services straight from Home
Assistant, with no browser and no Mac involved once it's set up. It signs itself
in using a rotating refresh token, so it keeps working unattended.

## What's in the box

```
custom_components/republic_services/     the integration
bootstrap/
  republic_token_bookmarklet.js          readable source of the one-time token grabber
  republic_token_bookmarklet.txt         the same, minified as a javascript: bookmarklet
ha-config/
  automation_report_confirmation.yaml    Pushover confirmation when a report is filed
  dashboard_report_card.yaml             four cart buttons with a confirm dialog
```

## How the sign-in works (and why the bootstrap step exists)

Republic's login is captcha-protected, so nothing can log in headless. But once
you're signed in in a normal browser, Republic will silently issue a **rotating
refresh token** (confirmed working). That token is the one thing Home Assistant
needs. After that, HA refreshes its own 24-hour access token on its own — Mac
closed, phone away — and files reports through the same API the website uses.

"Rotating" means each refresh invalidates the old token and returns a new one.
The integration serialises refreshes behind a lock and saves each new token
before continuing, so it never trips Auth0's token-reuse revocation. It also
refreshes every 12 hours to keep the token family alive, and if the family ever
dies (absolute expiry — unknown, likely a few weeks) it starts a re-auth flow
and you just run the bootstrap again.

## Install

1. **Copy the integration** onto the HA box:
   `custom_components/republic_services/` → `/config/custom_components/republic_services/`
   (via Studio Code Server, Samba, or your usual route).
2. **Restart Home Assistant.**
3. **Get a refresh token** (see [Getting a token](#getting-a-token)).
4. **Add the integration:** Settings → Devices & Services → Add Integration →
   *Republic Services* → paste the refresh token.
   It discovers your account, site and carts automatically.
5. **Add the confirmation automation** (`ha-config/automation_report_confirmation.yaml`)
   and **the dashboard card** (`ha-config/dashboard_report_card.yaml`).

## Getting a token

1. Sign in to <https://www.republicservices.com> in any browser.
2. On that tab, run the bootstrap, either way:
   - **Console:** open DevTools (Chrome `Cmd+Option+J`), paste the contents of
     `bootstrap/republic_token_bookmarklet.js`, press Enter. Chrome may ask you
     to type `allow pasting` first.
   - **Bookmark:** save the whole line from
     `bootstrap/republic_token_bookmarklet.txt` (it starts with `javascript:`)
     as a bookmark's URL, then click it on the signed-in tab.
3. A box appears with a refresh token. Copy it.

Each token works **once**: Home Assistant swaps it for a new one the moment it
signs in, even if setup then fails. If a setup attempt fails, get a fresh token.

## Re-authenticating

The integration keeps its own sign-in alive, but Republic will eventually end
it (expiry not known yet; likely weeks). When that happens:

- `binary_sensor.<…>_account_connection` turns **off**,
- an error appears in **Settings → System → Repairs** and in the log,
- Home Assistant shows a **Reconfigure** prompt under Settings → Devices &
  services.

### One-click reconnect (recommended)

Once the integration is set up it creates a private reconnect address, and its
**Configure** page (Settings → Devices & services → Republic Services →
Configure) shows a personal **Reconnect** bookmarklet. Save it as a bookmark
once. Then reconnecting is:

1. Sign in at <https://www.republicservices.com>.
2. Click the bookmark on that tab.

The bookmarklet signs in silently (no captcha, since you just signed in), sends
the fresh token to Home Assistant's webhook, and Home Assistant checks it
belongs to the **same Republic account**, swaps it in, closes the re-auth
prompt, clears the repair and reloads. It fires
`republic_services_reconnected` on success and
`republic_services_reconnect_failed` (with `reason`: `rejected`,
`wrong_account`, `cannot_connect`, `no_token`) otherwise, so an automation can
notify you either way (`ha-config/automation_reconnect_result.yaml`).

Notes:
- It needs an **HTTPS external URL** (Settings → System → Network); a page on
  republicservices.com can't send to an `http://` address.
- The webhook accepts only POSTs, ignores repeats within 10 seconds, and never
  stores a token for a different account. Treat the bookmarklet like a
  password: it contains the reconnect address.
- It works in desktop browsers. iPhone Safari can run bookmarklets, but saving
  one there is fiddly.

### By hand

Get a fresh token ([above](#getting-a-token)), open the Reconfigure prompt, and
paste it. The repair clears itself once the integration reconnects.

## Using it

- **From the dashboard:** tap a cart button → confirm → the report is filed and
  you get a Pushover with the confirmation number.
- **From anything (service):** `republic_services.report_missed_pickup`
  with `cart: trash | recycle | yard_cart | yard_bags` (+ optional `note`).
  Returns the confirmation reference. Republic rejects a second report for the
  same cart on the same day, and the integration guards against that too.
- **Later, from a sensor:** when the LoRa cart sensors exist, have them call the
  same service (keep a confirm step so a glitch can't file a false report). The
  confirmation automation already covers that path.

## Entities

- `sensor.<cart>_next_pickup` — next scheduled pickup date per cart, with
  `last_serviced` / `last_route_status` attributes.
- `binary_sensor.republic_services_account_connection` — on while the sign-in
  works; turns off (and starts re-auth) only when Republic rejects the token, so
  a Republic outage doesn't trip it. Attributes: `last_token_refresh`,
  `last_data_update_ok`.

## Notes / limitations

- **One live validation remains:** the report payload mirrors the website's
  `create-case` call field-for-field, verified against the live API and the
  site's own code, but a report was not actually submitted during the build (to
  avoid a duplicate ticket). The first real report is the final proof; it logs
  the full response on any error.
- **Not a pickup detector.** Republic's own history marks every cart `SERVICED`
  even when it wasn't, so this doesn't decide *whether* a pickup was missed — it
  just makes reporting one a one-tap (or one-sensor) action.
- Credentials live only in the HA config entry. Nothing is written to the repo,
  and the refresh token is never printed.

## Development

End-to-end tests run the real setup, webhook, re-auth and Configure flows against
a fake Republic API:

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements_test.txt
.venv/bin/python -m pytest tests -q
```
