"""Local Ollama generation, callsign nicknaming & entity quote estimation.
Hardened with cached /api/tags, strict max timeout (default 8.0s), and 15s cooldown circuit breaker.
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from typing import Any

_OTHER_OH_MOD = sys.modules.get("backend.ollama_helpers") if __name__ == "ollama_helpers" else sys.modules.get("ollama_helpers")
_BREAKER_LOCK: threading.Lock = getattr(_OTHER_OH_MOD, "_BREAKER_LOCK", None) or threading.Lock()
_BREAKER_STATE: dict[str, Any] = getattr(_OTHER_OH_MOD, "_BREAKER_STATE", None) or {
    "tags_cache": (0.0, []),
    "trip_until": 0.0,
    "state": "closed",
    "probe_in_flight": False,
}
_BREAKER_STATE.setdefault("tags_cache", (0.0, []))
_BREAKER_STATE.setdefault("trip_until", 0.0)
_BREAKER_STATE.setdefault("state", "closed")
_BREAKER_STATE.setdefault("probe_in_flight", False)


OUTBOUND_HTTP_MAX_TIMEOUT = 15.0


def parse_positive_float_env(
    name: str,
    default: float,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
) -> float:
    """Parse a positive finite float from an environment variable, falling back to default."""
    raw = os.environ.get(name)
    val = float(default)
    if raw is not None:
        cleaned = str(raw).strip()
        if cleaned:
            try:
                parsed = float(cleaned)
            except (TypeError, ValueError):
                parsed = float("nan")
            if math.isfinite(parsed) and parsed > 0.0:
                val = parsed
    if min_value is not None:
        val = max(float(min_value), val)
    if max_value is not None:
        val = min(float(max_value), val)
    return val


def parse_non_negative_float_env(
    name: str,
    default: float,
    *,
    max_value: float | None = None,
) -> float:
    """Parse a non-negative finite float from an environment variable, falling back to default."""
    raw = os.environ.get(name)
    val = float(default)
    if raw is not None:
        cleaned = str(raw).strip()
        if cleaned:
            try:
                parsed = float(cleaned)
            except (TypeError, ValueError):
                parsed = float("nan")
            if math.isfinite(parsed) and parsed >= 0.0:
                val = parsed
    if max_value is not None:
        val = min(float(max_value), val)
    return val


def parse_timeout_env(
    name: str,
    default: float,
    *,
    min_value: float = 0.5,
    max_value: float = OUTBOUND_HTTP_MAX_TIMEOUT,
) -> float:
    """Parse a positive finite outbound HTTP timeout env var, clamped to [min_value, min(max_value, 15.0)]."""
    hard_cap = min(float(max_value), OUTBOUND_HTTP_MAX_TIMEOUT)
    return parse_positive_float_env(name, default, min_value=min_value, max_value=hard_cap)


def clamp_timeout_value(
    value: Any,
    default: float,
    *,
    min_value: float = 0.5,
    max_value: float = OUTBOUND_HTTP_MAX_TIMEOUT,
) -> float:
    """Clamp an explicit timeout value to a finite positive bound capped at 15.0s."""
    hard_cap = min(float(max_value), OUTBOUND_HTTP_MAX_TIMEOUT)
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = float(default)
    if not math.isfinite(parsed) or parsed <= 0.0:
        parsed = float(default)
    return max(float(min_value), min(parsed, hard_cap))


def reset_ollama_circuit_breaker() -> None:
    """Reset cached tags and circuit breaker state (used by unit tests)."""
    with _BREAKER_LOCK:
        _BREAKER_STATE["tags_cache"] = (0.0, [])
        _BREAKER_STATE["trip_until"] = 0.0
        _BREAKER_STATE["state"] = "closed"
        _BREAKER_STATE["probe_in_flight"] = False


def _ollama_base_url() -> str:
    base_env = (
        (os.environ.get("OLLAMA_URL") or "").strip()
        or (os.environ.get("OLLAMA_BASE_URL") or "").strip()
        or "http://host.docker.internal:11434"
    ).rstrip("/")
    return base_env[: -len("/api/generate")] if base_env.endswith("/api/generate") else base_env


OLLAMA_HARD_MAX_TIMEOUT = 15.0


def _clamp_timeout(requested: float) -> float:
    max_timeout = min(parse_positive_float_env("OLLAMA_MAX_TIMEOUT", 8.0), OLLAMA_HARD_MAX_TIMEOUT)
    try:
        req = float(requested)
    except (TypeError, ValueError):
        req = max_timeout
    if not math.isfinite(req) or req <= 0.0:
        req = max_timeout
    return max(0.5, min(req, max_timeout))


def is_ollama_circuit_open() -> bool:
    """Return True while the shared Ollama circuit breaker is open or a half-open probe is in flight."""
    now = time.monotonic()
    with _BREAKER_LOCK:
        trip_until = float(_BREAKER_STATE.get("trip_until", 0.0))
        if now < trip_until:
            return True
        if _BREAKER_STATE.get("state") == "half_open" and _BREAKER_STATE.get("probe_in_flight"):
            return True
        return False


def acquire_ollama_breaker_slot() -> tuple[bool, bool]:
    """Acquire permission to call Ollama under the shared circuit breaker.

    Returns (allowed, is_probe):
      - (True, False): breaker is closed; proceed normally.
      - (True, True): cooldown expired; caller acquired the single-flight half-open probe slot.
      - (False, False): breaker is open or another half-open probe is already in flight.
    """
    now = time.monotonic()
    with _BREAKER_LOCK:
        trip_until = float(_BREAKER_STATE.get("trip_until", 0.0))
        state = _BREAKER_STATE.get("state", "closed")
        if now < trip_until:
            _BREAKER_STATE["state"] = "open"
            return False, False
        if state == "half_open":
            if _BREAKER_STATE.get("probe_in_flight"):
                return False, False
            _BREAKER_STATE["probe_in_flight"] = True
            return True, True
        if state == "open" or trip_until > 0.0:
            _BREAKER_STATE["state"] = "half_open"
            _BREAKER_STATE["probe_in_flight"] = True
            return True, True
        return True, False


def record_ollama_breaker_success(is_probe: bool = False) -> None:
    """Close the shared Ollama circuit breaker and clear any in-flight half-open probe slot."""
    with _BREAKER_LOCK:
        if is_probe or _BREAKER_STATE.get("state") == "half_open":
            _BREAKER_STATE["state"] = "closed"
            _BREAKER_STATE["trip_until"] = 0.0
            _BREAKER_STATE["probe_in_flight"] = False


def release_ollama_probe_slot(reopen: bool = True, reason: str = "ollama probe did not complete") -> None:
    """Release an in-flight half-open probe slot, optionally re-opening the breaker for cooldown."""
    cooldown = parse_positive_float_env("OLLAMA_CIRCUIT_COOLDOWN", 15.0) if reopen else 0.0
    reopened = False
    with _BREAKER_LOCK:
        if not _BREAKER_STATE.get("probe_in_flight"):
            return
        _BREAKER_STATE["probe_in_flight"] = False
        _BREAKER_STATE["state"] = "open"
        if reopen:
            _BREAKER_STATE["trip_until"] = time.monotonic() + cooldown
            reopened = True
    if reopened:
        print(f"[flightdeck-api] {reason}; re-opened circuit breaker ({cooldown:.0f}s)", flush=True)


def trip_ollama_circuit_breaker(exc: Exception, source: str = "ollama generate") -> None:
    """Trip the shared Ollama circuit breaker for OLLAMA_CIRCUIT_COOLDOWN seconds (default 15s)."""
    cooldown = parse_positive_float_env("OLLAMA_CIRCUIT_COOLDOWN", 15.0)
    with _BREAKER_LOCK:
        _BREAKER_STATE["trip_until"] = time.monotonic() + cooldown
        _BREAKER_STATE["state"] = "open"
        _BREAKER_STATE["probe_in_flight"] = False
    print(f"[flightdeck-api] {source} tripped circuit breaker ({cooldown:.0f}s): {exc}", flush=True)


def _trip_breaker(exc: Exception, source: str = "ollama generate") -> None:
    trip_ollama_circuit_breaker(exc, source=source)


def _resolve_ollama_model_with_status(
    base_url: str,
    preferred: str,
    *,
    _probe_held: bool = False,
    deadline: float | None = None,
) -> tuple[str | None, bool]:
    """Resolve an Ollama model name and report whether the circuit breaker is open/tripped.

    Returns (resolved_model_or_none, breaker_tripped_or_open).
    """
    effective_base = (base_url or "").strip().rstrip("/") or _ollama_base_url()
    now = time.monotonic()
    is_probe = False
    with _BREAKER_LOCK:
        if not _probe_held:
            trip_until = float(_BREAKER_STATE.get("trip_until", 0.0))
            state = _BREAKER_STATE.get("state", "closed")
            if now < trip_until or (state == "half_open" and _BREAKER_STATE.get("probe_in_flight")):
                return None, True
        cached_at, cached_names = _BREAKER_STATE["tags_cache"]
        names: list[str] = list(cached_names) if (cached_names and (now - cached_at) < 60.0) else []
        if not names and not _probe_held:
            trip_until = float(_BREAKER_STATE.get("trip_until", 0.0))
            state = _BREAKER_STATE.get("state", "closed")
            if state in ("open", "half_open") or trip_until > 0.0:
                _BREAKER_STATE["state"] = "half_open"
                _BREAKER_STATE["probe_in_flight"] = True
                is_probe = True

    if not names:
        tags_timeout = _clamp_timeout(parse_positive_float_env("OLLAMA_TAGS_TIMEOUT", 1.5))
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                _trip_breaker(TimeoutError("ollama tags deadline exceeded"), source="ollama tags")
                return None, True
            tags_timeout = min(tags_timeout, remaining)
        succeeded = False
        tripped = False
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{effective_base}/api/tags"), timeout=tags_timeout) as tr:
                names = [m.get("name", "") for m in (json.loads(tr.read().decode("utf-8")).get("models") or []) if m.get("name")]
            with _BREAKER_LOCK:
                _BREAKER_STATE["tags_cache"] = (time.monotonic(), list(names))
            if not _probe_held:
                record_ollama_breaker_success(is_probe)
            succeeded = True
        except Exception as _exc:
            _trip_breaker(_exc, source="ollama tags")
            tripped = True
            return None, True
        finally:
            if not _probe_held and is_probe and not succeeded and not tripped:
                release_ollama_probe_slot(reopen=True, reason="ollama tags probe did not complete")

    if names and preferred not in names:
        instruct = [n for n in names if "instruct" in n.lower()]
        return (instruct[0] if instruct else names[0]), False
    return preferred, False


def _resolve_ollama_model(
    base_url: str,
    preferred: str,
    *,
    _probe_held: bool = False,
    deadline: float | None = None,
) -> str | None:
    resolved, _tripped = _resolve_ollama_model_with_status(
        base_url,
        preferred,
        _probe_held=_probe_held,
        deadline=deadline,
    )
    return resolved


def get_ollama_tags(force_refresh: bool = False) -> dict[str, Any]:
    """Return cached or live Ollama /api/tags protected by the shared 15s circuit breaker."""
    now = time.monotonic()
    is_probe = False
    with _BREAKER_LOCK:
        trip_until = float(_BREAKER_STATE.get("trip_until", 0.0))
        state = _BREAKER_STATE.get("state", "closed")
        if now < trip_until or (state == "half_open" and _BREAKER_STATE.get("probe_in_flight")):
            return {
                "ok": False,
                "degraded": True,
                "circuit_open": True,
                "cached": False,
                "error": "ollama_circuit_open",
                "message": "Ollama circuit breaker open (cooldown active).",
                "models": [],
            }
        cached_at, cached_names = _BREAKER_STATE["tags_cache"]
        if not force_refresh and cached_names and (now - cached_at) < 60.0:
            return {
                "ok": True,
                "degraded": False,
                "circuit_open": False,
                "cached": True,
                "models": [{"name": n} for n in cached_names],
            }
        if state in ("open", "half_open") or trip_until > 0.0:
            _BREAKER_STATE["state"] = "half_open"
            _BREAKER_STATE["probe_in_flight"] = True
            is_probe = True

    base_url = _ollama_base_url()
    tags_timeout = _clamp_timeout(parse_positive_float_env("OLLAMA_TAGS_TIMEOUT", 1.5))
    succeeded = False
    tripped = False
    try:
        with urllib.request.urlopen(urllib.request.Request(f"{base_url}/api/tags"), timeout=tags_timeout) as tr:
            data = json.loads(tr.read().decode("utf-8"))
        raw_models = data.get("models") or []
        names = [m.get("name", "") for m in raw_models if isinstance(m, dict) and m.get("name")]
        with _BREAKER_LOCK:
            _BREAKER_STATE["tags_cache"] = (time.monotonic(), list(names))
        record_ollama_breaker_success(is_probe)
        succeeded = True
        return {
            "ok": True,
            "degraded": False,
            "circuit_open": False,
            "cached": False,
            "models": [{"name": n} for n in names],
        }
    except Exception as _exc:
        _trip_breaker(_exc, source="ollama tags")
        tripped = True
        return {
            "ok": False,
            "degraded": True,
            "circuit_open": True,
            "cached": False,
            "error": "ollama_unavailable",
            "message": f"Ollama tags unavailable: {_exc}",
            "models": [],
        }
    finally:
        if is_probe and not succeeded and not tripped:
            release_ollama_probe_slot(reopen=True, reason="ollama tags probe did not complete")


def get_ollama_gen_breaker_state() -> dict[str, Any]:
    """Return structured Ollama generate circuit-breaker telemetry."""
    now = time.monotonic()
    with _BREAKER_LOCK:
        trip_until = float(_BREAKER_STATE.get("trip_until") or 0.0)
        state = str(_BREAKER_STATE.get("state") or "closed")
        probe_in_flight = bool(_BREAKER_STATE.get("probe_in_flight", False))
        cached_at, cached_names = _BREAKER_STATE.get("tags_cache", (0.0, []))
        cached_count = len(cached_names) if isinstance(cached_names, list) else 0
    remaining = max(0.0, round(trip_until - now, 1))
    circuit_open = remaining > 0.0 or (state == "half_open" and probe_in_flight)
    return {
        "circuit_open": circuit_open,
        "state": state,
        "cooldown_remaining_s": remaining,
        "model": os.environ.get("OLLAMA_MODEL", "qwen2.5:3b-instruct").strip(),
        "cached_models_count": cached_count,
        "tags_cache_age_s": round(max(0.0, now - float(cached_at)), 1) if cached_at else None,
    }


def ollama_chat(
    messages: list[dict[str, Any]],
    *,
    model: str | None = None,
    temperature: float = 0.25,
    num_predict: int = 1024,
    timeout: float = 8.0,
    format_mode: str | None = None,
    source: str = "ollama chat",
    post_json: Callable[..., dict[str, Any]] | None = None,
    resolve_model: bool = True,
) -> dict[str, Any]:
    """Shared local Ollama /api/chat helper with model resolution, timeout clamp, and 15s circuit breaker.

    Never falls back to external cloud LLMs (zero-egress).
    """
    base_url = _ollama_base_url()
    preferred = (model or os.environ.get("OLLAMA_MODEL", "qwen2.5:3b-instruct")).strip()

    allowed, is_probe = acquire_ollama_breaker_slot()
    if not allowed:
        return {
            "ok": False,
            "degraded": True,
            "circuit_open": True,
            "error": "ollama_circuit_open",
            "message": "Ollama circuit breaker open (cooldown active).",
            "model": preferred,
            "content": "",
            "message_obj": {"role": "assistant", "content": ""},
            "output": "",
        }

    succeeded = False
    tripped = False
    model_to_use = preferred
    total_budget = _clamp_timeout(timeout)
    deadline = time.monotonic() + total_budget
    tags_fetched = False
    try:
        if resolve_model:
            with _BREAKER_LOCK:
                tags_cached_at_before = _BREAKER_STATE["tags_cache"][0]
            resolved, resolve_tripped = _resolve_ollama_model_with_status(
                base_url, preferred, _probe_held=True, deadline=deadline
            )
            if not resolved:
                tripped = resolve_tripped
                circuit_open = resolve_tripped or is_probe
                err_code = "ollama_circuit_open" if resolve_tripped else "ollama_unavailable"
                return {
                    "ok": False,
                    "degraded": True,
                    "circuit_open": circuit_open,
                    "error": err_code,
                    "message": "Ollama circuit breaker open (cooldown active)." if resolve_tripped else "Ollama model resolution failed.",
                    "model": preferred,
                    "content": "",
                    "message_obj": {"role": "assistant", "content": ""},
                    "output": "",
                }
            with _BREAKER_LOCK:
                tags_fetched = _BREAKER_STATE["tags_cache"][0] != tags_cached_at_before
            model_to_use = resolved

        payload: dict[str, Any] = {
            "model": model_to_use,
            "messages": messages,
            "stream": False,
            "options": {"temperature": float(temperature), "num_predict": int(num_predict)},
        }
        if format_mode:
            payload["format"] = format_mode

        if tags_fetched:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                raise TimeoutError("Ollama chat deadline exceeded after model resolution")
            clamped_timeout = min(total_budget, remaining)
        else:
            clamped_timeout = total_budget
        if post_json is not None:
            resp = post_json(f"{base_url}/api/chat", payload=payload, timeout=clamped_timeout)
        else:
            req = urllib.request.Request(
                f"{base_url}/api/chat",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=clamped_timeout) as raw_resp:
                resp = json.loads(raw_resp.read().decode("utf-8"))
        record_ollama_breaker_success(is_probe)
        succeeded = True
        msg_obj = resp.get("message") if isinstance(resp, dict) else None
        raw_content = str((msg_obj or {}).get("content") or (resp.get("response") if isinstance(resp, dict) else "") or "")
        content = re.sub(r"<think>[\s\S]*?</think>", "", raw_content, flags=re.IGNORECASE).strip()
        resolved_model = str((resp.get("model") if isinstance(resp, dict) else "") or model_to_use)
        return {
            "ok": True,
            "degraded": False,
            "circuit_open": False,
            "model": resolved_model,
            "content": content,
            "message": {"role": "assistant", "content": content},
            "output": content,
        }
    except Exception as _exc:
        _trip_breaker(_exc, source=source)
        tripped = True
        return {
            "ok": False,
            "degraded": True,
            "circuit_open": True,
            "error": str(_exc),
            "message": f"Ollama chat failed: {_exc}",
            "model": model_to_use,
            "content": "",
            "output": "",
        }
    finally:
        if is_probe and not succeeded and not tripped:
            release_ollama_probe_slot(reopen=True, reason=f"{source} probe did not complete")


def _ollama_generate(prompt: str, json_mode: bool = False, num_predict: int = 400, timeout: int = 22) -> tuple[str, str]:
    base_url = _ollama_base_url()
    preferred = os.environ.get("OLLAMA_MODEL", "qwen2.5:3b-instruct").strip()
    allowed, is_probe = acquire_ollama_breaker_slot()
    if not allowed:
        return "", "fallback"

    succeeded = False
    tripped = False
    total_budget = _clamp_timeout(timeout)
    deadline = time.monotonic() + total_budget
    try:
        with _BREAKER_LOCK:
            tags_cached_at_before = _BREAKER_STATE["tags_cache"][0]
        model_to_use, resolve_tripped = _resolve_ollama_model_with_status(
            base_url, preferred, _probe_held=True, deadline=deadline
        )
        if not model_to_use:
            tripped = resolve_tripped
            return "", "fallback"
        with _BREAKER_LOCK:
            tags_fetched = _BREAKER_STATE["tags_cache"][0] != tags_cached_at_before

        if tags_fetched:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                raise TimeoutError("Ollama generate deadline exceeded after model resolution")
            gen_timeout = min(total_budget, remaining)
        else:
            gen_timeout = total_budget

        payload: dict[str, Any] = {
            "model": model_to_use,
            "prompt": prompt,
            "stream": False,
            "options": {"temperature": 0.25, "num_predict": num_predict},
        }
        if json_mode:
            payload["format"] = "json"
        req = urllib.request.Request(
            f"{base_url}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=gen_timeout) as resp:
            raw = str(json.loads(resp.read().decode("utf-8")).get("response") or "")
        record_ollama_breaker_success(is_probe)
        succeeded = True
        raw = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE).strip()
        if raw:
            return raw, "ollama"
    except Exception as _exc:
        _trip_breaker(_exc)
        tripped = True
    finally:
        if is_probe and not succeeded and not tripped:
            release_ollama_probe_slot(reopen=True, reason="ollama generate probe did not complete")
    return "", "fallback"


def _generate_nickname(content: str) -> tuple[str, str]:
    banned = {"argon", "gemini", "claude", "cascade", "jetski", "antigravity", "omni", "nexus", "synergy", "aether"}
    nickname = ""
    source = "fallback"
    if content:
        prompt = (
            "Write a short 2 or 3 word tactical engineering project title separated by spaces "
            "(for example: P4 Telemetry Enclosure, Zero Drift Fixture, Fiber Rack Cutover). "
            "Reply with ONLY the 2 or 3 words separated by spaces, no punctuation:\n\n"
            + content[:1000]
        )
        raw, gen_src = _ollama_generate(prompt, json_mode=False, num_predict=20, timeout=8)
        if raw and gen_src == "ollama":
            cleaned = raw.strip("\"'`*_.:;- \n\t").splitlines()[0]
            words = [w for w in re.split(r"\s+", cleaned) if w and w.lower().strip(".,") not in banned][:4]
            nickname = " ".join(words)[:44].strip()
            if nickname:
                source = "ollama"

    if not nickname:
        stop = {"the", "and", "for", "with", "that", "this", "from", "into", "build", "need", "want"}
        words = [
            w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]*", content)
            if w.lower() not in stop and w.lower() not in banned
        ][:3]
        nickname = " ".join(w if any(c.isdigit() or c.isupper() for c in w[1:]) else w.capitalize() for w in words) or "726 Ops Build"
        source = "fallback"
    return nickname, source


ENTITY_PRICING_PROFILES: dict[str, dict[str, Any]] = {
    "SLCreations": {
        "design_rate": 75.0,
        "machine_rate": 40.0,
        "finish_rate": 50.0,
        "bom_mult": 1.40,
        "base_fee": 0.0,
        "defaults": {"design_hrs": 1.6, "machine_hrs": 0.75, "finish_hrs": 0.70, "bom_usd": 25.0},
        "hint": "physical studio craft (laser cutting, CNC routing, 3D printing, bespoke gifts/wood/acrylic). Typical single bespoke item: design_hrs 1.0-2.5, machine_hrs 0.4-1.5, finish_hrs 0.5-1.2, bom_usd 15-50.",
    },
    "FieldIT": {
        "design_rate": 140.0,
        "machine_rate": 0.0,
        "finish_rate": 0.0,
        "bom_mult": 1.20,
        "base_fee": 95.0,
        "defaults": {"design_hrs": 2.5, "machine_hrs": 0.0, "finish_hrs": 0.0, "bom_usd": 62.5},
        "hint": "on-site IT/network/rack field work order. design_hrs = on-site tech hours (1.0-8.0), machine_hrs = 0, finish_hrs = 0, bom_usd = cables/hardware parts (0-400).",
    },
    "Defiant Fungi": {
        "design_rate": 40.0,
        "machine_rate": 0.0,
        "finish_rate": 0.0,
        "bom_mult": 2.50,
        "base_fee": 0.0,
        "defaults": {"design_hrs": 1.5, "machine_hrs": 0.0, "finish_hrs": 0.0, "bom_usd": 48.0},
        "hint": "mycology cultivation kit or batch run. design_hrs = lab/prep hours (0.5-6.0), machine_hrs = 0, finish_hrs = 0, bom_usd = raw substrate/spawn/packaging COGS (15-200).",
    },
    "SpatialOps": {
        "design_rate": 150.0,
        "machine_rate": 0.0,
        "finish_rate": 0.0,
        "bom_mult": 1.15,
        "base_fee": 0.0,
        "defaults": {"design_hrs": 30.0, "machine_hrs": 0.0, "finish_hrs": 0.0, "bom_usd": 260.87},
        "hint": "systems architecture, CAD automation, XR, or software pipeline build. design_hrs = engineering hours (8-60), machine_hrs = 0, finish_hrs = 0, bom_usd = cloud/compute/hardware pass-through (50-800).",
    },
}


def get_entity_pricing_profile(entity: str) -> dict[str, Any]:
    """Return the shared pricing profile for an entity, aliasing FieldIT-WhiteLabel to FieldIT and falling back to SpatialOps."""
    key = "FieldIT" if entity == "FieldIT-WhiteLabel" else entity
    return ENTITY_PRICING_PROFILES.get(key, ENTITY_PRICING_PROFILES["SpatialOps"])


def _estimate_entity_quote(entity: str, content: str) -> dict[str, Any]:
    prof = get_entity_pricing_profile(entity)
    vals = dict(prof["defaults"])
    source = "preset"

    if content.strip():
        prompt = (
            f"Estimate realistic effort and raw material cost for entity '{entity}' ({prof['hint']}).\n"
            f"Project brief: {content[:800]}\n"
            "Return ONLY valid JSON with numeric keys: "
            '{"design_hrs": number, "machine_hrs": number, "finish_hrs": number, "bom_usd": number}'
        )
        raw, gen_src = _ollama_generate(prompt, json_mode=True, num_predict=90, timeout=8)
        if raw and gen_src == "ollama":
            try:
                m_json = re.search(r"\{[\s\S]*\}", raw)
                if m_json:
                    parsed = json.loads(m_json.group(0))
                    for k in ("design_hrs", "machine_hrs", "finish_hrs", "bom_usd"):
                        if isinstance(parsed.get(k), (int, float)) and parsed[k] >= 0:
                            vals[k] = round(float(parsed[k]), 2)
                    source = "ollama"
            except Exception as _exc:
                print(f"[flightdeck-api] quote parse fallback: {_exc}", flush=True)

    full_val = round(
        prof["base_fee"]
        + (vals["design_hrs"] * prof["design_rate"])
        + (vals["machine_hrs"] * prof["machine_rate"])
        + (vals["finish_hrs"] * prof["finish_rate"])
        + (vals["bom_usd"] * prof["bom_mult"]),
        2,
    )
    if entity == "SLCreations":
        floor_val = round((vals["bom_usd"] * prof["bom_mult"]) + (vals["machine_hrs"] * prof["machine_rate"]), 2)
    elif entity in ("FieldIT", "FieldIT-WhiteLabel"):
        floor_val = round(prof["base_fee"] + (vals["bom_usd"] * prof["bom_mult"]), 2)
    elif entity == "Defiant Fungi":
        floor_val = round(vals["bom_usd"] * 1.25, 2)
    else:
        floor_val = round(max(vals["bom_usd"] * prof["bom_mult"], full_val * 0.2958), 2)

    floor_val = max(15.0, min(floor_val, full_val))
    return {
        "entity": entity,
        "source": source,
        "inputs": vals,
        "full_value_usd": full_val,
        "partner_usd": round(full_val * 0.75, 2),
        "ff_usd": round(full_val * 0.50, 2),
        "overhead_floor_usd": floor_val,
    }
