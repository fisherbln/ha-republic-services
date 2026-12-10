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
3. **Get a refresh token (one-time):**
   - Sign in to <https://www.republicservices.com> in any browser.
   - On that tab, run the bootstrap: either add
     `bootstrap/republic_token_bookmarklet.txt` as a browser bookmark and click
     it, or paste the contents of `republic_token_bookmarklet.js` into the
     DevTools console on the republicservices.com tab.
   - A box appears with a refresh token. Copy it.
4. **Add the integration:** Settings → Devices & Services → Add Integration →
   *Republic Services* → paste the refresh token.
   It discovers your account, site and carts automatically.
5. **Add the confirmation automation** (`ha-config/automation_report_confirmation.yaml`)
   and **the dashboard card** (`ha-config/dashboard_report_card.yaml`).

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
- `binary_sensor.republic_services_account_connection` — on while the token is
  healthy; goes off (and starts re-auth) if the sign-in dies.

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
