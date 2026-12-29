# n8n Origin Tunnel & Cloudflare Access Service Auth Runbook

This runbook documents how to recover the `server726` n8n origin (`https://n8n.defiantfungi.com`), configure Cloudflare Zero Trust **Access Service Auth** policies for automated machine routes, mint and rotate `CF_ACCESS_CLIENT_ID` / `CF_ACCESS_CLIENT_SECRET`, and handle third-party Stripe webhooks safely without weakening edge security.

---

## 1. Failure Modes & Architecture

Production traffic to `https://n8n.defiantfungi.com` traverses two layers before reaching `n8n` on `server726`:

1. **Cloudflare Zero Trust Access (Edge Auth):**
   - **Human editor UI** (`/`, `/workflow/*`, `/rest/*`, etc.) enforces interactive Cloudflare Access login.
   - **Automated machine routes** (`/webhook/*`, `/healthz`, `/mcp-server/http`) require a path-scoped **Service Auth** policy accepting valid `CF-Access-Client-Id` and `CF-Access-Client-Secret` headers.
   - If a machine caller omits those headers or the Access policy does not authorize the service token, Cloudflare returns **HTTP 302** redirecting to `https://spatialops.cloudflareaccess.com/cdn-cgi/access/login/...`.
2. **Cloudflare Tunnel (`cloudflared`) -> local `n8n` process (`127.0.0.1:5678`):**
   - If the local `n8n` process has crashed or `cloudflared` has lost its tunnel connection to Cloudflare, the edge returns **HTTP 502 / 503 / 504** (`server: cloudflare`, `cf-ray: ...`).
3. **Origin Authentication Gates (Preserved):**
   - All downstream `Cf-Access-Jwt-Assertion`, `FLIGHTDECK_API_TOKEN`, and n8n `headerAuth` gates remain enforced. Cloudflare Access Service Auth protects the edge; it never replaces n8n webhook authentication or FlightDeck backend RBAC.

---

## 2. Quick Recovery on `server726`

Run the recovery script from the repository root (or `/opt/spatialops-flightdeck`) on `server726`:

```bash
# Inspect health without restarting anything
./deploy/server726-recover-n8n-tunnel.sh --check-only /opt/spatialops-flightdeck

# Check local n8n + cloudflared, restart unhealthy services, and run external pre-flight
./deploy/server726-recover-n8n-tunnel.sh /opt/spatialops-flightdeck
```

### Common Environment Overrides

If `n8n` or `cloudflared` uses non-default container or unit names on `server726`, override them via environment variables:

```bash
N8N_CONTAINER_NAME=n8n \
CLOUDFLARED_CONTAINER_NAME=spatialops-flightdeck-tunnel \
N8N_LOCAL_URL=http://127.0.0.1:5678 \
  ./deploy/server726-recover-n8n-tunnel.sh /opt/spatialops-flightdeck
```

- Set `SKIP_EXTERNAL_PREFLIGHT=true` to verify only local `n8n` and `cloudflared` status without probing `https://n8n.defiantfungi.com`.
- The script reads `.env` safely without sourcing it and never prints secret values.

### Manual Fallback Inspection

```bash
# 1. Confirm local n8n responds on loopback
curl -fsS http://127.0.0.1:5678/healthz

# 2. Check Docker containers and recent tunnel logs
docker ps -a --filter name=n8n --filter name=tunnel
docker logs --tail 50 spatialops-flightdeck-tunnel

# 3. Check systemd units (if running outside Docker)
systemctl status n8n cloudflared --no-pager
```

---

## 3. Cloudflare Zero Trust Access Service Auth Policy

Keep the root Self-Hosted Access Application for `n8n.defiantfungi.com` configured with **interactive human login** (Allow policy for authorized operator identities) so human browser sessions to the n8n editor UI remain protected.

Create dedicated path-scoped Self-Hosted Access Applications (Cloudflare evaluates the most specific path first) for the three machine routes:

| Application Name | Domain + Path | Policy Action | Include Rule | App Launcher Visible |
| :--- | :--- | :--- | :--- | :--- |
| `n8n Webhooks (Service Auth)` | `n8n.defiantfungi.com/webhook/*` | **Service Auth** (`non_identity`) | Service Token: `SpatialOps FlightDeck Automation` | Off |
| `n8n Healthz (Service Auth)` | `n8n.defiantfungi.com/healthz` | **Service Auth** (`non_identity`) | Service Token: `SpatialOps FlightDeck Automation` | Off |
| `n8n MCP HTTP (Service Auth)` | `n8n.defiantfungi.com/mcp-server/http` | **Service Auth** (`non_identity`) | Service Token: `SpatialOps FlightDeck Automation` | Off |

### Security Guardrails

- **Fail-closed default:** Do **not** attach a broad `Bypass -> Everyone` policy to `/webhook/*`, `/healthz`, or `/mcp-server/http`. With `Service Auth`, requests lacking valid `CF-Access-Client-Id` and `CF-Access-Client-Secret` headers continue to fail closed at the Cloudflare edge.
- **Editor UI isolation:** Human browser sessions to `https://n8n.defiantfungi.com/` must continue to trigger interactive Cloudflare Access login.
- **Origin gates preserved:** Every n8n webhook workflow retains its `headerAuth` credential check, and FlightDeck retains `Cf-Access-Jwt-Assertion` and `FLIGHTDECK_API_TOKEN` enforcement.

---

## 4. Third-Party Stripe Webhooks (`/webhook/stripe-billing-webhook`)

Stripe's hosted webhook delivery servers **cannot** send custom `CF-Access-Client-Id` and `CF-Access-Client-Secret` headers. Therefore, Stripe webhooks to `/webhook/stripe-billing-webhook` will be blocked by a Service Auth policy unless one of the following two patterns is configured:

1. **Option A — Direct Backend Routing (Recommended):**
   - Point the Stripe Dashboard webhook endpoint directly to FlightDeck's `/api/billing/webhook` route behind `flightdeck-tunnel`.
   - Apply the existing narrowly path-scoped Access Bypass manifest in [`deploy/cloudflare/access-stripe-webhook-bypass.json`](../deploy/cloudflare/access-stripe-webhook-bypass.json) (see [`deploy/cloudflare/README.md`](../deploy/cloudflare/README.md)), paired with a WAF Custom Rule blocking non-`POST` methods and origin HMAC-SHA256 `Stripe-Signature` verification in `backend/billing.py`.
2. **Option B — Path-Scoped Access Bypass on n8n:**
   - If Stripe delivers to `https://n8n.defiantfungi.com/webhook/stripe-billing-webhook`, create a dedicated Self-Hosted Access Application scoped **exclusively** to `n8n.defiantfungi.com/webhook/stripe-billing-webhook` with Action `Bypass` (`Include: Everyone`), paired with a Cloudflare WAF Custom Rule blocking non-`POST` requests:
     ```text
     (http.host eq "n8n.defiantfungi.com" and http.request.uri.path eq "/webhook/stripe-billing-webhook" and http.request.method ne "POST")
     ```
   - Origin integrity is enforced by fail-closed `Stripe-Signature` HMAC verification inside `WF_Billing_Stripe_Webhook.json`.

---

## 5. Minting & Rotating `CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET`

> **Never commit Cloudflare tunnel tokens, service-token secrets, or n8n auth tokens to Git.**

### Minting a New Service Token

1. Open **Cloudflare Zero Trust -> Access -> Service Auth -> Service Tokens**.
2. Click **Create Service Token**:
   - **Name:** `SpatialOps FlightDeck Automation` (include a date suffix when rotating, e.g. `2026-12`).
   - **Duration:** `1 year` (or shorter per rotation policy).
3. Copy the generated **Client ID** (`CF_ACCESS_CLIENT_ID`) and **Client Secret** (`CF_ACCESS_CLIENT_SECRET`) immediately (the secret is shown once).
4. Attach the token to the **Service Auth** policies for:
   - `n8n.defiantfungi.com/webhook/*`
   - `n8n.defiantfungi.com/healthz`
   - `n8n.defiantfungi.com/mcp-server/http`
5. Store the credentials securely:
   - On `server726`: add `CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET` to `/opt/spatialops-flightdeck/.env` (`chmod 600`).
   - In CI / automation runners: update the encrypted repository or runner secrets.

### Zero-Downtime Rotation Procedure

1. Mint a **second** service token in Cloudflare Zero Trust (do not revoke the active token yet).
2. Add the new service token to the `Include` list of all three Service Auth policies (`/webhook/*`, `/healthz`, `/mcp-server/http`) alongside the current token.
3. Update `CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET` on `server726` and in CI/automation environments.
4. Verify with the pre-flight and 12-endpoint smoke test commands below using the new token.
5. Remove the old token from the Service Auth policies, then **Revoke** and **Delete** the old service token in Cloudflare Zero Trust.

---

## 6. End-to-End Verification

### 1. Pre-Flight Check (Origin + Cloudflare Access)

```bash
export CF_ACCESS_CLIENT_ID="<client-id>"
export CF_ACCESS_CLIENT_SECRET="<client-secret>"

python3 scripts/n8n_webhook_smoke_test.py \
  --check-origin \
  --base-url https://n8n.defiantfungi.com
```

Expected: exits `0` with `[PASS]` for `/mcp-server/http`, `/healthz`, and `/webhook/nonexistent-probe-readonly`.

- If HTTP 302 occurs without `CF_ACCESS_CLIENT_ID` / `CF_ACCESS_CLIENT_SECRET` exported locally, the diagnostic reports the missing local environment variable(s).
- If HTTP 302 occurs while both variables are exported, the diagnostic reports that the credentials were sent but rejected by the Cloudflare Access policy.

### 2. Full 12-Endpoint Webhook Smoke Suite

```bash
export N8N_WEBHOOK_AUTH_TOKEN="<header-auth-value>"

python3 scripts/n8n_webhook_smoke_test.py \
  --base-url https://n8n.defiantfungi.com
```

Expected: exits `0` and reports `12/12 endpoints passed` with zero HTTP `302`, `406`, or `502` errors.

### 3. Fail-Closed Negative Checks

```bash
# Without Cloudflare Access service-token headers, /healthz must fail closed (HTTP 302 to Access login)
curl -i https://n8n.defiantfungi.com/healthz

# With valid Access headers but without n8n headerAuth, protected webhooks must return HTTP 401/403
curl -i -X POST https://n8n.defiantfungi.com/webhook/wf-00-intake \
  -H "CF-Access-Client-Id: ${CF_ACCESS_CLIENT_ID}" \
  -H "CF-Access-Client-Secret: ${CF_ACCESS_CLIENT_SECRET}" \
  -H "Content-Type: application/json" \
  -d '{}'
```
