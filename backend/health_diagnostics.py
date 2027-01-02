#!/usr/bin/env python3
"""Truthful dependency health probes, pending vector queue replay, and redacted diagnostics export."""
from __future__ import annotations

import copy
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any

try:
    import branding
    import colab_cad_client
    import db
    import doc_helpers
    import integrations
    import job_runner
    import ollama_helpers
    import recursive_self_improve as rsi
    from doc_helpers import validate_matter_id
except ImportError:
    from backend import branding  # type: ignore[no-redef]
    from backend import colab_cad_client  # type: ignore[no-redef]
    from backend import db  # type: ignore[no-redef]
    from backend import doc_helpers  # type: ignore[no-redef]
    from backend import integrations  # type: ignore[no-redef]
    from backend import job_runner  # type: ignore[no-redef]
    from backend import ollama_helpers  # type: ignore[no-redef]
    import recursive_self_improve as rsi  # type: ignore[no-redef]
    from backend.doc_helpers import validate_matter_id  # type: ignore[no-redef]


_OTHER_HD_MOD = (
    sys.modules.get("backend.health_diagnostics")
    if __name__ == "health_diagnostics"
    else sys.modules.get("health_diagnostics")
)
_PROBE_LOCK: threading.Lock = getattr(_OTHER_HD_MOD, "_PROBE_LOCK", None) or threading.Lock()
_PROBE_STATE: dict[str, Any] = getattr(_OTHER_HD_MOD, "_PROBE_STATE", None) or {
    "cached_at": 0.0,
    "refresh_in_flight": False,
    "probes": {},
}
_other_queue_cache = getattr(_OTHER_HD_MOD, "_QUEUE_SCAN_CACHE", None)
_QUEUE_SCAN_CACHE: dict[tuple[str, str | None], dict[str, Any]] = (
    _other_queue_cache if isinstance(_other_queue_cache, dict) else {}
)

_SENSITIVE_KEY_RE = re.compile(
    r"(?:api[_-]?key|token|secret|password|passwd|authorization|cookie|credential|client_email|email|phone)",
    re.IGNORECASE,
)


def _invalidate_queue_scan_cache() -> None:
    """Clear cached pending vector queue scan results."""
    with _PROBE_LOCK:
        _QUEUE_SCAN_CACHE.clear()


def reset_health_probe_cache() -> None:
    """Clear cached dependency probe and queue scan results (used by unit tests)."""
    with _PROBE_LOCK:
        _PROBE_STATE["cached_at"] = 0.0
        _PROBE_STATE["refresh_in_flight"] = False
        _PROBE_STATE["probes"] = {}
        _QUEUE_SCAN_CACHE.clear()


def _probe_timeout() -> float:
    raw = ollama_helpers.parse_positive_float_env("FLIGHTDECK_HEALTH_PROBE_TIMEOUT", 0.8)
    return max(0.1, min(raw, 1.4))


def _probe_ttl() -> float:
    raw = ollama_helpers.parse_positive_float_env("FLIGHTDECK_HEALTH_PROBE_TTL", 10.0)
    return max(1.0, min(raw, 60.0))


def _redact_string(text: str) -> str:
    cleaned = colab_cad_client.sanitize_error_text(text)
    cleaned = integrations._WL_EMAIL_RE.sub("[EMAIL]", cleaned)
    cleaned = integrations._WL_PHONE_RE.sub("[PHONE]", cleaned)
    cleaned = integrations._WL_ADDR_RE.sub("[ADDRESS]", cleaned)
    return cleaned


def redact_diagnostics_payload(obj: Any) -> Any:
    """Recursively redact API keys, tokens, secrets, and client PII from diagnostics payloads."""
    if isinstance(obj, str):
        return _redact_string(obj)
    if isinstance(obj, list):
        return [redact_diagnostics_payload(item) for item in obj]
    if isinstance(obj, tuple):
        return [redact_diagnostics_payload(item) for item in obj]
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            key_str = str(k)
            if _SENSITIVE_KEY_RE.search(key_str) and v not in (None, "", False, True):
                out[key_str] = "[REDACTED]"
            else:
                out[key_str] = redact_diagnostics_payload(v)
        return out
    return obj


def _http_probe(url: str, *, timeout: float, headers: dict[str, str] | None = None) -> tuple[str, int | None, str | None, dict[str, Any] | None]:
    """Perform a short-timeout HTTP GET probe. Returns (status, latency_ms, error, json_body)."""
    req_headers = {"Accept": "application/json", "User-Agent": "SpatialOpsFlightDeckHealth/1.2"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            latency_ms = max(1, int((time.monotonic() - t0) * 1000))
            raw = resp.read(8192).decode("utf-8", errors="replace")
            parsed: dict[str, Any] | None = None
            try:
                j = json.loads(raw)
                if isinstance(j, dict):
                    parsed = j
            except Exception as exc:
                print(f"[health-diagnostics] probe JSON parse skipped: {exc}", file=sys.stderr, flush=True)
                parsed = None
            code = getattr(resp, "status", 200)
            if 200 <= int(code) < 400:
                return "ok", latency_ms, None, parsed
            return "degraded", latency_ms, f"HTTP {code}", parsed
    except urllib.error.HTTPError as http_err:
        latency_ms = max(1, int((time.monotonic() - t0) * 1000))
        # A 401/403/404/405 from a webhook root still proves the host responded; treat 5xx as degraded
        if http_err.code in (401, 403, 404, 405):
            return "ok", latency_ms, None, None
        return "degraded", latency_ms, _redact_string(f"HTTP {http_err.code}"), None
    except Exception as exc:
        latency_ms = max(1, int((time.monotonic() - t0) * 1000))
        redacted = _redact_string(str(exc))[:180]
        print(f"[health-diagnostics] HTTP probe failed: {type(exc).__name__}: {redacted}", file=sys.stderr, flush=True)
        return "offline", latency_ms, redacted, None


def _probe_ollama() -> dict[str, Any]:
    base = ollama_helpers._ollama_base_url()
    if not base:
        return {"status": "unconfigured", "latency_ms": None, "error": None, "checked_at": db.utc_now()}
    allowed, is_probe = ollama_helpers.acquire_ollama_breaker_slot()
    if not allowed:
        return {
            "status": "degraded",
            "latency_ms": None,
            "error": "Circuit breaker open",
            "checked_at": db.utc_now(),
        }
    succeeded = False
    tripped = False
    try:
        st, lat, err, data = _http_probe(f"{base}/api/tags", timeout=_probe_timeout())
        if st == "ok":
            ollama_helpers.record_ollama_breaker_success(is_probe)
            succeeded = True
        else:
            ollama_helpers.trip_ollama_circuit_breaker(
                RuntimeError(err or f"ollama health probe {st}"),
                source="health probe ollama",
            )
            tripped = True
        models_count = len((data or {}).get("models") or []) if isinstance(data, dict) else None
        return {
            "status": st,
            "latency_ms": lat,
            "error": err,
            "models_count": models_count,
            "checked_at": db.utc_now(),
        }
    except Exception as exc:
        ollama_helpers.trip_ollama_circuit_breaker(exc, source="health probe ollama")
        tripped = True
        return {
            "status": "offline",
            "latency_ms": None,
            "error": _redact_string(str(exc))[:180],
            "models_count": None,
            "checked_at": db.utc_now(),
        }
    finally:
        if is_probe and not succeeded and not tripped:
            ollama_helpers.release_ollama_probe_slot(reopen=True, reason="ollama health probe did not complete")


def _resolve_n8n_probe_url() -> str:
    for env_name in ("N8N_URL", "FLIGHTDECK_N8N_GET_URL", "FLIGHTDECK_N8N_WEBHOOK_URL", "N8N_PUSH_WEBHOOK_URL"):
        raw = os.environ.get(env_name, "").strip()
        if raw:
            parsed = urllib.parse.urlsplit(raw)
            if parsed.scheme in ("http", "https") and parsed.netloc:
                if env_name == "N8N_URL":
                    return f"{parsed.scheme}://{parsed.netloc}/healthz"
                return f"{parsed.scheme}://{parsed.netloc}/"
    return ""


def _probe_n8n() -> dict[str, Any]:
    url = _resolve_n8n_probe_url()
    if not url:
        return {
            "status": "unconfigured",
            "configured": False,
            "latency_ms": None,
            "error": None,
            "checked_at": db.utc_now(),
        }
    st, lat, err, _ = _http_probe(url, timeout=_probe_timeout())
    return {
        "status": st,
        "configured": True,
        "latency_ms": lat,
        "error": err,
        "checked_at": db.utc_now(),
    }


def _probe_colab() -> dict[str, Any]:
    colab_url = os.environ.get("FLIGHTDECK_COLAB_URL", "").strip().rstrip("/")
    if not colab_url:
        return {
            "status": "unconfigured",
            "configured": False,
            "gpu": None,
            "latency_ms": None,
            "error": None,
            "checked_at": db.utc_now(),
        }
    st, lat, err, data = _http_probe(f"{colab_url}/health", timeout=_probe_timeout())
    gpu = None
    if isinstance(data, dict):
        gpu = data.get("gpu") or data.get("device") or data.get("runtime")
    return {
        "status": st,
        "configured": True,
        "gpu": str(gpu) if gpu else ("GPU Runtime" if st == "ok" else None),
        "latency_ms": lat,
        "error": err,
        "checked_at": db.utc_now(),
    }


def _run_all_probes() -> dict[str, Any]:
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_ollama = pool.submit(_probe_ollama)
        f_n8n = pool.submit(_probe_n8n)
        f_colab = pool.submit(_probe_colab)
        return {
            "ollama": f_ollama.result(),
            "n8n": f_n8n.result(),
            "colab": f_colab.result(),
        }


def _trigger_async_probe_refresh() -> None:
    with _PROBE_LOCK:
        if _PROBE_STATE["refresh_in_flight"]:
            return
        _PROBE_STATE["refresh_in_flight"] = True

    def _worker() -> None:
        try:
            res = _run_all_probes()
            with _PROBE_LOCK:
                _PROBE_STATE["probes"] = res
                _PROBE_STATE["cached_at"] = time.monotonic()
        finally:
            with _PROBE_LOCK:
                _PROBE_STATE["refresh_in_flight"] = False

    threading.Thread(target=_worker, name="fd-health-probe", daemon=True).start()


_STAGE_MARKER_FILES = (
    "vault_nomic_pending.json",
    "shared_gemini_pending.json",
    "two_tier_bundle.json",
)


def _has_stage_files(directory: str) -> bool:
    return any(os.path.isfile(os.path.join(directory, fname)) for fname in _STAGE_MARKER_FILES)


def _iter_staged_matter_dirs(
    stage_root: str,
    target_slug: str | None = None,
) -> list[tuple[str | None, str, str]]:
    """Return (staged_tenant_id, slug, dir_path) for both qdrant_stage/<tenant>/<slug>/ and legacy qdrant_stage/<slug>/."""
    if not os.path.isdir(stage_root):
        return []
    found: list[tuple[str | None, str, str]] = []
    for entry in sorted(os.listdir(stage_root)):
        entry_path = os.path.join(stage_root, entry)
        if not os.path.isdir(entry_path):
            continue
        if _has_stage_files(entry_path) and (not target_slug or entry == target_slug):
            found.append((None, entry, entry_path))
        for child in sorted(os.listdir(entry_path)):
            child_path = os.path.join(entry_path, child)
            if not os.path.isdir(child_path):
                continue
            if target_slug and child != target_slug:
                continue
            if _has_stage_files(child_path):
                found.append((entry, child, child_path))
    return found


def _stat_file_meta(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _queue_stage_signature(stage_root: str, target_slug: str | None) -> tuple[Any, ...] | None:
    """Build a lightweight stat-only signature for qdrant_stage directories and pending queue files."""
    try:
        root_stat = os.stat(stage_root)
    except OSError:
        return None

    entries: list[tuple[str, int, tuple[int, int] | None, tuple[int, int] | None]] = []
    try:
        with os.scandir(stage_root) as it:
            for entry in it:
                try:
                    if not entry.is_dir():
                        continue
                    sub_stat = entry.stat()
                except OSError:
                    continue
                sub_path = entry.path
                if not target_slug or entry.name == target_slug:
                    entries.append(
                        (
                            entry.name,
                            sub_stat.st_mtime_ns,
                            _stat_file_meta(os.path.join(sub_path, "vault_nomic_pending.json")),
                            _stat_file_meta(os.path.join(sub_path, "shared_gemini_pending.json")),
                        )
                    )
                try:
                    with os.scandir(sub_path) as child_it:
                        for child in child_it:
                            if target_slug and child.name != target_slug:
                                continue
                            try:
                                if not child.is_dir():
                                    continue
                                child_stat = child.stat()
                            except OSError:
                                continue
                            child_path = child.path
                            entries.append(
                                (
                                    f"{entry.name}/{child.name}",
                                    child_stat.st_mtime_ns,
                                    _stat_file_meta(os.path.join(child_path, "vault_nomic_pending.json")),
                                    _stat_file_meta(os.path.join(child_path, "shared_gemini_pending.json")),
                                )
                            )
                except OSError:
                    continue
    except OSError:
        return None
    entries.sort(key=lambda item: item[0])

    return (root_stat.st_mtime_ns, tuple(entries))


def scan_pending_vector_queues(
    matter_id: str | None = None,
    *,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Scan disk-staged vault_nomic_pending.json and shared_gemini_pending.json queues."""
    stage_root = os.path.join(db.DATA_DIR, "qdrant_stage")
    target_slug: str | None = None
    if matter_id:
        valid_mid = validate_matter_id(matter_id)
        target_slug = re.sub(r"[^a-z0-9]+", "_", valid_mid.lower()).strip("_")

    cache_key = (stage_root, target_slug)
    signature = _queue_stage_signature(stage_root, target_slug)
    now_mono = time.monotonic()
    ttl = _probe_ttl()

    if not force_refresh:
        with _PROBE_LOCK:
            cached = _QUEUE_SCAN_CACHE.get(cache_key)
            if (
                cached is not None
                and cached.get("signature") == signature
                and (now_mono - float(cached.get("cached_at") or 0.0)) <= ttl
            ):
                return copy.deepcopy(cached["result"])

    vault_total = 0
    shared_total = 0
    matters: list[dict[str, Any]] = []

    for staged_tenant_id, entry, sub in _iter_staged_matter_dirs(stage_root, target_slug=target_slug):
        v_path = os.path.join(sub, "vault_nomic_pending.json")
        s_path = os.path.join(sub, "shared_gemini_pending.json")
        v_count = 0
        s_count = 0
        if os.path.isfile(v_path):
            try:
                with open(v_path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, list):
                    v_count = len(data)
            except Exception as exc:
                print(f"[health-diagnostics] vault_nomic_pending read failed ({v_path}): {exc}", file=sys.stderr, flush=True)
                v_count = 0
        if os.path.isfile(s_path):
            try:
                with open(s_path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                if isinstance(data, list):
                    s_count = len(data)
            except Exception as exc:
                print(f"[health-diagnostics] shared_gemini_pending read failed ({s_path}): {exc}", file=sys.stderr, flush=True)
                s_count = 0
        if v_count > 0 or s_count > 0:
            vault_total += v_count
            shared_total += s_count
            item_summary: dict[str, Any] = {
                "slug": entry,
                "vault_nomic_pending": v_count,
                "shared_gemini_pending": s_count,
            }
            if staged_tenant_id is not None:
                item_summary["tenant_id"] = staged_tenant_id
            matters.append(item_summary)

    result = {
        "vault_nomic_pending": vault_total,
        "shared_gemini_pending": shared_total,
        "total_pending": vault_total + shared_total,
        "matters": matters,
    }
    with _PROBE_LOCK:
        _QUEUE_SCAN_CACHE[cache_key] = {
            "cached_at": time.monotonic(),
            "signature": signature,
            "result": copy.deepcopy(result),
        }
    return result


def get_health_telemetry(*, refresh_sync: bool = False) -> dict[str, Any]:
    """Return structured, non-blocking dependency telemetry for /api/health."""
    now_mono = time.monotonic()
    ttl = _probe_ttl()

    probes: dict[str, Any]
    if refresh_sync:
        probes = _run_all_probes()
        with _PROBE_LOCK:
            _PROBE_STATE["probes"] = copy.deepcopy(probes)
            _PROBE_STATE["cached_at"] = time.monotonic()
    else:
        with _PROBE_LOCK:
            cached_at = float(_PROBE_STATE.get("cached_at") or 0.0)
            probes = copy.deepcopy(_PROBE_STATE.get("probes") or {})
        stale = (not probes) or ((now_mono - cached_at) > ttl)
        if stale:
            _trigger_async_probe_refresh()

    ollama_gen_breaker = ollama_helpers.get_ollama_gen_breaker_state()
    embed_breakers = integrations.get_embed_breaker_state()
    ollama_embed_breaker = embed_breakers["ollama_embed"]
    gemini_embed_breaker = embed_breakers["gemini_embed"]
    pending_queues = scan_pending_vector_queues(force_refresh=refresh_sync)

    ollama_probe = probes.get("ollama") or {
        "status": "degraded" if ollama_gen_breaker["circuit_open"] else "unknown",
        "latency_ms": None,
        "error": "Circuit breaker open" if ollama_gen_breaker["circuit_open"] else None,
        "checked_at": None,
    }
    n8n_probe = probes.get("n8n") or (
        {"status": "unconfigured", "configured": False, "latency_ms": None, "error": None, "checked_at": None}
        if not _resolve_n8n_probe_url()
        else {"status": "unknown", "configured": True, "latency_ms": None, "error": None, "checked_at": None}
    )
    colab_probe = probes.get("colab") or (
        {"status": "unconfigured", "configured": False, "gpu": None, "latency_ms": None, "error": None, "checked_at": None}
        if not os.environ.get("FLIGHTDECK_COLAB_URL", "").strip()
        else {"status": "unknown", "configured": True, "gpu": None, "latency_ms": None, "error": None, "checked_at": None}
    )

    ollama_gen_status = "degraded" if ollama_gen_breaker["circuit_open"] else ollama_probe.get("status", "unknown")
    ollama_embed_status = "degraded" if ollama_embed_breaker["circuit_open"] else ollama_probe.get("status", "unknown")
    if not gemini_embed_breaker["configured"]:
        gemini_embed_status = "unconfigured"
    elif gemini_embed_breaker["circuit_open"]:
        gemini_embed_status = "degraded"
    else:
        gemini_embed_status = "ok"

    dependencies = {
        "ollama_generate": {
            "status": ollama_gen_status,
            "circuit_open": ollama_gen_breaker["circuit_open"],
            "cooldown_remaining_s": ollama_gen_breaker["cooldown_remaining_s"],
            "model": ollama_gen_breaker["model"],
            "latency_ms": ollama_probe.get("latency_ms"),
            "error": "Circuit breaker open" if ollama_gen_breaker["circuit_open"] else ollama_probe.get("error"),
            "checked_at": ollama_probe.get("checked_at"),
        },
        "ollama_embed": {
            "status": ollama_embed_status,
            "circuit_open": ollama_embed_breaker["circuit_open"],
            "cooldown_remaining_s": ollama_embed_breaker["cooldown_remaining_s"],
            "model": ollama_embed_breaker["model"],
            "latency_ms": ollama_probe.get("latency_ms"),
            "error": "Circuit breaker open" if ollama_embed_breaker["circuit_open"] else ollama_probe.get("error"),
            "checked_at": ollama_probe.get("checked_at"),
        },
        "gemini_embed": {
            "status": gemini_embed_status,
            "configured": gemini_embed_breaker["configured"],
            "circuit_open": gemini_embed_breaker["circuit_open"],
            "cooldown_remaining_s": gemini_embed_breaker["cooldown_remaining_s"],
            "model": gemini_embed_breaker["model"],
        },
        "n8n": n8n_probe,
        "colab": colab_probe,
        "pending_queues": pending_queues,
    }

    # Compute rolled-up dependency health status
    degraded_reasons: list[str] = []
    if ollama_gen_breaker["circuit_open"]:
        degraded_reasons.append(f"ollama_generate breaker open ({ollama_gen_breaker['cooldown_remaining_s']}s)")
    if ollama_embed_breaker["circuit_open"]:
        degraded_reasons.append(f"ollama_embed breaker open ({ollama_embed_breaker['cooldown_remaining_s']}s)")
    if gemini_embed_breaker["circuit_open"]:
        degraded_reasons.append(f"gemini_embed breaker open ({gemini_embed_breaker['cooldown_remaining_s']}s)")
    if pending_queues["total_pending"] > 0:
        degraded_reasons.append(f"{pending_queues['total_pending']} pending vector chunk(s)")
    if ollama_gen_status == "offline":
        degraded_reasons.append("ollama unreachable")
    if n8n_probe.get("status") in ("offline", "degraded"):
        degraded_reasons.append(f"n8n {n8n_probe.get('status')}")
    if colab_probe.get("status") in ("offline", "degraded"):
        degraded_reasons.append(f"colab {colab_probe.get('status')}")

    if ollama_gen_status == "offline" and n8n_probe.get("status") == "offline":
        deps_status = "offline"
    elif degraded_reasons:
        deps_status = "degraded"
    elif n8n_probe.get("status") == "unconfigured" and ollama_gen_status == "unknown":
        deps_status = "ok"
    else:
        deps_status = "ok"

    return {
        "dependencies_status": deps_status,
        "degraded_reasons": degraded_reasons,
        "dependencies": dependencies,
        "active_jobs": job_runner.active_job_count(),
    }


def _is_record_shared_blocked(record: dict[str, Any], *, default_isolated: bool = False) -> bool:
    """Return True if a matter, manifest, or queue item must be blocked from shared Gemini egress."""
    if not isinstance(record, dict):
        return True
    if default_isolated and "isolated" not in record:
        return True
    if integrations.is_isolated_classification(record) or integrations.is_client_isolated_payload(record):
        return True
    if integrations._is_indexing_opted_out(record):
        return True
    if str(record.get("qdrant_firewall") or "").strip().upper() in {"BLOCKED", "ISOLATED"}:
        return True
    if "entity" in record:
        raw_entity = str(record.get("entity") or "").strip()
        try:
            if branding.resolve_entity_key(raw_entity) == "it_whitelabel":
                return True
        except ValueError:
            return True
    return False


def _normalize_matter_slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").lower()).strip("_")


def _build_tenant_slug_index(tenant_id: str) -> dict[str, dict[str, Any]]:
    """Load and index lightweight matter isolation records by normalized slug for one tenant."""
    records = db.list_matter_isolation_records(tenant_id)
    index: dict[str, dict[str, Any]] = {}
    for rec in records:
        if not isinstance(rec, dict):
            continue
        mid = str(rec.get("matter_id") or "").strip()
        if not mid:
            continue
        norm_slug = _normalize_matter_slug(mid)
        if not norm_slug:
            continue
        existing = index.get(norm_slug)
        if existing is None or (
            not _is_record_shared_blocked(existing, default_isolated=True)
            and _is_record_shared_blocked(rec, default_isolated=True)
        ):
            index[norm_slug] = rec
    return index


def _load_staged_matter_context(
    slug: str,
    tenant_id: str | None = None,
    *,
    slug_map: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, bool]:
    """Load the matter record and catalog manifest for a staged slug.

    Returns (matter_record, manifest_record, lookup_error). When lookup_error is True,
    callers must fail closed.
    """
    if tenant_id is not None and str(tenant_id).strip() != "":
        try:
            lookup_tid = db.validate_tenant_id(tenant_id)
        except ValueError as exc:
            print(f"[health-diagnostics] invalid staged tenant_id ({tenant_id!r}); failing closed: {exc}", file=sys.stderr, flush=True)
            return None, None, True
    else:
        lookup_tid = db.INTERNAL_TENANT_ID

    norm_slug = _normalize_matter_slug(slug)
    if not norm_slug:
        return None, None, False

    if slug_map is not None:
        matter_rec = slug_map.get(norm_slug)
    else:
        try:
            matter_rec = _build_tenant_slug_index(lookup_tid).get(norm_slug)
        except Exception as exc:
            print(f"[health-diagnostics] matter isolation lookup failed ({lookup_tid}/{slug}); failing closed: {exc}", file=sys.stderr, flush=True)
            return None, None, True
    if matter_rec is None:
        return None, None, False
    mid = str(matter_rec.get("matter_id") or "")
    manifest: dict[str, Any] | None = None
    if mid:
        try:
            raw_manifest = doc_helpers.get_matter_bytes(
                mid,
                f"{mid}_catalog_manifest.json",
                tenant_id=lookup_tid,
            )
        except Exception as exc:
            print(f"[health-diagnostics] manifest lookup failed ({lookup_tid}/{mid}); failing closed: {exc}", file=sys.stderr, flush=True)
            return matter_rec, None, True
        if raw_manifest is not None:
            try:
                parsed_manifest = json.loads(raw_manifest.decode("utf-8"))
            except Exception as exc:
                print(f"[health-diagnostics] manifest parse failed ({lookup_tid}/{mid}); failing closed: {exc}", file=sys.stderr, flush=True)
                return matter_rec, None, True
            if not isinstance(parsed_manifest, dict):
                return matter_rec, None, True
            manifest = parsed_manifest
    return matter_rec, manifest, False


def _is_slug_client_isolated(
    slug: str,
    tenant_id: str | None = None,
    *,
    slug_map: dict[str, dict[str, Any]] | None = None,
) -> bool:
    """Fail-closed check: return True if the matter matching slug is [CLIENT-ISOLATED], opted out, or unknown."""
    matter_rec, manifest_rec, lookup_err = _load_staged_matter_context(
        slug,
        tenant_id=tenant_id,
        slug_map=slug_map,
    )
    if lookup_err or matter_rec is None:
        return True
    if _is_record_shared_blocked(matter_rec, default_isolated=True):
        return True
    if manifest_rec is not None and _is_record_shared_blocked(manifest_rec, default_isolated=False):
        return True
    return False


def replay_pending_queues(*, matter_id: str | None = None) -> dict[str, Any]:
    """Replay staged vault_nomic_pending.json and shared_gemini_pending.json queues.

    Strictly enforces [CLIENT-ISOLATED] firewall: isolated matters, qdrant_768d_indexing=false
    matters, it_whitelabel records, and unknown entities are NEVER sent to Gemini embeddings
    or shared Qdrant collections.
    """
    target_slug: str | None = None
    if matter_id is not None and str(matter_id).strip() != "":
        valid_mid = validate_matter_id(matter_id)
        target_slug = _normalize_matter_slug(valid_mid)

    stage_root = os.path.join(db.DATA_DIR, "qdrant_stage")
    replayed_vault = 0
    replayed_shared = 0
    remaining_vault = 0
    remaining_shared = 0
    blocked_isolated_matters: list[str] = []
    matter_summaries: list[dict[str, Any]] = []

    qdrant_url = os.environ.get("QDRANT_URL", "").strip().rstrip("/")
    qdrant_key = os.environ.get("QDRANT_API_KEY", "").strip()
    shared_col = os.environ.get("QDRANT_SHARED_COLLECTION", "drive_knowledge_768d").strip() or "drive_knowledge_768d"

    if not os.path.isdir(stage_root):
        return {
            "replayed_vault": 0,
            "replayed_shared": 0,
            "remaining_vault": 0,
            "remaining_shared": 0,
            "blocked_isolated_matters": [],
            "matters": [],
        }

    import hashlib
    import uuid as uuid_mod

    tenant_slug_maps: dict[str, dict[str, dict[str, Any]] | None] = {}

    try:
        for staged_tenant_id, entry, sub in _iter_staged_matter_dirs(stage_root, target_slug=target_slug):
            lookup_tid: str | None = None
            if staged_tenant_id is not None and str(staged_tenant_id).strip() != "":
                try:
                    lookup_tid = db.validate_tenant_id(staged_tenant_id)
                except ValueError as exc:
                    print(f"[health-diagnostics] invalid staged tenant_id ({staged_tenant_id!r}); failing closed: {exc}", file=sys.stderr, flush=True)
            else:
                lookup_tid = db.INTERNAL_TENANT_ID

            if lookup_tid is None:
                matter_rec, manifest_rec, context_err = None, None, True
            else:
                if lookup_tid not in tenant_slug_maps:
                    try:
                        tenant_slug_maps[lookup_tid] = _build_tenant_slug_index(lookup_tid)
                    except Exception as exc:
                        print(f"[health-diagnostics] matter isolation batch lookup failed ({lookup_tid}); failing closed: {exc}", file=sys.stderr, flush=True)
                        tenant_slug_maps[lookup_tid] = None
                tenant_map = tenant_slug_maps[lookup_tid]
                if tenant_map is None:
                    matter_rec, manifest_rec, context_err = None, None, True
                else:
                    matter_rec, manifest_rec, context_err = _load_staged_matter_context(
                        entry,
                        tenant_id=lookup_tid,
                        slug_map=tenant_map,
                    )
            isolated = (
                context_err
                or matter_rec is None
                or _is_record_shared_blocked(matter_rec, default_isolated=True)
                or (manifest_rec is not None and _is_record_shared_blocked(manifest_rec, default_isolated=False))
            )
            vault_opted_out = context_err or integrations._is_indexing_opted_out(matter_rec, manifest_rec)
            v_path = os.path.join(sub, "vault_nomic_pending.json")
            s_path = os.path.join(sub, "shared_gemini_pending.json")
            m_replayed_v = 0
            m_replayed_s = 0
            m_rem_v = 0
            m_rem_s = 0
            m_blocked = False
            m_error: str | None = None

            # Replay Tier 1 private vault (local Ollama nomic-embed-text)
            if os.path.isfile(v_path):
                try:
                    with open(v_path, "r", encoding="utf-8") as fh:
                        v_items = json.load(fh)
                except Exception as exc:
                    print(f"[health-diagnostics] vault_nomic_pending replay parse failed ({v_path}): {exc}", file=sys.stderr, flush=True)
                    v_items = []
                if isinstance(v_items, list) and v_items:
                    eligible_v: list[tuple[dict[str, Any], str, str, str | None]] = []
                    still_pending: list[dict[str, Any]] = []
                    for item in v_items:
                        if not isinstance(item, dict):
                            still_pending.append({"raw": item, "reason": "blocked_invalid_item"})
                            continue
                        if vault_opted_out or integrations._is_indexing_opted_out(item):
                            updated_item = dict(item)
                            updated_item["reason"] = "blocked_qdrant_indexing_opted_out"
                            still_pending.append(updated_item)
                            continue
                        raw_ent = str(item.get("entity")).strip() if ("entity" in item and item.get("entity") is not None) else "spatialops"
                        try:
                            ent_key = branding.resolve_entity_key(raw_ent)
                        except ValueError as exc:
                            updated_item = dict(item)
                            updated_item["reason"] = f"blocked_unknown_entity: {exc}"
                            still_pending.append(updated_item)
                            continue
                        item_tid = str(item.get("tenant_id") or staged_tenant_id or "").strip() or None
                        if ent_key == "it_whitelabel":
                            try:
                                vault_col = integrations.tenant_collection_name(item_tid or "")
                            except ValueError as exc:
                                updated_item = dict(item)
                                updated_item["reason"] = f"blocked_invalid_tenant_id: {exc}"
                                still_pending.append(updated_item)
                                continue
                        else:
                            vault_col = f"client_{entry}_nomic_768d"
                        eligible_v.append((item, ent_key, vault_col, item_tid))

                    if eligible_v:
                        texts = [str(it.get("text") or "") for it, _, _, _ in eligible_v]
                        emb_results = integrations.embed_ollama_batch(texts)
                        pts_by_col: dict[str, list[dict[str, Any]]] = {}
                        succeeded_v_items: list[dict[str, Any]] = []
                        for (item, ent_key, vault_col, item_tid), (vec, src) in zip(eligible_v, emb_results, strict=True):
                            if src == "ollama" and len(vec) == 768:
                                doc_id = str(item.get("doc_id") or "doc")
                                c_idx = int(item.get("chunk_index") or 0)
                                ch = str(item.get("text") or "")
                                pid = str(uuid_mod.UUID(hashlib.md5(f"{vault_col}:{doc_id}:{c_idx}:{ch}".encode()).hexdigest()))
                                payload: dict[str, Any] = {
                                    "tier": "client_isolated",
                                    "matter_slug": entry,
                                    "entity": ent_key,
                                    "doc_id": doc_id,
                                    "embedding_model": "nomic-embed-text",
                                    "dimensions": 768,
                                    "text": ch,
                                }
                                if item_tid is not None:
                                    payload["tenant_id"] = item_tid
                                if item.get("matter_id"):
                                    payload["matter_id"] = str(item.get("matter_id"))
                                pts_by_col.setdefault(vault_col, []).append(
                                    {
                                        "id": pid,
                                        "vector": vec,
                                        "payload": payload,
                                    }
                                )
                                succeeded_v_items.append(item)
                            else:
                                updated_item = dict(item)
                                updated_item["reason"] = src
                                still_pending.append(updated_item)

                        if succeeded_v_items:
                            if qdrant_url and qdrant_key:
                                try:
                                    for col_name, pts in pts_by_col.items():
                                        integrations._qdrant_put(qdrant_url, qdrant_key, col_name, pts)
                                    m_replayed_v += len(succeeded_v_items)
                                except Exception as exc:
                                    m_error = _redact_string(str(exc))[:180]
                                    print(
                                        f"[health-diagnostics] vault Qdrant replay failed: {type(exc).__name__}: {m_error}",
                                        file=sys.stderr,
                                        flush=True,
                                    )
                                    still_pending.extend(succeeded_v_items)
                            else:
                                m_replayed_v += len(succeeded_v_items)

                    m_rem_v = len(still_pending)
                    if still_pending:
                        with open(v_path, "w", encoding="utf-8") as fh:
                            json.dump(still_pending, fh, indent=2)
                    else:
                        try:
                            os.remove(v_path)
                        except OSError as exc:
                            print(f"[health-diagnostics] vault_nomic_pending remove failed ({v_path}): {exc}", file=sys.stderr, flush=True)

            # Replay Tier 2 / Shared Gemini queue (STRICTLY BLOCKED for [CLIENT-ISOLATED] matters)
            if os.path.isfile(s_path):
                try:
                    with open(s_path, "r", encoding="utf-8") as fh:
                        s_items = json.load(fh)
                except Exception as exc:
                    print(f"[health-diagnostics] shared_gemini_pending replay parse failed ({s_path}): {exc}", file=sys.stderr, flush=True)
                    s_items = []
                if isinstance(s_items, list) and s_items:
                    if isolated:
                        m_blocked = True
                        m_rem_s = len(s_items)
                        if entry not in blocked_isolated_matters:
                            blocked_isolated_matters.append(entry)
                    else:
                        eligible_s: list[tuple[dict[str, Any], str]] = []
                        still_pending_s: list[dict[str, Any]] = []
                        for item in s_items:
                            if not isinstance(item, dict):
                                m_blocked = True
                                still_pending_s.append({"raw": item, "reason": "blocked_invalid_item"})
                                continue
                            if _is_record_shared_blocked(item, default_isolated=False):
                                m_blocked = True
                                updated_item = dict(item)
                                if not updated_item.get("reason"):
                                    updated_item["reason"] = "blocked_client_isolated"
                                still_pending_s.append(updated_item)
                                continue
                            raw_ent = str(item.get("entity")).strip() if ("entity" in item and item.get("entity") is not None) else "spatialops"
                            try:
                                ent_key = branding.resolve_entity_key(raw_ent)
                            except ValueError as exc:
                                m_blocked = True
                                updated_item = dict(item)
                                updated_item["reason"] = f"blocked_unknown_entity: {exc}"
                                still_pending_s.append(updated_item)
                                continue
                            if ent_key == "it_whitelabel":
                                m_blocked = True
                                updated_item = dict(item)
                                updated_item["reason"] = "blocked_client_isolated: it_whitelabel forbidden on shared Gemini tier"
                                still_pending_s.append(updated_item)
                                continue
                            eligible_s.append((item, ent_key))

                        if m_blocked and entry not in blocked_isolated_matters:
                            blocked_isolated_matters.append(entry)

                        if eligible_s:
                            texts = [str(it.get("text") or "") for it, _ in eligible_s]
                            emb_results = integrations.embed_gemini_batch(texts)
                            kb_by_col: dict[str, list[dict[str, Any]]] = {}
                            shared_pts: list[dict[str, Any]] = []
                            succeeded_s_items: list[dict[str, Any]] = []
                            for (item, ent_key), (vec, src) in zip(eligible_s, emb_results, strict=True):
                                if src == integrations.SHARED_REQUIRED_EMBED_MODEL and len(vec) == 768:
                                    kb_col = f"flightdeck_{ent_key}_768d"
                                    doc_id = str(item.get("doc_id") or "doc")
                                    c_idx = int(item.get("chunk_index") or 0)
                                    clean = str(item.get("text") or "")
                                    kb_id = str(uuid_mod.UUID(hashlib.md5(f"{kb_col}:{doc_id}:{c_idx}:{clean}".encode()).hexdigest()))
                                    kb_payload = {
                                        "tier": "internal_sanitized",
                                        "entity": ent_key,
                                        "doc_id": doc_id,
                                        "embedding_model": integrations.SHARED_REQUIRED_EMBED_MODEL,
                                        "dimensions": 768,
                                        "text": clean,
                                    }
                                    kb_by_col.setdefault(kb_col, []).append({"id": kb_id, "vector": vec, "payload": kb_payload})
                                    if item.get("mirror_shared") and ent_key != "it_whitelabel":
                                        shared_id = str(uuid_mod.UUID(hashlib.md5(f"{shared_col}:{doc_id}:{c_idx}:{clean}".encode()).hexdigest()))
                                        shared_pts.append({"id": shared_id, "vector": vec, "payload": {**kb_payload, "source_scope": "two_tier_kb"}})
                                    succeeded_s_items.append(item)
                                else:
                                    updated_item = dict(item)
                                    updated_item["reason"] = src
                                    still_pending_s.append(updated_item)

                            if succeeded_s_items:
                                if qdrant_url and qdrant_key:
                                    try:
                                        for kb_col, pts in kb_by_col.items():
                                            integrations._qdrant_put(qdrant_url, qdrant_key, kb_col, pts)
                                        if shared_pts:
                                            integrations._qdrant_put(qdrant_url, qdrant_key, shared_col, shared_pts)
                                        m_replayed_s += len(succeeded_s_items)
                                    except Exception as exc:
                                        m_error = _redact_string(str(exc))[:180]
                                        print(
                                            f"[health-diagnostics] shared Qdrant replay failed: {type(exc).__name__}: {m_error}",
                                            file=sys.stderr,
                                            flush=True,
                                        )
                                        still_pending_s.extend(succeeded_s_items)
                                else:
                                    m_replayed_s += len(succeeded_s_items)

                        m_rem_s = len(still_pending_s)
                        if still_pending_s:
                            with open(s_path, "w", encoding="utf-8") as fh:
                                json.dump(still_pending_s, fh, indent=2)
                        else:
                            try:
                                os.remove(s_path)
                            except OSError as exc:
                                print(f"[health-diagnostics] shared_gemini_pending remove failed ({s_path}): {exc}", file=sys.stderr, flush=True)

            replayed_vault += m_replayed_v
            replayed_shared += m_replayed_s
            remaining_vault += m_rem_v
            remaining_shared += m_rem_s
            if any((m_replayed_v, m_replayed_s, m_rem_v, m_rem_s, m_blocked, m_error)):
                summary_entry: dict[str, Any] = {
                    "slug": entry,
                    "isolated": isolated,
                    "blocked_isolated": m_blocked,
                    "replayed_vault": m_replayed_v,
                    "replayed_shared": m_replayed_s,
                    "remaining_vault": m_rem_v,
                    "remaining_shared": m_rem_s,
                    "error": m_error,
                }
                if staged_tenant_id is not None:
                    summary_entry["tenant_id"] = staged_tenant_id
                matter_summaries.append(summary_entry)
    finally:
        _invalidate_queue_scan_cache()

    return {
        "replayed_vault": replayed_vault,
        "replayed_shared": replayed_shared,
        "remaining_vault": remaining_vault,
        "remaining_shared": remaining_shared,
        "blocked_isolated_matters": blocked_isolated_matters,
        "matters": matter_summaries,
    }


def build_diagnostics_export(*, matter_id: str | None = None, event_limit: int = 200) -> dict[str, Any]:
    """Build a redacted JSON diagnostics bundle for one-click operator export."""
    valid_mid: str | None = None
    if matter_id is not None and str(matter_id).strip() != "":
        valid_mid = validate_matter_id(matter_id)

    rsi_summary = rsi.get_rsi_summary()
    telemetry = get_health_telemetry(refresh_sync=False)
    with db.STATE_LOCK:
        events = db.list_events(db.INTERNAL_TENANT_ID, matter_id=valid_mid, limit=max(1, min(int(event_limit), 500)))
    jobs = job_runner.list_jobs(matter_id=valid_mid, limit=50, allow_all_tenants=True)

    bundle = {
        "exported_at": db.utc_now(),
        "service": "spatialops-flightdeck-api",
        "matter_id": valid_mid,
        "rsi_summary": rsi_summary,
        "health": telemetry,
        "jobs": jobs,
        "events_count": len(events),
        "events": events,
    }
    return redact_diagnostics_payload(bundle)
