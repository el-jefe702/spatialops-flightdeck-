# Cloudflare Access Bypass for Direct Stripe Webhooks

Production traffic to SpatialOps FlightDeck enters through the `flightdeck-tunnel` service (`docker-compose.yml`) and Nginx (`/api/` proxy). When Cloudflare Access protects the root `<FLIGHTDECK_HOSTNAME>` application, Stripe's unauthenticated webhook `POST` requests to `/api/billing/webhook` and per-tenant `/api/billing/webhook/<slug>` (`/api/billing/webhook/*`) are intercepted at the Cloudflare edge (HTTP 302/403) before reaching FlightDeck.

This directory provides a path-scoped Cloudflare Access bypass manifest (`access-stripe-webhook-bypass.json`) that exempts **only** `/api/billing/webhook` and `/api/billing/webhook/*` on `<FLIGHTDECK_HOSTNAME>` while keeping Cloudflare Access active on every other `/api/*` and UI route.

## Security Model

- **Narrow path scope**: Cloudflare Zero Trust matches the most specific path first. Creating a dedicated Self-Hosted Access Application with `self_hosted_domains` covering `<FLIGHTDECK_HOSTNAME>/api/billing/webhook` and `<FLIGHTDECK_HOSTNAME>/api/billing/webhook/*` with a `bypass` policy affects only those webhook paths. All other routes (`/`, `/api/billing/status`, `/api/billing/checkout`, `/api/billing/portal`, `/api/matters`, etc.) continue to require Cloudflare Access authentication.
- **Method restriction**: Pair the Access bypass with the companion WAF Custom Rule in `access-stripe-webhook-bypass.json` so non-`POST` requests (`GET`, `PUT`, `DELETE`, etc.) to both `/api/billing/webhook` and `/api/billing/webhook/*` are blocked at the Cloudflare edge. FlightDeck also accepts only `POST` on `/api/billing/webhook` and `/api/billing/webhook/<slug>`.
- **Origin cryptographic verification**: FlightDeck's `POST /api/billing/webhook` and `POST /api/billing/webhook/<slug>` handlers verify the `Stripe-Signature` header using fail-closed HMAC-SHA256 over the raw request bytes (`backend/billing.py:verify_stripe_signature`) with replay-window enforcement (`STRIPE_WEBHOOK_TOLERANCE_SECONDS`, default `300s`), per-tenant secret lookup (`STRIPE_WEBHOOK_SECRET_TENANT_<SLUG>` / canonical `tenant-fieldit-<slug>`), cross-tenant `403` rejection, and idempotent event deduplication (`stripe_webhook_events`).

## Required Environment Variables

Before enabling live Stripe webhooks on FlightDeck, set the following environment variables on the `spatialops-flightdeck` service:

- `STRIPE_SECRET_KEY`: Live or test Stripe secret key (`sk_live_...` or `sk_test_...`)
- `STRIPE_WEBHOOK_SECRET`: Signing secret from the Stripe webhook endpoint (`whsec_...`)
- `STRIPE_WEBHOOK_SECRET_TENANT_<SLUG>` (or `STRIPE_WEBHOOK_SECRET_TENANT_TENANT_FIELDIT_<SLUG>`): Per-tenant signing secret for `POST /api/billing/webhook/<slug>`
- `STRIPE_PRICE_FIELDIT_STARTER`: Stripe Price ID for `fieldit_starter` (`price_...`)
- `STRIPE_PRICE_FIELDIT_PRO`: Stripe Price ID for `fieldit_pro` (`price_...`)
- `STRIPE_PRICE_FIELDIT_ENTERPRISE`: Stripe Price ID for `fieldit_enterprise` (`price_...`)
- `CLOUDFLARE_TUNNEL_TOKEN`: Tunnel token for `flightdeck-tunnel`

> Note: Checkout rejects seeded placeholder IDs (`price_fieldit_*_monthly`) locally before calling Stripe.

## Option A: Cloudflare Zero Trust Dashboard Setup

1. Open **Cloudflare Zero Trust -> Access -> Applications -> Add an application -> Self-hosted**.
2. Configure the application:
   - **Application name**: `FlightDeck Stripe Billing Webhook (Bypass)`
   - **Application domains (`self_hosted_domains`)**:
     - `<FLIGHTDECK_HOSTNAME>` with path `api/billing/webhook` (`<FLIGHTDECK_HOSTNAME>/api/billing/webhook`)
     - `<FLIGHTDECK_HOSTNAME>` with path `api/billing/webhook/*` (`<FLIGHTDECK_HOSTNAME>/api/billing/webhook/*`)
   - **App Launcher visibility**: Off (`app_launcher_visible: false`)
3. Add a policy:
   - **Policy name**: `Allow Stripe Billing Webhooks (HMAC-SHA256 verified at origin)`
   - **Action**: `Bypass`
   - **Include**: `Everyone`
4. Save the Access application.
5. In **Cloudflare Dashboard -> Security -> WAF -> Custom rules**, create a rule restricting both bypassed paths to `POST` only:
   - **Expression**: `(http.host eq "<FLIGHTDECK_HOSTNAME>" and (http.request.uri.path eq "/api/billing/webhook" or starts_with(http.request.uri.path, "/api/billing/webhook/")) and http.request.method ne "POST")`
   - **Action**: `Block`
6. Confirm the `flightdeck-tunnel` public hostname routes `<FLIGHTDECK_HOSTNAME>` to `http://spatialops-flightdeck:8080` (or the Nginx proxy service).

## Option B: Cloudflare REST API Setup

Replace `<CLOUDFLARE_ACCOUNT_ID>`, `<CLOUDFLARE_ZONE_ID>`, `<CLOUDFLARE_API_TOKEN>`, and `<FLIGHTDECK_HOSTNAME>` before running:

```bash
export CF_ACCOUNT_ID="<CLOUDFLARE_ACCOUNT_ID>"
export CF_API_TOKEN="<CLOUDFLARE_API_TOKEN>"
export FLIGHTDECK_HOST="<FLIGHTDECK_HOSTNAME>"

# 1. Create the path-scoped Self-Hosted Access Application covering /api/billing/webhook and /api/billing/webhook/*
APP_ID=$(curl -fsS -X POST \
  "https://api.cloudflare.com/client/v4/accounts/${CF_ACCOUNT_ID}/access/apps" \
  -H "Authorization: Bearer ${CF_API_TOKEN}" \
  -H "Content-Type: application/json" \
  --data "$(jq --arg host "${FLIGHTDECK_HOST}" \
    '.cloudflare_access_application
     | .domain = ($host + "/api/billing/webhook")
     | .self_hosted_domains = [($host + "/api/billing/webhook"), ($host + "/api/billing/webhook/*")]' \
    deploy/cloudflare/access-stripe-webhook-bypass.json)" \
  | jq -r '.result.id')

echo "Created Access Application ID: ${APP_ID}"

# 2. Attach the Bypass policy to the path-scoped application
curl -fsS -X POST \
  "https://api.cloudflare.com/client/v4/accounts/${CF_ACCOUNT_ID}/access/apps/${APP_ID}/policies" \
  -H "Authorization: Bearer ${CF_API_TOKEN}" \
  -H "Content-Type: application/json" \
  --data "$(jq '.cloudflare_access_policy' deploy/cloudflare/access-stripe-webhook-bypass.json)"
```

## Verification

1. **Webhook bypass reaches origin and fails closed on missing signature** (expects HTTP `401` JSON `missing_stripe_signature` or `stripe_webhook_secret_not_configured`, NOT a Cloudflare Access `302` redirect):
   ```bash
   curl -i -X POST "https://${FLIGHTDECK_HOST}/api/billing/webhook" \
     -H "Content-Type: application/json" \
     -d '{}'
   curl -i -X POST "https://${FLIGHTDECK_HOST}/api/billing/webhook/acme-it" \
     -H "Content-Type: application/json" \
     -d '{}'
   ```
2. **Non-POST requests to both webhook paths are blocked** (expects HTTP `403` from WAF or `404`/`405` from origin):
   ```bash
   curl -i -X GET "https://${FLIGHTDECK_HOST}/api/billing/webhook"
   curl -i -X GET "https://${FLIGHTDECK_HOST}/api/billing/webhook/acme-it"
   ```
3. **All other API and UI routes remain protected by Cloudflare Access** (expects Cloudflare Access `302` login redirect or `401`/`403` without `Cf-Access-Jwt-Assertion`):
   ```bash
   curl -i "https://${FLIGHTDECK_HOST}/api/billing/status"
   curl -i "https://${FLIGHTDECK_HOST}/"
   ```
4. **Stripe Dashboard delivery test**: Send a test `checkout.session.completed` event to `https://${FLIGHTDECK_HOST}/api/billing/webhook` (or `https://${FLIGHTDECK_HOST}/api/billing/webhook/<slug>` for a tenant) and resend the same event ID; both deliveries should return HTTP `200`, with the retry returning `{"ok": true, "duplicate": true, "handled": false, ...}`.
