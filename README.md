# SpatialOps Flight Deck

Self-hosted operations dashboard and two-tier Qdrant knowledge pipeline for **SpatialOps, LLC**, **SLCreations**, and **Defiant Fungi**.

## Architecture

- **Frontend:** Static dashboard (`stitch_spatialops_flightdeck_dashboard/`) served by Nginx (`8726->8080/tcp`).
- **Backend:** Python stdlib HTTP/API (`backend/app.py`, `backend/db.py`, `backend/integrations.py`) with zero heavy framework dependencies.
- **Database:** Local SQLite (`data/flightdeck.db`, git-ignored).
- **Document Compiler:** Typst PDF compilation built into the container (`/usr/local/bin/typst`).
- **Embeddings:** Local Ollama (`http://host.docker.internal:11434`, `nomic-embed-text` 768-D) with deterministic hashed fallback.
- **Vector Store:** Local `726-qdrant` (`127.0.0.1:6333`, loopback-only, `api-key` auth).
- **MCP Server:** `mcp/server.py`.

## Two-Tier Qdrant Pipeline

`backend/integrations.py` enforces strict client isolation:

| Tier | Collection | Content | Firewall |
|---|---|---|---|
| **Tier 1 (Private Vault)** | `client_<slug>_768d` | Full matter text | Always scoped to the matter only |
| **Tier 2 (Internal KB)** | `flightdeck_<entity>_768d` | White-labeled (PII/NDA stripped) | Always sanitized |
| **Shared Mirror** | `drive_knowledge_768d` | White-labeled (PII/NDA stripped) | Only when `qdrant_firewall == "ALLOWED"` |

Staged bundles are written to `<FLIGHTDECK_DATA_DIR>/qdrant_stage/<slug>/two_tier_bundle.json` and automatically purged on successful push by `cleanup_qdrant_stage`.

## Quick Start

```powershell
# Run unit tests
pytest -v

# Start / rebuild Flight Deck
docker compose up -d --build spatialops-flightdeck

# Check service status
docker compose ps
```

## Security & Configuration

- Secrets live in `.env` (git-ignored). Keep ACLs restricted to owner, `Administrators`, and `SYSTEM`.
- `QDRANT_URL` and `QDRANT_API_KEY` are passed via Docker Compose; Qdrant stays bound to loopback/Docker networking.
- Pull the embedding model on the host for semantic 768-D vectors:
  ```powershell
  ollama pull nomic-embed-text
  ```

## Documentation

- [Per-Avenue Typst Brand Theming](docs/BRAND_THEMING_TYPST.md) — logos, color palettes, and PDF compilation specs for SpatialOps, LLC, SLCreations, and Defiant Fungi.
