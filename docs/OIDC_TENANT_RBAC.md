# FlightDeck External OIDC Proxy & Tenant JWT RBAC

This guide documents how to front SpatialOps FlightDeck with an external OIDC/OAuth2 identity provider (Auth0, Clerk, or self-hosted Keycloak) and enforce zero-trust tenant RBAC across the Python backend, Nginx proxy boundary, browser SPA, MCP server, and n8n workflows.

## 1. JWT Contract & Guardrails

- **Signing Algorithm:** `RS256` verified by FlightDeck's pure-stdlib JWKS verifier (`backend/app.py` + `backend/auth.py`, zero third-party crypto dependencies).
- **Short-Lived TTL:** Access tokens must expire within **15 minutes** (`OIDC_MAX_TOKEN_LIFETIME=900`). Tokens with `exp - iat > 900 + leeway` are rejected fail-closed.
- **Required Claims:**
  - `sub`: Unique user or machine principal ID (`user_id`).
  - `iss`: Must match `OIDC_ISSUER`.
  - `aud`: Must contain a value listed in `OIDC_AUDIENCE` (comma-separated).
  - `exp`: Expiration UNIX timestamp.
  - `role`: One of `internal_admin`, `tenant_admin`, `tenant_operator`, `tenant_viewer`, `m2m_worker`.
  - `tenant_id`: Required for all non-`internal_admin` principals (or Auth0 `org_id`).
  - `allowed_avenues`: List of permitted avenues (e.g. `["FieldIT"]`, `["FieldIT-WhiteLabel"]`, or `["*"]` for `internal_admin`).

## 2. RBAC & Tenant Enforcement

| Route Group | `internal_admin` | `tenant_admin` / `tenant_operator` / `m2m_worker` | `tenant_viewer` |
| --- | --- | --- | --- |
| `GET /api/health`, `GET /healthz`, `GET /api/auth/config` | Public | Public | Public |
| `GET /api/auth/me` | Allowed | Allowed | Allowed |
| `POST /api/rsi/run`, `GET /api/rsi/status`, `GET /api/esp32/hud`, `/api/ollama/*` | Allowed | **HTTP 403** | **HTTP 403** |
| Read matter/events/files/bundles (`/api/matters`, `/api/state`, `/api/events`, `/api/stage02/file*`, `/api/stage05/bundle`) | All tenants | Own `tenant_id` & `allowed_avenues` only | Own `tenant_id` & `allowed_avenues` only |
| Mutate matters/stages/webhooks (`POST /api/matters`, `/api/state`, `/api/stage01/*`, `/api/stage02/*`, `/api/stage02c/compile`, `/api/stage03m2/invoice`, `/api/stage04/commit`, `/api/webhook/intake`, `/api/matters/*/reinject`) | All tenants | Own `tenant_id` & `allowed_avenues` only | **HTTP 403** |

## 3. Environment Variables

Configure these variables in `.env` for `docker-compose.yml`:

```bash
OIDC_ISSUER=https://your-idp.example.com/realms/spatialops-flightdeck
OIDC_AUDIENCE=https://api.flightdeck.spatialops.io
OIDC_JWKS_URL=https://your-idp.example.com/realms/spatialops-flightdeck/protocol/openid-connect/certs
OIDC_CLIENT_ID=flightdeck-spa
OIDC_AUTHORIZE_URL=https://your-idp.example.com/realms/spatialops-flightdeck/protocol/openid-connect/auth
OIDC_TOKEN_URL=https://your-idp.example.com/realms/spatialops-flightdeck/protocol/openid-connect/token
OIDC_REDIRECT_URI=https://fd.defiantfungi.com/
OIDC_SCOPES="openid profile email offline_access"
OIDC_MAX_TOKEN_LIFETIME=900
```

For self-hosted Keycloak, import `deploy/oidc/keycloak-realm-flightdeck.json`.

## 4. Machine-to-Machine (MCP Server & n8n)

### MCP Stdio Server (`mcp/server.py`)
```bash
export FLIGHTDECK_URL=https://fd.defiantfungi.com
export OIDC_TOKEN_URL=https://your-idp.example.com/oauth/token
export OIDC_CLIENT_ID=flightdeck-m2m-worker
export OIDC_CLIENT_SECRET=<secret>
export OIDC_AUDIENCE=https://api.flightdeck.spatialops.io
```
`mcp/server.py` requests a short-lived M2M JWT via OAuth2 `client_credentials`, caches it in memory with a 30s skew buffer (capped at 15 min), attaches `Authorization: Bearer <jwt>`, and automatically refreshes once on HTTP 401.

### n8n Webhook Migration (Replacing Static Credential `gXO4TxzGWO2SBo5R`)
- Tracked workflow triggers (`n8n/WF_01_Lock_Gate_Planner.json`, `n8n/WF_03_Rev_Invoicer.json`, `n8n/WF_05_RSI_Audit.json`) use `"authentication": "jwtAuth"` instead of static `"headerAuth"`.
- Configure an n8n **JWT Auth** credential pointing to your OIDC provider's RS256 JWKS / public key and bind it to all live webhook triggers on `n8n.defiantfungi.com`, or route external tenant webhooks through FlightDeck's OIDC-protected `POST /api/webhook/intake`.
- Outbound FlightDeck-to-n8n requests (`backend/integrations.py`) automatically use OAuth2 `client_credentials` when `N8N_OIDC_TOKEN_URL` / `OIDC_TOKEN_URL`, `OIDC_CLIENT_ID`, and `OIDC_CLIENT_SECRET` are configured.
