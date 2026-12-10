# Republic Services

Files a **missed-pickup report** with Republic Services from Home Assistant, with
no browser and no Mac in the loop once it's set up. Signs itself in with a
rotating refresh token and keeps itself refreshed.

- `republic_services.report_missed_pickup` service (per cart, returns the confirmation reference)
- Per-cart next-pickup date sensors
- Account-connection binary sensor with automatic re-auth

See the README for the one-time token bootstrap and the dashboard/automation helpers.
