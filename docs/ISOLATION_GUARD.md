# Centralized Fail-Closed Isolation Guard (`WF_Common_Isolation_Guard`)

## Overview
To eliminate isolation parsing drift and prevent confidential client data or opt-out matters from entering shared Qdrant vector storage (`drive_knowledge_768d`), all 14 data-handling SpatialOps FlightDeck n8n workflows invoke a single deterministic, fail-closed sub-workflow: **`WF_Common_Isolation_Guard`** (`HHsaJGvWPIAg0JIU`).

The version-controlled workflow definition is stored in [`n8n/WF_Common_Isolation_Guard.json`](../n8n/WF_Common_Isolation_Guard.json) and verified by [`tests/test_isolation_guard_n8n.py`](../tests/test_isolation_guard_n8n.py).

## Fail-Closed Contract
`WF_Common_Isolation_Guard` is triggered via `executeWorkflowTrigger` (`inputSource: "passthrough"`), executes with zero external network calls, zero cloud LLM calls, and zero `process.env` reads (n8n v2 safe), and routes errors to `FlightDeck Real-Time Error Alert System` (`51wm6aCPgbnUSRSC`).

1. **Webhook Unwrapping**: Unwraps `body` (object or JSON string) before evaluation so direct webhook callers (`WF_03_Rev_Invoicer`, `WF_04_Drive_Catalog`, `WF_05_RSI_Audit`, etc.) preserve isolation metadata.
2. **Normalization**: Accepts `CLIENT-ISOLATED`, `CLIENT_ISOLATED`, case/bracket/whitespace variants, `classification`, and boolean `isolated`, `client_isolated`, `is_client_isolated` flags.
3. **Fail-Closed Default**: Missing, `null`, empty, or unrecognized isolation values resolve to `CLIENT-ISOLATED` (never `INTERNAL`).
4. **Qdrant 768-D Indexing Gate**:
   - `qdrant_768d_indexing` and `allow_qdrant_768d` are always emitted with identical boolean values for backward compatibility.
   - `drive_knowledge_768d` indexing is allowed (`true`) **only** when normalized `isolation === "INTERNAL"` **and** neither `qdrant_768d_indexing` nor `allow_qdrant_768d` is `false`.
   - All `CLIENT-ISOLATED` and opt-out payloads emit `qdrant_768d_indexing: false`, `allow_qdrant_768d: false`, `qdrant_allowed: false`, and `qdrant_collection: "BLOCKED"`.

## Wired Workflows (14 Data-Handling Workflows)

| # | Workflow Name | Live n8n ID | Key Guardrail Enforcement |
|---|---|---|---|
| 1 | `WF_00_Intake_Router` | `hGcFFX7VD9uWbkx7` | Forces `avenue: "FieldIT"` + `isolation: "CLIENT-ISOLATED"` on `FieldIT WO Webhook` (`/wf-00b-fieldit-wo`) before guard invocation |
| 2 | `SpatialOps-FlightDeck Intake` | `C0MH5C8Ypa5l8Zfj` | Sends `isolated: true`, `isolation: "CLIENT-ISOLATED"`, `qdrant_768d_indexing: false` to `POST /api/matters` for `CLIENT-ISOLATED` & `body.client` payloads |
| 3 | `WF_01_Lock_Gate_Planner` | `k4gKKV54CGcuktuG` | Invokes guard on sub-workflow and webhook triggers; forwards normalized flags |
| 4 | `WF_01b_Viability_Gate` | `R0PI4j0zpjmTT4x3` | Invokes guard on trigger; forwards normalized flags |
| 5 | `WF_02_Build_Executor` | `SFqWe8jCsfwMZE1O` | Routes canonical `CLIENT-ISOLATED` to `WF_02b_Client_Dossier` (`iTt97kBXJL3CJIWg`) instead of `WF_02c_Verified_Docs` |
| 6 | `WF_02b_Client_Dossier` | `iTt97kBXJL3CJIWg` | Invokes guard and enforces `CLIENT-ISOLATED` with `qdrant_768d_indexing: false` |
| 7 | `WF_02c_Verified_Docs` | `ay9WOz67AWetyzOh` | Invokes guard on both triggers; preserves fail-closed isolation |
| 8 | `WF_03_Rev_Invoicer` | `OG1VuU1FG25wg9hy` | Unwraps webhook `body` via guard and preserves fields through `Compute Invoice & Draft Payload` |
| 9 | `WF_04_Drive_Catalog` | `f0w1yNOJCJuRaUic` | `Allow RAG-Safe Copy?` requires `isolation === "INTERNAL" && qdrant_768d_indexing !== false && allow_qdrant_768d === true` before Ollama embed & Qdrant upsert |
| 10 | `WF_05_RSI_Audit` | `ndJSFOaHQ1kRG6JR` | Unwraps webhook `body` via guard and preserves fail-closed isolation through `Friction Audit & Priority Scorer` |
| 11 | `SpatialOps: FlightDeck Telegram Router` | `DZxpSzSI3BSRl6LW` | Forces `isolation: "CLIENT-ISOLATED"` and `qdrant_768d_indexing: false` on Telegram `/catalog` and `/wo`; invokes guard before `Command Router` |
| 12 | `FlightDeck - Deterministic Doc Auto-Draft (Ollama)` | `1LbsHxu3AJD1pK66` | Invokes guard after webhook trigger and forwards normalized `classification`/`isolation`/`qdrant_768d_indexing` |
| 13 | `SpatialOps-FlightDeck Assistant` | `FXa3ZhQaBVHD6mxe` | Invokes guard after webhook trigger and passes normalized isolation fields into `Normalize Intake Payload` |
| 14 | `SpatialOps FlightDeck - Typst Print Batch (HTTP Runner)` | `3wZGtTFQILW268ME` | Invokes guard after webhook trigger and forwards normalized isolation fields to `POST Host Print Runner` |
