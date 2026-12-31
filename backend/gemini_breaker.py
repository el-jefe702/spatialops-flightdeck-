"""Shared thread-safe circuit breaker for all backend Gemini API callers.

Uses Python standard library modules only and shares lock/state across dual
module imports (``gemini_breaker`` and ``backend.gemini_breaker``) via
``sys.modules`` following the established ``backend/ollama_helpers.py`` pattern.
"""
from __future__ import annotations

import http.client
import math
import os
import sys
import threading
import time
import urllib.error
from typing import Any

DEFAULT_GEMINI_COOLDOWN = 15.0

_OTHER_GB_MOD = (
    sys.modules.get("backend.gemini_breaker")
    if __name__ == "gemini_breaker"
    else sys.modules.get("gemini_breaker")
)
_BREAKER_LOCK: threading.Lock = getattr(_OTHER_GB_MOD, "_BREAKER_LOCK", None) or threading.Lock()
_BREAKER_STATE: dict[str, Any] = getattr(_OTHER_GB_MOD, "_BREAKER_STATE", None) or {
    "trip_until": 0.0,
    "state": "closed",
    "probe_in_flight": False,
}
_BREAKER_STATE.setdefault("trip_until", 0.0)
_BREAKER_STATE.setdefault("state", "closed")
_BREAKER_STATE.setdefault("probe_in_flight", False)


def _parse_positive_float_env_opt(name: str) -> float | None:
    """Parse a positive finite float from an environment variable, or return None if unset/invalid."""
    raw = os.environ.get(name)
    if raw is None:
        return None
    cleaned = str(raw).strip()
    if not cleaned:
        return None
    try:
        parsed = float(cleaned)
    except (TypeError, ValueError):
        return None
    if math.isfinite(parsed) and parsed > 0.0:
        return parsed
    return None


def resolve_gemini_cooldown(
    primary_env: str | None = None,
    default: float = DEFAULT_GEMINI_COOLDOWN,
) -> float:
    """Resolve Gemini cooldown duration from GEMINI_CIRCUIT_COOLDOWN / GEMINI_CAD_CIRCUIT_COOLDOWN (default 15.0s)."""
    env_order: list[str] = []
    if primary_env:
        env_order.append(primary_env)
    for env_name in ("GEMINI_CIRCUIT_COOLDOWN", "GEMINI_CAD_CIRCUIT_COOLDOWN"):
        if env_name not in env_order:
            env_order.append(env_name)
    for env_name in env_order:
        parsed = _parse_positive_float_env_opt(env_name)
        if parsed is not None:
            return parsed
    return float(default)


def is_transient_gemini_error(exc: BaseException) -> bool:
    """Return True if exc is a transient Gemini failure that should trip the shared breaker.

    Trips ONLY on:
      - HTTP 429 or HTTP 5xx (never non-429 4xx or 3xx redirects)
      - Timeouts (TimeoutError / socket.timeout)
      - Connection/transport errors (urllib.error.URLError, ConnectionError, OSError)
      - http.client.HTTPException
    Excludes redirect rejections.
    """
    if isinstance(exc, urllib.error.HTTPError):
        status = getattr(exc, "code", None)
        return isinstance(status, int) and (status == 429 or status >= 500)
    if "redirect (" in str(exc).lower():
        return False
    return isinstance(
        exc,
        (
            urllib.error.URLError,
            TimeoutError,
            ConnectionError,
            OSError,
            http.client.HTTPException,
        ),
    )


def reset_gemini_circuit_breaker() -> None:
    """Reset the shared Gemini circuit breaker state (used by unit tests and reset wrappers)."""
    with _BREAKER_LOCK:
        _BREAKER_STATE["trip_until"] = 0.0
        _BREAKER_STATE["state"] = "closed"
        _BREAKER_STATE["probe_in_flight"] = False


def is_gemini_circuit_open() -> bool:
    """Return True while the shared Gemini circuit breaker is open or a half-open probe is in flight."""
    now = time.monotonic()
    with _BREAKER_LOCK:
        trip_until = float(_BREAKER_STATE.get("trip_until", 0.0))
        if now < trip_until:
            return True
        if _BREAKER_STATE.get("state") == "half_open" and _BREAKER_STATE.get("probe_in_flight"):
            return True
        return False


def acquire_gemini_breaker_slot() -> tuple[bool, bool]:
    """Acquire permission to call Gemini under the shared circuit breaker.

    Returns (allowed, is_probe):
      - (True, False): breaker is closed; proceed normally.
      - (True, True): cooldown expired; caller acquired the single-flight half-open probe slot.
      - (False, False): breaker is open or another half-open probe is already in flight.
    """
    now = time.monotonic()
    with _BREAKER_LOCK:
        trip_until = float(_BREAKER_STATE.get("trip_until", 0.0))
        state = str(_BREAKER_STATE.get("state", "closed"))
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


def record_gemini_breaker_success(is_probe: bool = False) -> None:
    """Close the shared Gemini circuit breaker and clear any in-flight half-open probe slot."""
    with _BREAKER_LOCK:
        if (
            is_probe
            or _BREAKER_STATE.get("state") == "half_open"
            or float(_BREAKER_STATE.get("trip_until", 0.0)) > 0.0
        ):
            _BREAKER_STATE["state"] = "closed"
            _BREAKER_STATE["trip_until"] = 0.0
            _BREAKER_STATE["probe_in_flight"] = False


def release_gemini_probe_slot(
    reopen: bool = True,
    *,
    cooldown: float | None = None,
    primary_env: str | None = None,
    reason: str = "gemini probe did not complete",
) -> None:
    """Release an in-flight half-open probe slot, optionally re-opening the breaker for cooldown."""
    effective_cooldown = (
        float(cooldown)
        if cooldown is not None
        else (resolve_gemini_cooldown(primary_env) if reopen else 0.0)
    )
    reopened = False
    with _BREAKER_LOCK:
        if not _BREAKER_STATE.get("probe_in_flight"):
            return
        _BREAKER_STATE["probe_in_flight"] = False
        _BREAKER_STATE["state"] = "open"
        if reopen:
            _BREAKER_STATE["trip_until"] = time.monotonic() + effective_cooldown
            reopened = True
    if reopened:
        print(f"[flightdeck-gemini] {reason}; re-opened circuit breaker ({effective_cooldown:.0f}s)", flush=True)


def trip_gemini_circuit_breaker(
    exc: BaseException | None = None,
    *,
    source: str = "gemini",
    cooldown: float | None = None,
    primary_env: str | None = None,
) -> float:
    """Trip the shared Gemini circuit breaker for cooldown seconds and return the applied cooldown."""
    effective_cooldown = (
        float(cooldown)
        if cooldown is not None
        else resolve_gemini_cooldown(primary_env)
    )
    with _BREAKER_LOCK:
        _BREAKER_STATE["trip_until"] = time.monotonic() + effective_cooldown
        _BREAKER_STATE["state"] = "open"
        _BREAKER_STATE["probe_in_flight"] = False
    return effective_cooldown


def get_gemini_breaker_state() -> dict[str, Any]:
    """Return structured circuit-breaker telemetry for the shared Gemini breaker."""
    now = time.monotonic()
    with _BREAKER_LOCK:
        trip_until = float(_BREAKER_STATE.get("trip_until", 0.0))
        state = str(_BREAKER_STATE.get("state", "closed"))
        probing = state == "half_open" and bool(_BREAKER_STATE.get("probe_in_flight"))
    rem = max(0.0, round(trip_until - now, 1))
    return {
        "circuit_open": rem > 0.0 or probing,
        "cooldown_remaining_s": rem,
        "state": state,
        "probe_in_flight": probing,
    }
