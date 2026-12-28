# SpatialOps FlightDeck

Self-hosted, multi-tenant operations cockpit and intake-to-delivery studio running a gated **00–09** automation pipeline across four operating avenues: **SpatialOps, LLC**, **SLCreations, LLC**, **Defiant Fungi**, and **IT Field Services (FieldIT, White-Label SaaS)**.

FlightDeck combines an offline-first Nginx web UI, a zero-framework Python stdlib HTTP/API backend, tenant-partitioned SQLite WAL / PostgreSQL RLS + S3 storage, deterministic **Typst 0.15.1** executive & commercial print document compilation, a two-tier **Qdrant 768-D** vector pipeline with local **Ollama** resilience, stdlib **Stripe** billing, **OIDC / Cloudflare Access** RBAC, an **MCP** stdio server, and tracked **n8n** workflows.

---

## Multi-Avenue Scope

Canonical brand profiles live in `backend/brands/*.json` (validated against `backend/brands/brand.schema.json`) and are merged with DB-backed tenant overrides through `backend/branding.py` into `templates/brand_theme.typ`:

| Avenue | Entity Key | Heading / Body / Mono | Logo | Isolation Policy |
| :--- | :--- | :--- | :--- | :--- |
| **SpatialOps, LLC** | `spatialops` | `Space Grotesk` / `Inter` / `JetBrains Mono` | `spatialops-compass-emblem.png` | Internal avenue (exempt from Stripe billing) |
| **SLCreations, LLC** | `slcreations` | `UnifrakturMaguntia` / `Inter` / `JetBrains Mono` | `slcreations-emblem.png` | Internal avenue (exempt from Stripe billing) |
| **Defiant Fungi** | `defiant_fungi` | `UnifrakturCook` / `Barlow` / `JetBrains Mono` | `defiant-fungi-logo.png` | Internal avenue (exempt from Stripe billing) |
| **IT Field Services (FieldIT, White-Label SaaS)** | `it_whitelabel` | `Inter` / `Inter` / `JetBrains Mono` | `""` (zero parent marks) | Strict white-label isolation; zero parent-brand bleed; per-tenant Qdrant vault & Stripe entitlements |

---

## Architecture & Key Subsystems

### 1. Frontend & Wildcard White-Label Proxying (`stitch_spatialops_flightdeck_dashboard/`, `nginx.conf`)
- **Offline-First Static Web UI:** Served by Nginx (`127.0.0.1:8726 -> 8080/tcp`) with zero external CDN dependencies, precompiled Tailwind CSS (`assets/vendor/tailwind.min.css`), 17 vendored `.woff2` fonts (`assets/fonts/`), and split ES modules (`assets/flightdeck-{core,shell,stages,stage02,actions,tma}.js`).
- **Launchpad Baseline & Stage Views:** Root Launchpad (`index.html`) plus dedicated HTML views for Stages `00`, `01`/`01b`, `02`/`02b`, `02c`, `03` (Mode 1 & Mode 2), `04`, and `05`.
- **Branding Onboarding Studio (`branding.html`):** Interactive white-label studio for configuring isolated tenant identity, geometric SVG artwork, custom logo uploads, WCAG AA tokens, and live previews (`/api/tenants`, `/api/tenants/preview`, `/api/branding/presets`).
- **Service Worker & Offline Sync (`sw.js`):** Precaches all app-shell HTML routes, shared JS/CSS, icons, and `.woff2` fonts while strictly excluding `/api/`, `/healthz`, and `/sw.js` so tenant API responses never leak across sessions; pairs with the client-side tenant-scoped offline sync queue.
- **Wildcard `*.fieldit.app` Brand Proxying (`nginx.conf`):** Serves published tenant brand bundles from `/usr/share/nginx/tenants/$tenant_slug/` (populated by `backend/brand_publisher.py` / `scripts/publish_tenant_brands.py`), injecting `X-Tenant-Slug` on `/api/` requests and failing closed with HTTP `404` for unknown or unpublished subdomains (never falling back to parent branding).

### 2. Modular Python Stdlib Backend & MCP Server (`backend/`, `mcp/`)
Zero heavy web-framework dependencies — built on Python 3.12 stdlib HTTP, SQLite/PostgreSQL, and `urllib`:

- **Core HTTP & Route Modules:** `backend/app.py` (HTTP server, auth middleware, billing/OIDC/Ollama/job dispatch), `backend/routes_get.py` (read/health/HUD/events/template/brand queries), `backend/routes_stage01.py` (intake, voice, discovery, viability scoring, spec lock, quote estimation, RSI triggers), `backend/routes_stage02.py` (artifact generation, revision loop, file save/upload), `backend/routes_stage02c_04.py` (Typst compilation, invoicing, Stage 04 commit, document template endpoints).
- **Domain & Platform Modules:**
  - `backend/db.py` — Tenant-partitioned persistence layer (SQLite WAL & PostgreSQL RLS) and atomic monotonic **`MAT-YYYYMMDD-NNN`** matter ID allocation (`matter_sequences`).
  - `backend/stage_guards.py` — Centralized declarative stage-gate preconditions across all stage routes (blocks frozen releases, strips untrusted client bypass keys such as `pilot_zero`/`force`, enforces quote approval and predecessor gate verdicts).
  - `backend/cad_router.py` & `backend/colab_cad_client.py` — Manifest-gated OpenSCAD archetype router (`cad/templates/registry.json`; `angled_console`, `l_bracket`, `bas_relief_frame`, `vertical_stand`, `flat_panel`, `enclosure_box`) with strict schema/bounds validation and zero silent fallback to `enclosure_box`, plus Colab CAD worker client.
  - `backend/branding.py`, `backend/brand_publisher.py`, `backend/whitelabel/` (`engine.py`, `routes.py`) — Multi-avenue & tenant brand configuration, logo storage, and static portal publishing.
  - `backend/typst_runner.py`, `backend/doc_helpers.py`, `backend/print_pack/__init__.py` — Deterministic Typst compilation, path containment (`safe_join`), S3/MinIO object storage helpers, and Commercial Print Pack registry.
  - `backend/billing.py` — Stdlib Stripe API, HMAC webhook verification, and cached entitlement checks.
  - `backend/auth/__init__.py` — OIDC RS256 JWT verification, `AuthPrincipal` extraction, and tenant/avenue RBAC.
  - `backend/integrations.py`, `backend/ollama_helpers.py`, `backend/health_diagnostics.py`, `backend/job_runner.py` — Qdrant two-tier pipeline, n8n dispatch, Gmail/Drive integrations, Ollama circuit breaker, live diagnostics, and async job runner.
- **MCP Stdio Servers (`mcp/`):** `mcp/server.py` implements a zero-dependency JSON-RPC 2.0 MCP stdio server (`protocolVersion 2024-11-05`) supporting OIDC M2M client credentials, tenant API keys, and Cloudflare Access service tokens; `mcp/mcp_cad_server.py` provides CAD MCP tooling.

### 3. Storage & Multi-Tenancy (`deploy/postgres/`, `deploy/server726-migrate.sh`)
- **Local / Default:** Tenant-partitioned SQLite in WAL mode (`data/flightdeck.db`, git-ignored) with per-tenant matter sequences and artifact directories.
- **Production Multi-Tenant PostgreSQL + RLS:** `deploy/postgres/01-init-rls.sh` and `deploy/postgres/init-rls.sql` provision PostgreSQL 16 with a non-superuser application role (`flightdeck_app` with `NOBYPASSRLS`, password from `FLIGHTDECK_APP_DB_PASSWORD`) and Row-Level Security policies across all tenant-scoped tables (`tenants`, `matter_sequences`, `matters`, `quote_line_items`, `subscriptions`, `usage_events`, `billing_sync_events`, `stripe_webhook_events`, `tenant_brands`, `tenant_api_keys`, etc.). See `deploy/postgres/README.md` for existing-volume upgrade SQL.
- **S3 / MinIO (RustFS) Object Storage:** Tenant-scoped artifact storage via `backend/doc_helpers.py` (`S3_ENDPOINT_URL`, `S3_BUCKET`), backed by `rustfs/rustfs` in `docker-compose.yml`.
- **Migration & Deployment Tooling:** `scripts/migrate_sqlite_to_pg_s3.py` migrates existing SQLite + local artifacts to PostgreSQL + S3, and `deploy/server726-migrate.sh` bootstraps/updates permanent host deployments on port `8726`.

### 4. Authentication & RBAC (`backend/auth/`, `deploy/oidc/`)
- **Cloudflare Access & Tunnel Zero Trust:** `nginx.conf` strips spoofed `Cf-*` headers outside trusted Docker bridge ranges; `backend/app.py` verifies Cloudflare Access RS256 JWTs (`CF_ACCESS_TEAM_DOMAIN`, `CF_ACCESS_AUD`) and rejects unauthenticated `/api/*` requests (except `/api/health`) when `REQUIRE_CF_ACCESS_JWT=true`. Verified Cloudflare Access identities **fail closed** (`403 TENANT_ACCESS_DENIED`) unless mapped via `CF_ACCESS_IDENTITY_MAP`, `CF_ACCESS_ADMIN_EMAILS`, or verified custom JWT claims. Existing single-operator stacks upgrading before setting an allowlist may temporarily opt in to legacy admin fallback with the deprecated `CF_ACCESS_ALLOW_UNMAPPED_ADMIN=true` flag (default `false`; ignored whenever `CF_ACCESS_IDENTITY_MAP` or `CF_ACCESS_ADMIN_EMAILS` is set).
- **External OIDC Proxy & Tenant JWT RBAC:** `backend/auth/__init__.py` verifies OIDC RS256 JWTs in pure Python stdlib (`OIDC_ISSUER`, `OIDC_AUDIENCE`, `OIDC_JWKS_URL`) with a default 15-minute max token lifetime (`OIDC_MAX_TOKEN_LIFETIME=900`), enforcing roles (`internal_admin`, `tenant_admin`, `tenant_operator`, `tenant_viewer`, `m2m_worker`), `allowed_avenues` claims, and `internal_admin`-only paths (`/api/rsi/*`, `/api/esp32/hud`, `/api/ollama/*`). A reference Keycloak realm export is provided in `deploy/oidc/keycloak-realm-flightdeck.json`.
- **Scoped Tenant API Keys & Telegram Mini App Auth:** Tenants can issue and revoke scoped bearer API keys (`/api/auth/keys`, `/api/auth/keys/revoke`), inspect identity via `/api/auth/me` and `/api/auth/whoami`, and authenticate Telegram Mini App sessions via `X-Telegram-Init-Data` (`TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USER_IDS`).

### 5. Billing & Entitlements (`backend/billing.py`, `n8n/WF_Billing_*.json`)
- **Pure-Stdlib Stripe Integration:** Uses `urllib.request`, `hmac`, `hashlib`, and `json` only (`STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `STRIPE_WEBHOOK_TOLERANCE_SECONDS`).
- **Cached Local Entitlement Gates:** Enforces FieldIT SaaS subscriptions (`active`/`trialing`), seat limits, and monthly quotas from local DB tables with a configurable offline grace window (`BILLING_OFFLINE_GRACE_HOURS=72`) and **zero synchronous Stripe API calls** on Stage 00–05 hot paths. Internal avenues (`spatialops`, `slcreations`, `defiant_fungi`) are exempt.
- **API & n8n Workflows:** Exposes `/api/billing/{plans,status,checkout,portal,webhook}` and `/api/internal/billing/sync`, paired with `WF_Billing_Checkout_Portal.json`, `WF_Billing_Stripe_Webhook.json`, and `WF_Billing_Dunning.json`.

### 6. Typst 0.15.1 Document & Commercial Print Pack Suite (`templates/`, `backend/typst_runner.py`, `backend/print_pack/`)
All documents compile deterministically via Typst `0.15.1` (`/usr/local/bin/typst`) with `sha256sum`-verified bundled fonts (`Space Grotesk`, `Inter`, `JetBrains Mono`, `UnifrakturMaguntia`, `UnifrakturCook`, `Barlow`, `Lora`). FieldIT white-label builds (`it_whitelabel` / `"white_label": true`) scrub all parent SpatialOps marks.

| Category | Template / Endpoint | Purpose |
| :--- | :--- | :--- |
| **Theme & Shared Helpers** | `templates/brand_theme.typ`, `templates/print_pack_helpers.typ` | Multi-avenue & white-label `sys.inputs` tokens, ink-safe print surfaces, bleed/trim/crop marks, fold guides |
| **Stage 01 Discovery** | `templates/discovery_brief.typ` (`/api/stage01/discovery_brief`) | Stage 01 Discovery & Solution Architecture Brief |
| **Stage 02c Deliverable** | `/api/stage02c/compile` | Executive Deliverable Package (masthead, KPI grid, locked discovery table, parsed Markdown spec, BOM, optional `LaserLayout` SVG, SHA-256 checksums) |
| **Stage 03-M1 Quote / SOW** | `templates/quote_sow.typ` (`/api/stage03m1/quote_sow`) | Commercial Quote / Statement of Work & Acceptance Proposal |
| **Stage 03-M2 Invoice** | `/api/stage03m2/invoice` | Executive Commercial Invoice with avenue `issuer_line` and itemized BOM |
| **Stage 04 Handoff** | `templates/handoff_signoff.typ` (`/api/stage04/handoff_signoff`) | Client Handoff & Acceptance Sign-Off Pack |
| **Stage 05 QA Audit** | `templates/qa_audit_certificate.typ` (`/api/templates/compile`) | Stage 05 QA, Isolation & Determinism Audit Certificate |
| **Operations & Brand Kits** | `templates/letterhead.typ` (`/api/templates/letterhead/compile`), `templates/whitelabel_brand_kit.typ`, `templates/field_runsheet.typ` | Multi-brand business letterhead, White-Label Tenant Brand Kit dossier, and FieldIT Field Dispatch & Cutover Runsheet |
| **Commercial Print Pack** | `templates/print_pack_datasheet.typ`, `templates/print_pack_workbook.typ`, `templates/print_pack_cards.typ`, `templates/print_pack_brochure.typ` (`/api/print-pack/{templates,compile,batch}`) | 2-page Spec/Sell Sheet, Printable Client Workbook/SOP Manual, 10-up Business / 2-up Rack / 4-up Reference Card imposition sheets, and Tri-Fold Brochure (`digital` & `print` modes, `us-letter` & `a4`) |

### 7. Two-Tier Qdrant 768-D Vector Pipeline & Ollama Resilience (`backend/integrations.py`, `backend/ollama_helpers.py`)
Strict one-model-per-collection isolation enforced in `backend/integrations.py` and wired into `/api/stage04/commit`:

| Tier | Collection | Embedding Model | Firewall & Scoping |
| :--- | :--- | :--- | :--- |
| **Tier 1 (FieldIT Tenant Vault)** | `tenant_<tenant_id>_768d` | Local Ollama `nomic-embed-text` (768-D) | Keyword payload indexes on `tenant_id` & `matter_id`; fail-closed `query_tenant_qdrant` scoped filters; FieldIT permanently blocked from Tier 2, shared mirror, and Gemini |
| **Tier 1 (Private NDA Vault)** | `client_<slug>_nomic_768d` | Local Ollama `nomic-embed-text` (768-D) | Zero-egress matter-scoped private NDA vault |
| **Tier 2 (Sanitized Internal KB)** | `flightdeck_<entity>_768d` | `models/gemini-embedding-001` (768-D) **only** | Sanitized / PII & NDA stripped; non-FieldIT only |
| **Shared Mirror** | `drive_knowledge_768d` | `models/gemini-embedding-001` (768-D) **only** | Only when `qdrant_firewall == "ALLOWED"` and non-FieldIT; failed chunks stage in `<FLIGHTDECK_DATA_DIR>/qdrant_stage/` for replay (`/api/diagnostics/replay-pending`) |

- **Zero Fake Vectors:** Never writes placeholder `[0.01]*768` or `hashed` vectors into Qdrant.
- **Fail-Fast Qdrant Key:** `docker-compose.yml` requires `${QDRANT_API_KEY:?...}`, `scripts/entrypoint.sh` exits immediately if blank, and `_require_qdrant_api_key` rejects blank keys on writes.
- **Unified Single-Flight Half-Open Ollama Circuit Breaker:** `backend/ollama_helpers.py` coordinates a shared thread-safe breaker across generation, embeddings, and Colab fallback (`OLLAMA_MAX_TIMEOUT=8.0`, `OLLAMA_EMBED_TIMEOUT=3.5`, `OLLAMA_CIRCUIT_COOLDOWN=15.0`, 60s cached `/api/tags`) so only a single half-open probe executes after cooldown.

### 8. n8n MCP Workflows (`n8n/`)
24 tracked JSON workflows validated in CI by `scripts/lint_n8n_workflows.py` and `scripts/check_n8n_drift.py`:

- **Core Gated Pipeline (`WF_00`–`WF_05`):** `WF_00_Intake_Router.json`, `WF_01_Lock_Gate_Planner.json`, `WF_01b_Viability_Gate.json`, `WF_02_Build_Executor.json`, `WF_02b_Client_Dossier.json`, `WF_02c_Verified_Docs.json`, `WF_03_Rev_Invoicer.json`, `WF_04_Drive_Catalog.json`, `WF_05_RSI_Audit.json`.
- **Stripe Billing (`WF_Billing_*`):** `WF_Billing_Checkout_Portal.json`, `WF_Billing_Stripe_Webhook.json`, `WF_Billing_Dunning.json`.
- **Isolation & Concurrency Guards:** `WF_Common_Isolation_Guard.json`, `Tier3_Redis_Concurrency_Lock.json`, `Automated_Pipeline_Checks.json`.
- **Routing, Print & Operations:** `SpatialOps_FlightDeck_Telegram_Router.json`, `SpatialOps_FlightDeck_Typst_Print_Batch.json`, `SpatialOps_FlightDeck_Intake.json`, `SpatialOps_FlightDeck_Assistant.json`, `Dynamic_Intake_Compiler.json`, `FlightDeck_Deterministic_Doc_Auto_Draft.json`, `FlightDeck_Colab_URL_Sync.json`, `FlightDeck_Real_Time_Error_Alert_System.json`, `Gmail_Important_Email_Triage.json`.

### 9. Logging, RSI Audits & Quality Gates (`scripts/recursive_self_improve.py`, `scripts/ast_quality_audit.py`)
- **Persistent Event Log:** Operator and webhook events persist to SQLite/PostgreSQL and append to `data/logs/flightdeck_events.jsonl` (queryable via `GET /api/events?limit=200`, optional `&matter_id=<ID>&format=jsonl`).
- **Stage 02 & 02c Quality Gates:** `POST /api/stage02c/compile` returns `422 HOLD` if a non-box project only contains a generic enclosure `.scad` (`waive_cad_check=true` to override). Stage 02 enforces a `1/1` included revision cap (`+$40` overage logging) and a Reference Photo gate.
- **Stage 05 AST Inner-Quality Audit:** `scripts/recursive_self_improve.py` and `scripts/ast_quality_audit.py` audit Python and JS modules for silent error swallows (`silent_swallows_total: 0`), oversized modules (`ENTROPY_BLOAT`), post-mortem lessons, and `CAD_TEMPLATE_MISMATCH` flares — surfaced live on Stage 05.
- **Read-Only-by-Default RSI Daemon:** Runs with `RSI_MODE=audit` and `RSI_INTERVAL_SECONDS=7200` (12x/day) by default, writing pending proposals to `data/rsi_proposals/latest_pending.json` without mutating live files unless explicitly opted in.

---

## Configuration & Key Environment Variables

All variables below are verified in `docker-compose.yml`, `scripts/entrypoint.sh`, and `backend/`.

### Storage, PostgreSQL & S3
| Variable | Default / Required | Description |
| :--- | :--- | :--- |
| `DATABASE_URL` | `postgresql://flightdeck_app:...@postgres:5432/flightdeck` (Compose) / unset (SQLite) | PostgreSQL DSN (when unset, uses local SQLite WAL at `FLIGHTDECK_DB_PATH`) |
| `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` | `flightdeck` / `postgres` / **required** in Compose | PostgreSQL container bootstrap credentials |
| `FLIGHTDECK_DATA_DIR` / `FLIGHTDECK_DB_PATH` | `/app/data` / `<data>/flightdeck.db` | Local data directory and SQLite DB path |
| `FLIGHTDECK_DEFAULT_TENANT_ID` | `internal` | Default tenant partition when no tenant claim is scoped |
| `S3_ENDPOINT_URL` / `S3_BUCKET` / `S3_REGION` | `http://minio:9000` / `flightdeck-artifacts` / `us-east-1` | S3/MinIO (RustFS) object storage endpoint and bucket |
| `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY` | **required** in Compose | S3/MinIO access credentials (`S3_FORCE_PATH_STYLE=true`) |

### Authentication, OIDC, Cloudflare & Telegram
| Variable | Default / Required | Description |
| :--- | :--- | :--- |
| `REQUIRE_CF_ACCESS_JWT` | `true` | Enforce Cloudflare Access JWT / bearer auth on `/api/*` (except `/api/health`) |
| `CF_ACCESS_TEAM_DOMAIN` / `CF_ACCESS_AUD` | `""` | Cloudflare Access team domain and JWT audience |
| `CF_ACCESS_IDENTITY_MAP` | `""` | JSON object mapping Cloudflare Access email, `sub`, or `@domain` to `{tenant_id, role, allowed_avenues}` |
| `CF_ACCESS_ADMIN_EMAILS` | `""` | Comma-separated Cloudflare Access emails or `sub` values granted `internal_admin` |
| `CF_ACCESS_ALLOW_UNMAPPED_ADMIN` | `false` | **Deprecated (temporary migration escape hatch):** set `true` only on legacy single-operator stacks without `CF_ACCESS_IDENTITY_MAP` or `CF_ACCESS_ADMIN_EMAILS` to allow unmapped CF Access JWTs as `internal_admin` (emits startup warning and `/api/auth/config` diagnostic; ignored once any allowlist/map is set; scheduled for removal in a follow-up release) |
| `FLIGHTDECK_API_TOKEN` | `""` | Static bearer / `X-FlightDeck-Token` API token for automation |
| `CLOUDFLARE_TUNNEL_TOKEN` | **required** for `flightdeck-tunnel` | `cloudflared` tunnel token |
| `OIDC_ISSUER` / `OIDC_AUDIENCE` / `OIDC_JWKS_URL` | `""` | External OIDC RS256 JWT verification settings |
| `OIDC_CLIENT_ID` / `OIDC_AUTHORIZE_URL` / `OIDC_TOKEN_URL` / `OIDC_REDIRECT_URI` | `""` | Browser PKCE & M2M OIDC client endpoints (`OIDC_SCOPES`, `OIDC_CLAIM_NAMESPACE`, `OIDC_MAX_TOKEN_LIFETIME=900`) |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_ALLOWED_USER_IDS` | `""` | Telegram Mini App `initData` HMAC validation (`TELEGRAM_INIT_DATA_MAX_AGE_SECONDS=3600`) |

### Qdrant, Ollama, Gemini & Colab
| Variable | Default / Required | Description |
| :--- | :--- | :--- |
| `QDRANT_URL` / `QDRANT_API_KEY` | `http://host.docker.internal:6333` / **required** | Qdrant endpoint and fail-fast API key (`QDRANT_SHARED_COLLECTION=drive_knowledge_768d`) |
| `OLLAMA_URL` / `OLLAMA_MODEL` / `OLLAMA_EMBED_MODEL` | `http://host.docker.internal:11434` / `qwen2.5:3b-instruct` / `nomic-embed-text` | Local Ollama host, chat model, and 768-D embedding model |
| `OLLAMA_MAX_TIMEOUT` / `OLLAMA_EMBED_TIMEOUT` / `OLLAMA_CIRCUIT_COOLDOWN` | `8.0` / `3.5` / `15.0` | Timeout clamps and single-flight circuit breaker cooldown (seconds) |
| `GEMINI_API_KEY` | `""` | Gemini API key for `models/gemini-embedding-001` (Tier 2 & `drive_knowledge_768d`) |
| `FLIGHTDECK_COLAB_URL` / `FLIGHTDECK_COLAB_KEY` | `""` | Remote Colab CAD worker endpoint and key |
| `N8N_PUSH_WEBHOOK_URL` / `N8N_BASE_URL` / `N8N_WEBHOOK_TOKEN` | `""` | n8n webhook dispatch targets and shared auth token |

### Billing & RSI Runtime
| Variable | Default / Required | Description |
| :--- | :--- | :--- |
| `STRIPE_SECRET_KEY` / `STRIPE_WEBHOOK_SECRET` | `""` | Stripe API and webhook HMAC signing keys (`STRIPE_API_BASE`, `STRIPE_WEBHOOK_TOLERANCE_SECONDS=300`) |
| `BILLING_OFFLINE_GRACE_HOURS` | `72` | Offline entitlement grace window for cached local subscriptions |
| `FLIGHTDECK_BILLING_ENFORCE` / `FLIGHTDECK_BILLING_HMAC_SECRET` | `""` | Runtime billing enforcement toggle and internal billing sync HMAC secret |
| `RSI_DAEMON_ENABLED` / `RSI_INTERVAL_SECONDS` / `RSI_MODE` | `true` / `7200` / `audit` | RSI background audit cadence and read-only default mode |
| `FLIGHTDECK_PORT` / `FLIGHTDECK_API_HOST` / `FLIGHTDECK_API_PORT` | `8726` / `127.0.0.1` / `8081` | Host Nginx port and internal Python API bind address/port |

---

## Quick Start, Testing & CI/CD

### Local Development & Verification
Install development tooling (`pytest`, `ruff`, `mypy`, `pre-commit`) from `pyproject.toml`:

```bash
pip install -e ".[dev]"
```

Run the local test, lint, typecheck, encoding, and n8n workflow gates:

```bash
# Unit test suite (Python 3.12+, no external secrets required)
pytest -v

# Python bytecode compile + strict Ruff checks
find . -name '*.py' -not -path './.git/*' -not -path './.venv/*' -not -path './venv/*' -print0 | xargs -0 python3 -m py_compile
ruff check --select E9,F63,F7,F82 .

# Static type checking (4-module legacy ratchet configured in pyproject.toml)
mypy backend/ scripts/smoke_test.py

# UTF-8 without BOM + AST/JSON syntax verification
python3 scripts/check_encoding.py

# n8n workflow Code v2 lint + drift/isolation guard verification
python3 scripts/lint_n8n_workflows.py n8n
python3 scripts/check_n8n_drift.py n8n

# Pre-commit hooks across all tracked files
pre-commit run --all-files
```

### Docker Compose & Live Smoke Suite
Ensure `.env` defines required secrets (`QDRANT_API_KEY`, `POSTGRES_PASSWORD`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, and `CLOUDFLARE_TUNNEL_TOKEN` if running the tunnel service):

```bash
# Build and start FlightDeck (Postgres, RustFS/S3, Nginx + Python API)
docker compose up -d --build spatialops-flightdeck

# Check container health
docker compose ps

# Run end-to-end HTTP/asset smoke suite against http://127.0.0.1:8726
python3 scripts/smoke_test.py
```

### CI/CD Workflows (`.github/workflows/`)
- **`ci.yml`** (`pull_request` & `push` to `main`): Runs four parallel jobs — `test` (`pytest -v`), `lint` (`py_compile` + `ruff check --select E9,F63,F7,F82 .`), `n8n-drift-check` (`lint_n8n_workflows.py` + `check_n8n_drift.py`), and `docker-build` (validates `Dockerfile` with checksum-verified Tailwind & Typst builds).
- **`encoding-check.yml`** (`pull_request` & `push`): Runs `python3 scripts/check_encoding.py` to enforce UTF-8 without BOM and valid Python/JSON syntax across all tracked files.
- **`release.yml`** (`push` on `v*` tags): Packages a deterministic release tarball and `SHA256SUMS`, verifies a clean `docker build` from the extracted archive, attests build provenance, and publishes a GitHub Release.

---

## Documentation Index

- [Multi-Avenue Brand Settings](docs/MULTI_AVENUE_BRAND_SETTINGS.md) — Canonical palettes, fonts, logos, and isolation rules across all four avenues.
- [Per-Avenue Typst Brand Theming](docs/BRAND_THEMING_TYPST.md) — `sys.inputs`, `backend/branding.py`, `templates/brand_theme.typ`, and endpoint wiring.
- [Centralized Fail-Closed Isolation Guard](docs/ISOLATION_GUARD.md) — `WF_Common_Isolation_Guard` contract for tenant and NDA isolation across n8n workflows.
- [External OIDC Proxy & Tenant JWT RBAC](docs/OIDC_TENANT_RBAC.md) — OIDC RS256 verification, claim schemas, roles, and Keycloak realm configuration.
- [Session Handoff](docs/SESSION_HANDOFF.md) — Verified repository, container, Qdrant, and test status snapshot.
- [Ad Voiceover Script (Draft)](docs/AD_VOICEOVER_SCRIPT.md) — 60-second marketing script with visual placements.
- [Contributor & Agent Guardrails](AGENTS.md) — Local verification commands, encoding conventions, and CI parity rules.
