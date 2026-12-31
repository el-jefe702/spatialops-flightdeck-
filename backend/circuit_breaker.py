"""Shared stdlib-only circuit breaker and cooldown primitives for backend AI clients.

Provides:
  - Dual-import ``sys.modules`` alias resolution (``backend.<name>`` <-> ``<name>``)
    so dual module imports share a single lock and state instance.
  - ``HalfOpenCircuitBreaker``: thread-safe three-state single-flight half-open
    circuit breaker (``closed``, ``open``, ``half_open`` + ``probe_in_flight``).
  - ``CooldownTracker``: thread-safe keyed cooldown timestamp tracker without
    half-open probing.

This module intentionally uses Python standard library modules only and imports
no other ``backend`` modules so it remains a circular-import-free leaf module.
"""
from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable, Iterable
from types import ModuleType
from typing import Any, TypeVar

T = TypeVar("T")


def get_dual_import_module(module_name: str) -> ModuleType | None:
    """Return the already-loaded sibling module alias in ``sys.modules``, if any.

    Maps ``backend.<name>`` <-> ``<name>`` so dual imports can share locks and state.
    """
    if module_name.startswith("backend."):
        sibling = module_name[len("backend.") :]
    else:
        sibling = f"backend.{module_name}"
    return sys.modules.get(sibling)


def resolve_shared_attr(
    module_name: str,
    attr_name: str,
    factory: Callable[[], T],
) -> T:
    """Reuse ``attr_name`` from a dual-import sibling module if present, else call ``factory()``."""
    other_mod = get_dual_import_module(module_name)
    if other_mod is not None:
        existing = getattr(other_mod, attr_name, None)
        if existing is not None:
            return existing
    return factory()


class HalfOpenCircuitBreaker:
    """Thread-safe three-state single-flight half-open circuit breaker."""

    def __init__(
        self,
        *,
        lock: threading.Lock | None = None,
        state: dict[str, Any] | None = None,
        extra_defaults: dict[str, Any] | None = None,
        clock: Callable[[], float] | None = None,
        log_prefix: str = "[flightdeck-api]",
    ) -> None:
        self.lock: threading.Lock = lock if lock is not None else threading.Lock()
        self.state: dict[str, Any] = state if state is not None else {}
        self._clock: Callable[[], float] = clock if clock is not None else time.monotonic
        self._log_prefix: str = log_prefix

        if extra_defaults:
            for key, value in extra_defaults.items():
                self.state.setdefault(key, value)
        self.state.setdefault("trip_until", 0.0)
        self.state.setdefault("state", "closed")
        self.state.setdefault("probe_in_flight", False)

    def reset(self, *, extra_values: dict[str, Any] | None = None) -> None:
        """Reset breaker to closed state and optionally reset caller-specific state keys."""
        with self.lock:
            if extra_values:
                for key, value in extra_values.items():
                    self.state[key] = value
            self.state["trip_until"] = 0.0
            self.state["state"] = "closed"
            self.state["probe_in_flight"] = False

    def is_open(self, *, now: float | None = None) -> bool:
        """Return True while the breaker is in cooldown or a half-open probe is in flight."""
        ts = self._clock() if now is None else float(now)
        with self.lock:
            trip_until = float(self.state.get("trip_until", 0.0))
            if ts < trip_until:
                return True
            if self.state.get("state") == "half_open" and self.state.get("probe_in_flight"):
                return True
            return False

    def acquire_slot(self, *, now: float | None = None) -> tuple[bool, bool]:
        """Acquire permission to invoke the protected upstream.

        Returns ``(allowed, is_probe)``:
          - ``(True, False)``: breaker is closed; proceed normally.
          - ``(True, True)``: cooldown expired; caller acquired the single-flight half-open probe.
          - ``(False, False)``: breaker is open or another half-open probe is already in flight.
        """
        ts = self._clock() if now is None else float(now)
        with self.lock:
            trip_until = float(self.state.get("trip_until", 0.0))
            state = str(self.state.get("state", "closed"))
            if ts < trip_until:
                self.state["state"] = "open"
                return False, False
            if state == "half_open":
                if self.state.get("probe_in_flight"):
                    return False, False
                self.state["probe_in_flight"] = True
                return True, True
            if state == "open" or trip_until > 0.0:
                self.state["state"] = "half_open"
                self.state["probe_in_flight"] = True
                return True, True
            return True, False

    def record_success(self, is_probe: bool = False) -> None:
        """Close the circuit breaker and clear any in-flight half-open probe slot."""
        with self.lock:
            if (
                is_probe
                or self.state.get("state") == "half_open"
                or float(self.state.get("trip_until", 0.0)) > 0.0
            ):
                self.state["state"] = "closed"
                self.state["trip_until"] = 0.0
                self.state["probe_in_flight"] = False

    def release_probe_slot(
        self,
        *,
        reopen: bool = True,
        cooldown: float = 15.0,
        reason: str = "probe did not complete",
        now: float | None = None,
        log_prefix: str | None = None,
    ) -> bool:
        """Release an in-flight half-open probe slot, optionally re-opening for cooldown.

        Returns True if the breaker was re-opened, False otherwise.
        """
        effective_cooldown = float(cooldown) if reopen else 0.0
        reopened = False
        with self.lock:
            if not self.state.get("probe_in_flight"):
                return False
            self.state["probe_in_flight"] = False
            self.state["state"] = "open"
            if reopen:
                ts = self._clock() if now is None else float(now)
                self.state["trip_until"] = ts + effective_cooldown
                reopened = True
        if reopened:
            prefix = self._log_prefix if log_prefix is None else log_prefix
            if prefix:
                print(
                    f"{prefix} {reason}; re-opened circuit breaker ({effective_cooldown:.0f}s)",
                    flush=True,
                )
        return reopened

    def trip(
        self,
        cooldown: float,
        *,
        exc: BaseException | None = None,
        source: str = "breaker",
        now: float | None = None,
        log_prefix: str | None = None,
    ) -> float:
        """Trip the circuit breaker for ``cooldown`` seconds and return the applied duration."""
        duration = float(cooldown)
        ts = self._clock() if now is None else float(now)
        with self.lock:
            self.state["trip_until"] = ts + duration
            self.state["state"] = "open"
            self.state["probe_in_flight"] = False
        prefix = self._log_prefix if log_prefix is None else log_prefix
        if prefix:
            if exc is not None:
                print(
                    f"{prefix} {source} tripped circuit breaker ({duration:.0f}s): {exc}",
                    flush=True,
                )
            else:
                print(
                    f"{prefix} {source} tripped circuit breaker ({duration:.0f}s)",
                    flush=True,
                )
        return duration

    def get_state(self, *, now: float | None = None) -> dict[str, Any]:
        """Return structured circuit-breaker telemetry snapshot."""
        ts = self._clock() if now is None else float(now)
        with self.lock:
            trip_until = float(self.state.get("trip_until") or 0.0)
            state = str(self.state.get("state") or "closed")
            probe_in_flight = bool(self.state.get("probe_in_flight", False))
        remaining = max(0.0, round(trip_until - ts, 1))
        probing = state == "half_open" and probe_in_flight
        return {
            "circuit_open": remaining > 0.0 or probing,
            "state": state,
            "cooldown_remaining_s": remaining,
            "probe_in_flight": probing,
        }


class CooldownTracker:
    """Thread-safe keyed cooldown timestamp tracker without half-open probing."""

    def __init__(
        self,
        initial_keys: Iterable[str] = (),
        *,
        lock: threading.Lock | None = None,
        cooldowns: dict[str, float] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.lock: threading.Lock = lock if lock is not None else threading.Lock()
        self.cooldowns: dict[str, float] = cooldowns if cooldowns is not None else {}
        self._clock: Callable[[], float] = clock if clock is not None else time.monotonic
        for key in initial_keys:
            self.cooldowns.setdefault(key, 0.0)

    def is_cooling_down(self, key: str, *, now: float | None = None) -> bool:
        """Return True if ``key`` has an active cooldown timestamp in the future."""
        ts = self._clock() if now is None else float(now)
        with self.lock:
            return ts < float(self.cooldowns.get(key, 0.0))

    def trip(self, key: str, cooldown: float, *, now: float | None = None) -> float:
        """Record a cooldown for ``key`` lasting ``cooldown`` seconds."""
        duration = float(cooldown)
        ts = self._clock() if now is None else float(now)
        with self.lock:
            self.cooldowns[key] = ts + duration
        return duration

    def clear(self, key: str) -> None:
        """Clear any active cooldown for ``key``."""
        with self.lock:
            self.cooldowns[key] = 0.0

    def reset(self, keys: Iterable[str] | None = None) -> None:
        """Reset all tracked keys (or the specified subset) to ``0.0``."""
        with self.lock:
            target_keys = list(self.cooldowns.keys()) if keys is None else list(keys)
            for key in target_keys:
                self.cooldowns[key] = 0.0
