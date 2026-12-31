"""Shared thread-safe circuit breaker for all backend Gemini API callers.

Uses Python standard library modules only and delegates half-open state
management and dual-import sharing (``gemini_breaker`` and
``backend.gemini_breaker``) to ``backend/circuit_breaker.py`` following the
established ``backend/ollama_helpers.py`` pattern.
"""
from __future__ import annotations

import http.client
import math
import os
import threading
import time
import urllib.error
from typing import Any

try:
    from backend import circuit_breaker
except ImportError:
    import circuit_breaker  # type: ignore[no-redef]

DEFAULT_GEMINI_COOLDOWN = 15.0

_BREAKER: circuit_breaker.HalfOpenCircuitBreaker = circuit_breaker.resolve_shared_attr(
    __name__,
    "_BREAKER",
    lambda: circuit_breaker.HalfOpenCircuitBreaker(log_prefix="[flightdeck-gemini]"),
)
_BREAKER_LOCK: threading.Lock = _BREAKER.lock
_BREAKER_STATE: dict[str, Any] = _BREAKER.state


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
    _BREAKER.reset()


def is_gemini_circuit_open() -> bool:
    """Return True while the shared Gemini circuit breaker is open or a half-open probe is in flight."""
    return _BREAKER.is_open(now=time.monotonic())


def acquire_gemini_breaker_slot() -> tuple[bool, bool]:
    """Acquire permission to call Gemini under the shared circuit breaker.

    Returns (allowed, is_probe):
      - (True, False): breaker is closed; proceed normally.
      - (True, True): cooldown expired; caller acquired the single-flight half-open probe slot.
      - (False, False): breaker is open or another half-open probe is already in flight.
    """
    return _BREAKER.acquire_slot(now=time.monotonic())


def record_gemini_breaker_success(is_probe: bool = False) -> None:
    """Close the shared Gemini circuit breaker and clear any in-flight half-open probe slot."""
    _BREAKER.record_success(is_probe)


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
    _BREAKER.release_probe_slot(
        reopen=reopen,
        cooldown=effective_cooldown,
        reason=reason,
        now=time.monotonic(),
    )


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
    return _BREAKER.trip(
        effective_cooldown,
        exc=exc,
        source=source,
        now=time.monotonic(),
        log_prefix="",
    )


def get_gemini_breaker_state() -> dict[str, Any]:
    """Return structured circuit-breaker telemetry for the shared Gemini breaker."""
    return _BREAKER.get_state(now=time.monotonic())
