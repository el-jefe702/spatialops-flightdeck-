"""Local Ollama generation, callsign nicknaming & entity quote estimation.
Hardened with cached /api/tags, strict max timeout (default 8.0s), and 15s cooldown circuit breaker.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

_OTHER_OH_MOD = sys.modules.get("backend.ollama_helpers") if __name__ == "ollama_helpers" else sys.modules.get("ollama_helpers")
_BREAKER_STATE: Dict[str, Any] = getattr(_OTHER_OH_MOD, "_BREAKER_STATE", None) or {
    "tags_cache": (0.0, []),
    "trip_until": 0.0,
}


def reset_ollama_circuit_breaker() -> None:
    """Reset cached tags and circuit breaker state (used by unit tests)."""
    _BREAKER_STATE["tags_cache"] = (0.0, [])
    _BREAKER_STATE["trip_until"] = 0.0


def _ollama_base_url() -> str:
    base_env = os.environ.get("OLLAMA_URL", "http://host.docker.internal:11434").strip().rstrip("/")
    return base_env[: -len("/api/generate")] if base_env.endswith("/api/generate") else base_env


def _resolve_ollama_model(base_url: str, preferred: str) -> Optional[str]:
    now = time.monotonic()
    if now < float(_BREAKER_STATE["trip_until"]):
        return None

    cached_at, cached_names = _BREAKER_STATE["tags_cache"]
    names: List[str] = cached_names if (cached_names and (now - cached_at) < 60.0) else []
    if not names:
        tags_timeout = float(os.environ.get("OLLAMA_TAGS_TIMEOUT", "1.5"))
        cooldown = float(os.environ.get("OLLAMA_CIRCUIT_COOLDOWN", "15.0"))
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{base_url}/api/tags"), timeout=tags_timeout) as tr:
                names = [m.get("name", "") for m in (json.loads(tr.read().decode("utf-8")).get("models") or []) if m.get("name")]
                _BREAKER_STATE["tags_cache"] = (now, names)
        except Exception as _exc:
            _BREAKER_STATE["trip_until"] = time.monotonic() + cooldown
            print(f"[flightdeck-api] ollama tags tripped circuit breaker ({cooldown:.0f}s): {_exc}", flush=True)
            return None

    if names and preferred not in names:
        instruct = [n for n in names if "instruct" in n.lower()]
        return instruct[0] if instruct else names[0]
    return preferred


def _clamp_timeout(requested: float) -> float:
    max_timeout = float(os.environ.get("OLLAMA_MAX_TIMEOUT", "8.0"))
    return max(0.5, min(float(requested), max_timeout))


def is_ollama_circuit_open() -> bool:
    """Return True while the shared 15-second Ollama failure cooldown is active."""
    return time.monotonic() < float(_BREAKER_STATE["trip_until"])


def get_ollama_gen_breaker_state() -> Dict[str, Any]:
    """Return structured Ollama generate circuit-breaker telemetry."""
    now = time.monotonic()
    trip_until = float(_BREAKER_STATE.get("trip_until") or 0.0)
    remaining = max(0.0, round(trip_until - now, 1))
    cached_at, cached_names = _BREAKER_STATE.get("tags_cache", (0.0, []))
    return {
        "circuit_open": remaining > 0.0,
        "cooldown_remaining_s": remaining,
        "model": os.environ.get("OLLAMA_MODEL", "qwen2.5:3b-instruct").strip(),
        "cached_models_count": len(cached_names) if isinstance(cached_names, list) else 0,
        "tags_cache_age_s": round(max(0.0, now - float(cached_at)), 1) if cached_at else None,
    }


def trip_ollama_circuit_breaker(exc: Exception, source: str = "ollama generate") -> None:
    """Trip the shared Ollama circuit breaker for OLLAMA_CIRCUIT_COOLDOWN seconds (default 15s)."""
    cooldown = float(os.environ.get("OLLAMA_CIRCUIT_COOLDOWN", "15.0"))
    _BREAKER_STATE["trip_until"] = time.monotonic() + cooldown
    print(f"[flightdeck-api] {source} tripped circuit breaker ({cooldown:.0f}s): {exc}", flush=True)


def _trip_breaker(exc: Exception) -> None:
    trip_ollama_circuit_breaker(exc, source="ollama generate")


def _ollama_generate(prompt: str, json_mode: bool = False, num_predict: int = 400, timeout: int = 22) -> Tuple[str, str]:
    base_url = _ollama_base_url()
    preferred = os.environ.get("OLLAMA_MODEL", "qwen2.5:3b-instruct").strip()
    model_to_use = _resolve_ollama_model(base_url, preferred)
    if not model_to_use:
        return "", "fallback"

    payload: Dict[str, Any] = {
        "model": model_to_use,
        "prompt": prompt,
        "stream": False,
        "options": {"temperature": 0.25, "num_predict": num_predict},
    }
    if json_mode:
        payload["format"] = "json"
    try:
        req = urllib.request.Request(
            f"{base_url}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=_clamp_timeout(timeout)) as resp:
            raw = str(json.loads(resp.read().decode("utf-8")).get("response") or "")
            raw = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.IGNORECASE).strip()
            if raw:
                return raw, "ollama"
    except Exception as _exc:
        _trip_breaker(_exc)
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


def _estimate_entity_quote(entity: str, content: str) -> Dict[str, Any]:
    profiles: Dict[str, Dict[str, Any]] = {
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
    prof = profiles.get("FieldIT" if entity == "FieldIT-WhiteLabel" else entity, profiles["SpatialOps"])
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
