# SpatialOps Flight Deck

Self-hosted operations dashboard, executive Typst document compiler, and two-tier Qdrant knowledge pipeline for **SpatialOps, LLC**, **SLCreations, LLC**, **Defiant Fungi**, and **IT Field Services (White-Label)**.

## Architecture

- **Frontend:** Static offline-sovereign dashboard (`stitch_spatialops_flightdeck_dashboard/`) served by Nginx (`8726->8080/tcp`).
- **Backend:** Python stdlib HTTP/API (`backend/app.py`, `backend/db.py`, `backend/doc_helpers.py`, `backend/ollama_helpers.py`, `backend/integrations.py`, `backend/branding.py`) with zero heavy framework dependencies.
- **Database:** Local SQLite WAL (`data/flightdeck.db`, git-ignored).
- **Document Compiler:** Typst 0.15.1 (`/usr/local/bin/typst`) with installed brand fonts (`Space Grotesk`, `Inter`, `JetBrains Mono`, `UnifrakturMaguntia`, `UnifrakturCook`, `Barlow`, `Lora`).
- **Embeddings:** Tier 1 private vault uses local Ollama (`nomic-embed-text`, 768-D, `3.5s` timeout + 15s circuit breaker, hashed fallback allowed only in isolated vault). Shared `drive_knowledge_768d` accepts **only** `models/gemini-embedding-001` (768-D).
- **Vector Store:** Local `726-qdrant` (`127.0.0.1:6333`, loopback-only, fail-fast `api-key` auth).
- **MCP Server:** `mcp/server.py` (zero-dependency stdio JSON-RPC 2.0).

## Multi-Avenue Typst Branding

Single source of truth in `backend/brands/*.json` wired through `backend/branding.py` into `templates/brand_theme.typ`:

| Avenue | Entity Key | Heading / Body / Mono | Logo |
| :--- | :--- | :--- | :--- |
| **SpatialOps, LLC** | `spatialops` | `Space Grotesk` / `Inter` / `JetBrains Mono` | `spatialops-compass-emblem.png` |
| **SLCreations, LLC** | `slcreations` | `UnifrakturMaguntia` / `Inter` / `JetBrains Mono` | `slcreations-emblem.png` |
| **Defiant Fungi** | `defiant_fungi` | `UnifrakturCook` / `Barlow` / `JetBrains Mono` | `defiant-fungi-logo.png` |
| **IT Field Services (White-Label)** | `it_whitelabel` | `Inter` / `Inter` / `JetBrains Mono` | `""` (zero parent marks) |

- `/api/stage02c/compile` compiles executive Deliverable Packages (masthead, KPI grid, locked discovery table, parsed Markdown spec, formatted BOM, optional `LaserLayout` SVG, artifact checksums).
- `/api/stage03m2/invoice` compiles executive Commercial Invoices with the avenue's exact `issuer_line` and itemized BOM. Passing `FieldIT-WhiteLabel` (or `"white_label": true`) omits all SpatialOps marks.

## Two-Tier Qdrant Pipeline & Hardening Guards

`backend/integrations.py` enforces strict client and vector-space isolation (also wired into `/api/stage04/commit`):

| Tier | Collection | Embedding Model | Firewall |
| :--- | :--- | :--- | :--- |
| **Tier 1 (Private Vault)** | `client_<slug>_768d` | `nomic-embed-text` (or `hashed` fallback) | Always scoped to the matter only |
| **Tier 2 (Internal KB)** | `flightdeck_<entity>_768d` | `nomic-embed-text` (refuses `hashed` unless opted in) | Always sanitized (PII/NDA stripped) |
| **Shared Mirror** | `drive_knowledge_768d` | `models/gemini-embedding-001` **only** | Only when `qdrant_firewall == "ALLOWED"`; otherwise staged in `shared_gemini_pending.json` |

- **No fake vectors:** `push_qdrant_768d` never writes placeholder `[0.01]*768` or `hashed` vectors into `drive_knowledge_768d`.
- **Fail-fast Qdrant key:** `docker-compose.yml` uses `${QDRANT_API_KEY:?...}`, `entrypoint.sh` exits if blank, and `_qdrant_put` rejects blank keys.
- **Ollama stability:** Strict timeouts (`OLLAMA_EMBED_TIMEOUT=3.5`, `OLLAMA_MAX_TIMEOUT=8.0`), cached `/api/tags` (60s), and 15s cooldown circuit breakers prevent stalls under n8n load.
- **Fail-closed API token authentication:** `docker-compose.yml` requires `${FLIGHTDECK_API_TOKEN:?...}`, `entrypoint.sh` exits if blank, and `backend/app.py` enforces constant-time (`hmac.compare_digest`) validation of `X-FlightDeck-Token` or `Authorization: Bearer <token>` on all `/api/*` routes (except `/api/health`), ignoring all `Cf-*` headers.
- Staged bundles live in `<FLIGHTDECK_DATA_DIR>/qdrant_stage/<slug>/two_tier_bundle.json` and are purged on successful push (unless `shared_gemini_pending.json` is waiting for Gemini embeddings).

## Logging, RSI & Quality Gates

- **Persistent Event Log:** Every operator and webhook event is saved in SQLite and appended to `data/logs/flightdeck_events.jsonl` (survives container rebuilds). Query or download via `GET /api/events?limit=200` (optional `&matter_id=<ID>&format=jsonl`).
- **RSI Cadence & Read-Only Default:** `RSI_INTERVAL_SECONDS` defaults to **`7200` (12x/day)** with `RSI_MODE=audit` (`--audit-only`). The daemon scans and writes pending proposals to `data/rsi_proposals/latest_pending.json` without mutating live files; mutations require explicit `approve_mutations: true`, `RSI_MODE=mutate`, or `--stage-branch <name>`. `audit_cycle` counts every heartbeat; `generation` only increments when a mutation lands.
- **Chief-of-Staff Inner-Quality Audit:** `scripts/recursive_self_improve.py` scans for silent error swallows (`silent_swallows_total: 0`), oversized modules (`ENTROPY_BLOAT`), post-mortem lessons (`data/*/*_Lessons_*.md`), and `CAD_TEMPLATE_MISMATCH` flares -- surfaced live on **Stage 05**.
- **Stage 02c CAD Gate & Stage 02 Revision Loop:** `POST /api/stage02c/compile` returns `422 HOLD` if a non-box project only has the generic enclosure `.scad` (`waive_cad_check=true` to override). Stage 02 tracks a **`1/1` included revision cap** (`+$40` overage logging) and a **Reference Photo gate**.

## Quick Start

```powershell
# Run unit tests
pytest -v

# Start / rebuild Flight Deck
docker compose up -d --build spatialops-flightdeck

# Run end-to-end smoke suite (95/95)
python scripts/smoke_test.py

# Check service status
docker compose ps
```

## Documentation

- [Multi-Avenue Brand Settings](docs/MULTI_AVENUE_BRAND_SETTINGS.md) -- canonical palettes, fonts, logos, and rules across all 4 avenues.
- [Per-Avenue Typst Brand Theming](docs/BRAND_THEMING_TYPST.md) -- `sys.inputs`, `backend/branding.py`, and live endpoint wiring.
- [Session Handoff](docs/SESSION_HANDOFF.md) -- verified repo, container, Qdrant, and test status.
- [Ad Voiceover Script (Draft)](docs/AD_VOICEOVER_SCRIPT.md) -- ready-to-record 60-second marketing script with visual placements.
