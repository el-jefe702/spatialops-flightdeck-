#!/usr/bin/env python3
"""
Opt-in generative brand asset staging adapter and human review gate.

Uses Python stdlib ``urllib.request`` only (zero third-party SDK dependencies),
enforces fail-closed zero-egress consent for ``CLIENT-ISOLATED`` and
``it_whitelabel`` workloads, scrubs/validates prompts against parent-brand
identifiers and client PII before any network egress, stages candidates with
JSON provenance sidecars under ``<DATA_DIR>/tenants/<slug>/staging/``, and
freezes approved bytes into immutable SHA-256 tenant asset storage via
``backend.whitelabel.engine.save_tenant_asset``.
"""
from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from typing import Any

try:
    import brand_publisher
    import colab_cad_client as colab_cad_client
    import gemini_breaker
    import ollama_helpers
    from colab_cad_client import open_no_redirects, sanitize_error_text
    from doc_helpers import safe_join
    from whitelabel import engine as tb
except ImportError:  # pragma: no cover - package-style import fallback
    from backend import brand_publisher  # type: ignore[no-redef]
    from backend import colab_cad_client as colab_cad_client  # type: ignore[no-redef]
    from backend import gemini_breaker  # type: ignore[no-redef]
    from backend import ollama_helpers  # type: ignore[no-redef]
    from backend.colab_cad_client import open_no_redirects, sanitize_error_text  # type: ignore[no-redef]
    from backend.doc_helpers import safe_join  # type: ignore[no-redef]
    from backend.whitelabel import engine as tb  # type: ignore[no-redef]

DEFAULT_GEMINI_IMAGE_MODEL = "gemini-2.5-flash-image"
DEFAULT_GEMINI_IMAGE_TIMEOUT = 15.0
MAX_GEMINI_IMAGE_RESPONSE_BYTES = 10 * 1024 * 1024  # 10 MiB
MAX_PROMPT_CHARS = 1000
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_STAGING_DIR_NAME = "staging"
_CONSENT_FILENAME = "consent.json"

# Client PII detection patterns checked before any external network egress.
_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("phone", re.compile(r"(?<!\w)(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?!\w)")),
    ("matter_id", re.compile(r"\bMAT-\d{8}-\d{3,}\b", re.IGNORECASE)),
    ("ipv4", re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\.){3}(?:25[0-5]|2[0-4]\d|[01]?\d\d?)\b")),
    ("payment_card", re.compile(r"\b(?:\d[ -]*?){13,19}\b")),
)

_ALLOWED_DRAFT_MIME_TO_EXT: dict[str, str] = {
    "image/png": ".png",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
}


class CloudEgressBlockedError(PermissionError):
    """Raised fail-closed when cloud generative egress is attempted without tenant consent."""


class TenantNotPersistedError(CloudEgressBlockedError):
    """Raised fail-closed when cloud generative consent or egress is attempted for an unsaved tenant."""


class ClientIsolatedEgressBlockedError(CloudEgressBlockedError):
    """Raised fail-closed when cloud generative consent or egress is attempted for a CLIENT-ISOLATED tenant."""


class GenerativeProviderError(RuntimeError):
    """Raised when the upstream Gemini image API fails or returns an invalid response."""


def _utc_now() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_gemini_image_model(override: str | None = None) -> str:
    """Resolve and validate the Gemini image model from override or GEMINI_IMAGE_MODEL."""
    raw = str(override if override is not None else os.getenv("GEMINI_IMAGE_MODEL", DEFAULT_GEMINI_IMAGE_MODEL)).strip()
    model = raw or DEFAULT_GEMINI_IMAGE_MODEL
    if not _MODEL_NAME_RE.fullmatch(model):
        raise ValueError(f"Invalid GEMINI_IMAGE_MODEL identifier: {model!r}")
    return model


def _validate_slot(slot: Any) -> str:
    clean_slot = str(slot or "").strip().lower()
    if clean_slot not in tb.ALLOWED_ASSET_SLOTS:
        raise ValueError(
            f"Invalid asset slot {slot!r}. Allowed: {', '.join(sorted(tb.ALLOWED_ASSET_SLOTS))}."
        )
    return clean_slot


def _staging_dir(slug: str) -> str:
    clean_slug = tb.validate_tenant_slug(slug)
    return safe_join(tb._tenant_assets_dir(clean_slug), _STAGING_DIR_NAME)


def _consent_path(slug: str) -> str:
    return safe_join(_staging_dir(slug), _CONSENT_FILENAME)


def _provenance_path(slug: str, slot: str) -> str:
    clean_slot = _validate_slot(slot)
    return safe_join(_staging_dir(slug), f"{clean_slot}.provenance.json")


def _draft_file_path(slug: str, slot: str, ext: str) -> str:
    clean_slot = _validate_slot(slot)
    if ext not in (".png", ".webp", ".svg"):
        raise ValueError(f"Unsupported draft extension: {ext!r}")
    return safe_join(_staging_dir(slug), f"{clean_slot}.draft{ext}")


def _write_json_atomic(path: str, payload: dict[str, Any]) -> None:
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")
    os.replace(tmp_path, path)


def get_tenant_egress_consent(slug: str) -> dict[str, Any]:
    """Return the persisted cloud-egress consent record for a tenant (fail-closed default: False)."""
    clean_slug = tb.validate_tenant_slug(slug)
    cpath = _consent_path(clean_slug)
    default_record: dict[str, Any] = {
        "slug": clean_slug,
        "cloud_egress_consent": False,
        "updated_at": None,
        "updated_by": None,
    }
    if not os.path.isfile(cpath):
        return default_record
    try:
        with open(cpath, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return default_record
        return {
            "slug": clean_slug,
            "cloud_egress_consent": data.get("cloud_egress_consent") is True,
            "updated_at": data.get("updated_at"),
            "updated_by": data.get("updated_by"),
        }
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[generative-assets] failed reading consent record for {clean_slug}: {exc}", flush=True)
        return default_record


def set_tenant_egress_consent(
    slug: str,
    enabled: bool,
    *,
    updated_by: str = "operator",
) -> dict[str, Any]:
    """Persist explicit tenant cloud-egress consent under <DATA_DIR>/tenants/<slug>/staging/consent.json."""
    clean_slug = tb.validate_tenant_slug(slug)
    if bool(enabled):
        persisted, isolated = tb.resolve_persisted_tenant_isolation_state(clean_slug)
        if not persisted:
            raise TenantNotPersistedError(
                f"Save tenant '{clean_slug}' in Step 1 before enabling cloud generative egress consent."
            )
        if isolated:
            raise ClientIsolatedEgressBlockedError(
                f"Cloud generative egress consent cannot be enabled for CLIENT-ISOLATED tenant '{clean_slug}'. "
                "CLIENT-ISOLATED tenants are locked to zero external cloud egress."
            )
    actor = str(updated_by or "operator").strip()[:120] or "operator"
    record: dict[str, Any] = {
        "slug": clean_slug,
        "cloud_egress_consent": bool(enabled),
        "updated_at": _utc_now(),
        "updated_by": actor,
    }
    with brand_publisher.tenant_lock(clean_slug):
        _write_json_atomic(_consent_path(clean_slug), record)
    return record


def enforce_cloud_egress_consent(
    slug: str,
    *,
    classification: str = "CLIENT-ISOLATED",
    entity: str = "it_whitelabel",
) -> dict[str, Any]:
    """Fail-closed gate blocking cloud Gemini generation unless tenant explicitly opted in."""
    clean_slug = tb.validate_tenant_slug(slug)
    persisted, isolated = tb.resolve_persisted_tenant_isolation_state(clean_slug)
    if not persisted:
        raise TenantNotPersistedError(
            f"Save tenant '{clean_slug}' in Step 1 before generating cloud brand asset drafts."
        )
    if isolated:
        raise ClientIsolatedEgressBlockedError(
            f"Cloud generative egress is blocked for CLIENT-ISOLATED tenant '{clean_slug}'. "
            "CLIENT-ISOLATED tenants are locked to zero external cloud egress."
        )
    consent = get_tenant_egress_consent(clean_slug)
    if consent.get("cloud_egress_consent") is not True:
        cls_label = str(classification or "CLIENT-ISOLATED").strip().upper() or "CLIENT-ISOLATED"
        ent_label = str(entity or "it_whitelabel").strip() or "it_whitelabel"
        raise CloudEgressBlockedError(
            f"Cloud generative egress is blocked by default for tenant '{clean_slug}' "
            f"(classification={cls_label}, entity={ent_label}). "
            "Record explicit tenant cloud-egress consent before generating drafts."
        )
    return consent


def detect_pii(text: str) -> list[str]:
    """Return sorted PII category names detected in text."""
    found: list[str] = []
    source = str(text or "")
    for label, pattern in _PII_PATTERNS:
        if pattern.search(source):
            found.append(label)
    return sorted(found)


def strip_pii(text: str) -> str:
    """Redact client PII tokens from text as defense-in-depth."""
    cleaned = str(text or "")
    for _label, pattern in _PII_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def scrub_generation_prompt(
    prompt: str,
    *,
    slot: str = "mark",
    brand_name: str = "",
) -> str:
    """Validate and scrub a generative asset prompt before any external network egress.

    Rejects parent-brand identifiers via ``engine.assert_no_parent_brands``
    (``_PARENT_BRAND_LEAK_RE``) and fails validation when client PII is present.
    """
    clean_slot = _validate_slot(slot)
    raw = str(prompt or "").strip()
    if not raw:
        raise ValueError("Generation prompt is required.")
    if len(raw) > MAX_PROMPT_CHARS:
        raise ValueError(f"Generation prompt exceeds maximum length of {MAX_PROMPT_CHARS} characters.")

    # Reject parent-brand identifiers using canonical whitelabel regex/helper.
    if tb._PARENT_BRAND_LEAK_RE.search(raw):
        tb.assert_no_parent_brands(raw, "prompt")
    tb.assert_no_parent_brands(raw, "prompt")

    if brand_name:
        tb.assert_no_parent_brands(brand_name, "brand_name")

    pii_hits = detect_pii(raw)
    if pii_hits:
        raise ValueError(
            f"Prompt contains restricted client PII ({', '.join(pii_hits)}) "
            "and cannot be sent to external generative APIs."
        )

    scrubbed = strip_pii(raw)
    if not scrubbed:
        raise ValueError("Generation prompt is empty after scrubbing.")
    return f"Minimalist white-label {clean_slot} graphic, clean vector-inspired dark engineering style: {scrubbed}"


def _extract_image_from_gemini_response(resp_payload: dict[str, Any]) -> tuple[bytes, str]:
    """Extract (raw_bytes, mime_type) from a Gemini :generateContent JSON response."""
    candidates = resp_payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise GenerativeProviderError("Gemini response contained no candidates.")

    first: dict[str, Any] = candidates[0] if isinstance(candidates[0], dict) else {}
    raw_content = first.get("content")
    content: dict[str, Any] = raw_content if isinstance(raw_content, dict) else {}
    raw_parts = content.get("parts")
    parts: list[Any] = raw_parts if isinstance(raw_parts, list) else []

    for part in parts:
        if not isinstance(part, dict):
            continue
        inline = part.get("inlineData") or part.get("inline_data")
        if isinstance(inline, dict):
            mime = str(inline.get("mimeType") or inline.get("mime_type") or "").split(";", 1)[0].strip().lower()
            b64_data = str(inline.get("data") or "").strip()
            if mime in _ALLOWED_DRAFT_MIME_TO_EXT and b64_data:
                try:
                    raw = base64.b64decode(b64_data, validate=True)
                except (binascii.Error, ValueError) as exc:
                    raise GenerativeProviderError("Gemini returned invalid base64 image data.") from exc
                return raw, mime

        text_val = part.get("text")
        if isinstance(text_val, str) and "<svg" in text_val.lower():
            start = text_val.lower().find("<svg")
            end = text_val.lower().rfind("</svg>")
            if start != -1 and end != -1 and end > start:
                svg_fragment = text_val[start : end + len("</svg>")]
                return svg_fragment.encode("utf-8"), "image/svg+xml"

    raise GenerativeProviderError("Gemini response did not include a supported image (PNG, WebP, or SVG).")


def _read_bounded_image_response(resp: Any, max_bytes: int) -> bytes:
    """Read an upstream Gemini image HTTP response body with a hard byte cap."""
    try:
        raw = resp.read(max_bytes + 1)
    except TypeError:
        raw = resp.read()
    if not isinstance(raw, (bytes, bytearray)):
        raw = str(raw).encode("utf-8")
    if len(raw) > max_bytes:
        raise GenerativeProviderError(f"Gemini image response exceeded {max_bytes} byte limit.")
    return bytes(raw)


def _call_gemini_image_api(
    scrubbed_prompt: str,
    *,
    model: str,
    api_key: str,
    timeout: float = DEFAULT_GEMINI_IMAGE_TIMEOUT,
) -> tuple[bytes, str]:
    """Invoke Gemini :generateContent over stdlib urllib.request with x-goog-api-key."""
    allowed, is_probe = gemini_breaker.acquire_gemini_breaker_slot()
    if not allowed:
        raise GenerativeProviderError("Gemini circuit breaker open (cooldown active).")

    succeeded = False
    tripped = False
    try:
        effective_timeout = ollama_helpers.clamp_timeout_value(
            timeout,
            DEFAULT_GEMINI_IMAGE_TIMEOUT,
            min_value=0.5,
            max_value=DEFAULT_GEMINI_IMAGE_TIMEOUT,
        )
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload = {
            "contents": [{"role": "user", "parts": [{"text": scrubbed_prompt}]}],
            "generationConfig": {
                "responseModalities": ["IMAGE", "TEXT"],
            },
        }
        body_bytes = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
            method="POST",
        )
        try:
            with open_no_redirects(req, timeout=effective_timeout) as resp:
                raw_bytes = _read_bounded_image_response(resp, MAX_GEMINI_IMAGE_RESPONSE_BYTES)
                raw_text = raw_bytes.decode("utf-8", errors="replace")
        except GenerativeProviderError:
            raise
        except urllib.error.HTTPError as exc:
            if gemini_breaker.is_transient_gemini_error(exc):
                gemini_breaker.trip_gemini_circuit_breaker(
                    exc,
                    source="asset_generator gemini",
                    primary_env="GEMINI_CAD_CIRCUIT_COOLDOWN",
                )
                tripped = True
            err_body = ""
            try:
                try:
                    err_raw = exc.read(1024)
                except TypeError:
                    err_raw = exc.read()
                err_body = err_raw.decode("utf-8", errors="replace")[:300]
            except OSError:
                err_body = ""
            safe_msg = sanitize_error_text(f"HTTP {exc.code}: {err_body or exc.reason}", secrets=[api_key])
            raise GenerativeProviderError(f"Gemini image generation failed ({safe_msg}).") from None
        except Exception as exc:
            if gemini_breaker.is_transient_gemini_error(exc):
                gemini_breaker.trip_gemini_circuit_breaker(
                    exc,
                    source="asset_generator gemini",
                    primary_env="GEMINI_CAD_CIRCUIT_COOLDOWN",
                )
                tripped = True
            safe_msg = sanitize_error_text(exc, secrets=[api_key])
            raise GenerativeProviderError(f"Gemini image generation unreachable ({safe_msg}).") from None

        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            safe_msg = sanitize_error_text(exc, secrets=[api_key])
            raise GenerativeProviderError(f"Gemini returned invalid JSON ({safe_msg}).") from None

        if not isinstance(parsed, dict):
            raise GenerativeProviderError("Gemini returned non-object JSON payload.")

        image_bytes, mime_type = _extract_image_from_gemini_response(parsed)
        gemini_breaker.record_gemini_breaker_success(is_probe)
        succeeded = True
        return image_bytes, mime_type
    finally:
        if is_probe and not succeeded and not tripped:
            gemini_breaker.release_gemini_probe_slot(
                reopen=True,
                primary_env="GEMINI_CAD_CIRCUIT_COOLDOWN",
                reason="asset_generator gemini probe did not complete",
            )


def generate_staged_draft(
    slug: str,
    slot: str,
    prompt: str,
    *,
    classification: str = "CLIENT-ISOLATED",
    entity: str = "it_whitelabel",
    brand_name: str = "",
    model_override: str | None = None,
    timeout: float = DEFAULT_GEMINI_IMAGE_TIMEOUT,
) -> dict[str, Any]:
    """Generate a candidate asset draft into tenant staging with a provenance sidecar.

    Never alters ``brand.json`` or live ``assets/`` slots.
    """
    clean_slug = tb.validate_tenant_slug(slug)
    clean_slot = _validate_slot(slot)

    # 1. Fail-closed zero-egress consent check (before any validation or network call).
    enforce_cloud_egress_consent(
        clean_slug,
        classification=classification,
        entity=entity,
    )

    # 2. Scrub and validate prompt before any outbound HTTP call.
    scrubbed_prompt = scrub_generation_prompt(prompt, slot=clean_slot, brand_name=brand_name)
    model = resolve_gemini_image_model(model_override)

    # 3. Require Gemini API key before outbound HTTP call.
    api_key = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
    if not api_key:
        raise GenerativeProviderError("GEMINI_API_KEY is not configured on the server.")

    # 4. Call Gemini :generateContent via stdlib urllib.request.
    raw_bytes, mime_type = _call_gemini_image_api(
        scrubbed_prompt,
        model=model,
        api_key=api_key,
        timeout=timeout,
    )

    # 5. Pre-validate size, magic bytes, and SVG sanitization before staging.
    ext_hint = _ALLOWED_DRAFT_MIME_TO_EXT.get(mime_type, "")
    ext, canonical_ctype, clean_bytes = tb.validate_uploaded_asset(
        clean_slot,
        f"{clean_slot}{ext_hint}",
        mime_type,
        raw_bytes,
    )

    # 6. Write candidate file and provenance sidecar ONLY to tenant staging folder.
    prompt_hash = hashlib.sha256(scrubbed_prompt.encode("utf-8")).hexdigest()
    asset_sha256 = hashlib.sha256(clean_bytes).hexdigest()
    now_iso = _utc_now()

    provenance: dict[str, Any] = {
        "slug": clean_slug,
        "slot": clean_slot,
        "provider": "gemini",
        "model": model,
        "prompt_hash": prompt_hash,
        "filename": f"{clean_slot}.draft{ext}",
        "content_type": canonical_ctype,
        "bytes": len(clean_bytes),
        "sha256": asset_sha256,
        "created_at": now_iso,
        "status": "staged",
        "approved_by": None,
        "approved_at": None,
        "preview_url": f"/api/tenants/{clean_slug}/generative/drafts/{clean_slot}/preview",
    }
    with brand_publisher.tenant_lock(clean_slug):
        sdir = _staging_dir(clean_slug)
        os.makedirs(sdir, exist_ok=True)
        for old_ext in (".svg", ".png", ".webp"):
            old_path = _draft_file_path(clean_slug, clean_slot, old_ext)
            if os.path.isfile(old_path):
                os.remove(old_path)

        draft_path = _draft_file_path(clean_slug, clean_slot, ext)
        tmp_draft = draft_path + ".tmp"
        with open(tmp_draft, "wb") as fh:
            fh.write(clean_bytes)
        os.replace(tmp_draft, draft_path)
        _write_json_atomic(_provenance_path(clean_slug, clean_slot), provenance)
    return provenance


def _load_provenance(slug: str, slot: str) -> dict[str, Any] | None:
    ppath = _provenance_path(slug, slot)
    if not os.path.isfile(ppath):
        return None
    try:
        with open(ppath, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError) as exc:
        print(f"[generative-assets] failed reading provenance for {slug}/{slot}: {exc}", flush=True)
        return None


def get_staging_status(slug: str) -> dict[str, Any]:
    """Return consent state, configured model, and staged/approved provenance records for a tenant."""
    clean_slug = tb.validate_tenant_slug(slug)
    persisted, isolated = tb.resolve_persisted_tenant_isolation_state(clean_slug)
    isolation_mode = "UNSAVED" if not persisted else ("CLIENT-ISOLATED" if isolated else "STANDARD")
    blocked = (not persisted) or isolated
    consent = get_tenant_egress_consent(clean_slug)
    if blocked:
        consent = {
            **consent,
            "cloud_egress_consent": False,
        }
    drafts: dict[str, dict[str, Any]] = {}
    for slot in sorted(tb.ALLOWED_ASSET_SLOTS):
        prov = _load_provenance(clean_slug, slot)
        if prov is not None:
            drafts[slot] = prov

    try:
        model = resolve_gemini_image_model()
    except ValueError:
        model = DEFAULT_GEMINI_IMAGE_MODEL

    return {
        "slug": clean_slug,
        "persisted": persisted,
        "isolated": isolated,
        "isolation_mode": isolation_mode,
        "cloud_egress_consent": False if blocked else consent["cloud_egress_consent"],
        "consent": consent,
        "model": model,
        "drafts": drafts,
    }


def resolve_staged_draft(slug: str, slot: str) -> tuple[bytes, str, str]:
    """Resolve a staged draft's bytes, content_type, and filename for preview."""
    clean_slug = tb.validate_tenant_slug(slug)
    clean_slot = _validate_slot(slot)
    for ext, ctype in ((".svg", "image/svg+xml"), (".png", "image/png"), (".webp", "image/webp")):
        cand = _draft_file_path(clean_slug, clean_slot, ext)
        if os.path.isfile(cand):
            with open(cand, "rb") as fh:
                return fh.read(), ctype, f"{clean_slug}-{clean_slot}-draft{ext}"
    raise LookupError(f"No staged draft found for tenant '{clean_slug}', slot '{clean_slot}'.")


def approve_and_freeze_draft(
    slug: str,
    slot: str,
    *,
    approved_by: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate a staged draft, persist immutable SHA-256 bytes via save_tenant_asset, and update provenance."""
    clean_slug = tb.validate_tenant_slug(slug)
    clean_slot = _validate_slot(slot)
    actor = str(approved_by or "").strip()[:120]
    if not actor:
        raise ValueError("approved_by operator identifier is required to approve a generative draft.")

    with brand_publisher.tenant_lock(clean_slug):
        raw_bytes, content_type, filename = resolve_staged_draft(clean_slug, clean_slot)

        # Validate & sanitize through engine checks and persist immutable SHA-256 bytes.
        asset_meta = tb.save_tenant_asset(
            clean_slug,
            clean_slot,
            filename,
            content_type,
            raw_bytes,
        )

        existing_prov = _load_provenance(clean_slug, clean_slot) or {
            "slug": clean_slug,
            "slot": clean_slot,
            "provider": "gemini",
            "model": resolve_gemini_image_model(),
            "prompt_hash": "",
            "created_at": _utc_now(),
        }
        now_iso = _utc_now()
        updated_prov = dict(existing_prov)
        updated_prov.update({
            "filename": asset_meta["filename"],
            "content_type": asset_meta["content_type"],
            "bytes": asset_meta["bytes"],
            "sha256": asset_meta["sha256"],
            "status": "approved",
            "approved_by": actor,
            "approved_at": now_iso,
            "frozen_asset_url": asset_meta["url"],
        })
        _write_json_atomic(_provenance_path(clean_slug, clean_slot), updated_prov)

        # Remove temporary draft file now that immutable asset bytes are frozen in assets/.
        for ext in (".svg", ".png", ".webp"):
            cand = _draft_file_path(clean_slug, clean_slot, ext)
            if os.path.isfile(cand):
                os.remove(cand)

    return asset_meta, updated_prov


def reject_staged_draft(slug: str, slot: str) -> dict[str, Any]:
    """Delete staged draft bytes and provenance sidecar without touching live assets or brand.json."""
    clean_slug = tb.validate_tenant_slug(slug)
    clean_slot = _validate_slot(slot)
    removed = False

    with brand_publisher.tenant_lock(clean_slug):
        for ext in (".svg", ".png", ".webp"):
            cand = _draft_file_path(clean_slug, clean_slot, ext)
            if os.path.isfile(cand):
                os.remove(cand)
                removed = True

        ppath = _provenance_path(clean_slug, clean_slot)
        if os.path.isfile(ppath):
            os.remove(ppath)
            removed = True

    if not removed:
        raise LookupError(f"No staged draft found to reject for tenant '{clean_slug}', slot '{clean_slot}'.")

    return {
        "slug": clean_slug,
        "slot": clean_slot,
        "rejected": True,
    }
