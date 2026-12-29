"""Shared matter-scoped quality and Stage 05 bundle integrity verification helpers."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from typing import Any

try:
    import doc_helpers
    import typst_runner
except ImportError:  # pragma: no cover - package-style import fallback
    from backend import doc_helpers  # type: ignore[no-redef]
    from backend import typst_runner  # type: ignore[no-redef]

CAD_TEMPLATE_MISMATCH_MARKER = "Parametric Enclosure / Mounting Plate"
CAD_NON_BOX_KEYWORDS: tuple[str, ...] = (
    "mustang",
    "balsa",
    "aircraft",
    "glider",
    "flyer",
    "tree",
    "jewelry",
    "p35",
    "p-35",
)

_LESSON_FILENAME_RE = re.compile(r"^(?:.*_)?Lessons_.*\.md$", re.IGNORECASE)
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


class BundleIntegrityError(Exception):
    """Structured fail-closed error raised when Stage 05 bundle verification fails."""

    def __init__(
        self,
        error_code: str,
        detail: str,
        *,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.error_code = error_code
        self.detail = detail
        self.extra: dict[str, Any] = dict(extra or {})


def detect_failed_hard_lesson(text: str) -> bool:
    """Return True if a post-mortem lesson document contains a FAILED_HARD marker."""
    return "FAILED_HARD" in text


def detect_cad_template_mismatch(scad_text: str) -> bool:
    """Return True if a SCAD file uses the generic enclosure fallback for a non-box project."""
    if CAD_TEMPLATE_MISMATCH_MARKER not in scad_text:
        return False
    lower_ctx = scad_text.lower()
    return any(keyword in lower_ctx for keyword in CAD_NON_BOX_KEYWORDS)


def _read_matter_lesson_file(matter_id: str, tenant_id: str) -> tuple[str, str] | None:
    """Read the tenant- and matter-scoped post-mortem lesson file if it exists."""
    mid = doc_helpers.validate_matter_id(matter_id)
    key = doc_helpers.lesson_object_key(mid, tenant_id=tenant_id)
    if doc_helpers.is_s3_enabled():
        raw = doc_helpers.get_key_bytes(key)
        if raw is None:
            return None
        return key, raw.decode("utf-8", errors="replace")

    ldir = doc_helpers.lessons_dir(tenant_id, create=False)
    lesson_name = f"Lessons_{doc_helpers.safe_slug(mid)}.md"
    try:
        target_path = doc_helpers.safe_join(ldir, lesson_name)
        doc_helpers.ensure_within_data_dir(target_path, base_dir=doc_helpers.tenant_dir(tenant_id, create=False))
    except ValueError as exc:
        print(
            f"[flightdeck-quality] Invalid lesson path for {tenant_id}/{mid}: {type(exc).__name__}: {exc}",
            file=sys.stderr,
            flush=True,
        )
        return None
    if not os.path.isfile(target_path):
        return None
    try:
        with open(target_path, "r", encoding="utf-8", errors="replace") as fh:
            return f"lessons/{lesson_name}", fh.read()
    except OSError as exc:
        print(
            f"[flightdeck-quality] Failed to read lesson {target_path}: {type(exc).__name__}: {exc}",
            file=sys.stderr,
            flush=True,
        )
        raise BundleIntegrityError(
            "quality_gate_failed",
            f"Unreadable lesson file {lesson_name}: {exc}",
            extra={"file": lesson_name},
        ) from exc


def audit_matter_quality(
    matter_id: str,
    *,
    tenant_id: str,
    flat_data_by_name: dict[str, bytes] | None = None,
) -> list[dict[str, str]]:
    """Run tenant- and matter-scoped FAILED_HARD_LESSON and CAD_TEMPLATE_MISMATCH checks."""
    mid = doc_helpers.validate_matter_id(matter_id)
    flares: list[dict[str, str]] = []
    seen_lesson_files: set[str] = set()

    lesson_entry = _read_matter_lesson_file(mid, tenant_id)
    if lesson_entry is not None:
        lesson_path, lesson_text = lesson_entry
        seen_lesson_files.add(os.path.basename(lesson_path))
        if detect_failed_hard_lesson(lesson_text):
            flares.append(
                {
                    "kind": "FAILED_HARD_LESSON",
                    "file": lesson_path,
                    "msg": (
                        f"{os.path.basename(lesson_path)} flagged FAILED_HARD — "
                        "review post-mortem before releasing matter"
                    ),
                }
            )

    if flat_data_by_name is None:
        flat_data_by_name = {}
        for item in doc_helpers.list_matter_objects(mid, tenant_id=tenant_id):
            fname = str(item.get("name") or "")
            if not fname or doc_helpers.is_blocked_db_file(fname):
                continue
            if _LESSON_FILENAME_RE.match(fname) or fname.lower().endswith(".scad"):
                raw = doc_helpers.get_matter_bytes(mid, fname, tenant_id=tenant_id)
                if raw is not None:
                    flat_data_by_name[fname] = raw

    for fname in sorted(flat_data_by_name.keys()):
        raw = flat_data_by_name[fname]
        if _LESSON_FILENAME_RE.match(fname) and fname not in seen_lesson_files:
            lesson_text = raw.decode("utf-8", errors="replace")
            if detect_failed_hard_lesson(lesson_text):
                flares.append(
                    {
                        "kind": "FAILED_HARD_LESSON",
                        "file": fname,
                        "msg": (
                            f"{fname} flagged FAILED_HARD — "
                            "review post-mortem before releasing matter"
                        ),
                    }
                )
        if fname.lower().endswith(".scad"):
            scad_text = raw.decode("utf-8", errors="replace")
            if detect_cad_template_mismatch(scad_text):
                flares.append(
                    {
                        "kind": "CAD_TEMPLATE_MISMATCH",
                        "file": fname,
                        "msg": (
                            f"{mid} used generic enclosure box fallback for non-box project "
                            f"in {fname} — replace parametric CAD before release"
                        ),
                    }
                )

    return flares


def verify_flat_deliverables(
    matter_id: str,
    tenant_id: str,
    flat_objects: list[dict[str, Any]],
    *,
    verified_pdf_by_name: dict[str, dict[str, Any]] | None = None,
) -> tuple[
    list[tuple[str, str, bytes, str]],
    dict[str, tuple[bytes, str]],
    dict[str, tuple[bytes, str]],
]:
    """Read and hash every non-blocked flat object, failing closed on read errors or None.

    When ``verified_pdf_by_name`` is provided (from ``stage_guards.check_route_artifact_preconditions``),
    verified PDF bytes and digests are reused directly without issuing a second storage read, and
    any PDF absent from ``verified_pdf_by_name`` fails closed with ``PDF_INTEGRITY_FAILED``.
    """
    mid = doc_helpers.validate_matter_id(matter_id)
    records: list[tuple[str, str, bytes, str]] = []
    by_name: dict[str, tuple[bytes, str]] = {}
    by_arc: dict[str, tuple[bytes, str]] = {}

    for item in flat_objects:
        fname = str(item.get("name") or "")
        if not fname or doc_helpers.is_blocked_db_file(fname):
            continue
        if verified_pdf_by_name is not None and fname.lower().endswith(".pdf"):
            pdf_rec = verified_pdf_by_name.get(fname)
            if pdf_rec is None:
                raise BundleIntegrityError(
                    "PDF_INTEGRITY_FAILED",
                    f"Unverified PDF detected during bundling: {fname}",
                    extra={
                        "pdf_file": fname,
                        "sidecar": None,
                        "blocking_gate": {
                            "stage": "05",
                            "verdict": "PDF_INTEGRITY_FAILED",
                            "required": "valid .meta.json sidecar with matching SHA-256 and metadata",
                            "pdf_file": fname,
                        },
                    },
                )
            data = pdf_rec["data"]
            sha256 = str(pdf_rec["pdf_sha256"])
        else:
            try:
                data = doc_helpers.get_matter_bytes(mid, fname, tenant_id=tenant_id)
            except Exception as exc:
                print(
                    f"[flightdeck-stage05] Failed reading flat deliverable {tenant_id}/{mid}/{fname}: "
                    f"{type(exc).__name__}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )
                raise BundleIntegrityError(
                    "bundle_integrity_error",
                    f"Failed to read flat deliverable {fname}: {exc}",
                    extra={"file": fname},
                ) from exc
            if data is None:
                raise BundleIntegrityError(
                    "bundle_integrity_error",
                    f"Missing or unreadable flat deliverable: {fname}",
                    extra={"file": fname},
                )
            sha256 = hashlib.sha256(data).hexdigest()
        arc = fname if item.get("scope") == "root" else f"deliverables/{fname}"
        records.append((arc, fname, data, sha256))
        by_name[fname] = (data, sha256)
        by_arc[arc] = (data, sha256)

    return records, by_name, by_arc


def _resolve_sidecar_target_pdf(sidecar_name: str, meta: dict[str, Any]) -> str:
    """Resolve and validate the target PDF filename referenced by a .meta.json sidecar."""
    pdf_file_val = meta.get("pdf_file")
    pdf_val = meta.get("pdf")
    if pdf_file_val is not None and not isinstance(pdf_file_val, str):
        raise BundleIntegrityError(
            "sidecar_integrity_error",
            f"Invalid pdf_file field in sidecar {sidecar_name}",
            extra={"file": sidecar_name},
        )
    if pdf_val is not None and not isinstance(pdf_val, str):
        raise BundleIntegrityError(
            "sidecar_integrity_error",
            f"Invalid pdf field in sidecar {sidecar_name}",
            extra={"file": sidecar_name},
        )
    cand_pdf_file = (pdf_file_val or "").strip()
    cand_pdf = (pdf_val or "").strip()
    if cand_pdf_file and cand_pdf and cand_pdf_file != cand_pdf:
        raise BundleIntegrityError(
            "sidecar_integrity_error",
            f"Conflicting pdf/pdf_file fields in sidecar {sidecar_name}",
            extra={"file": sidecar_name},
        )
    target = cand_pdf_file or cand_pdf
    if not target:
        if sidecar_name.endswith(".pdf.meta.json"):
            target = sidecar_name[: -len(".meta.json")]
        else:
            target = sidecar_name[: -len(".meta.json")] + ".pdf"
    try:
        return doc_helpers._validate_object_filename(target)
    except ValueError as exc:
        raise BundleIntegrityError(
            "sidecar_integrity_error",
            f"Invalid target PDF name in sidecar {sidecar_name}: {exc}",
            extra={"file": sidecar_name},
        ) from exc


def verify_pdf_sidecars(
    matter_id: str,
    tenant_id: str,
    flat_by_name: dict[str, tuple[bytes, str]],
    *,
    pre_verified_pdfs: list[dict[str, Any]] | None = None,
) -> int:
    """Cross-check every .meta.json sidecar against its target PDF and return verified count.

    When ``pre_verified_pdfs`` (from ``doc_helpers.verify_matter_pdf_sidecars``) is supplied,
    sidecars whose filename, SHA-256 digest, tenant_id, matter_id, and target PDF digest/size
    match a pre-verified record skip duplicate JSON parsing and ``validate_pdf_sidecar`` calls.
    Any remaining or orphan ``.meta.json`` files are still parsed and strictly validated.
    """
    mid = doc_helpers.validate_matter_id(matter_id)
    verified_count = 0

    pre_verified_by_sidecar: dict[str, dict[str, Any]] = {}
    if pre_verified_pdfs:
        for rec in pre_verified_pdfs:
            if not isinstance(rec, dict) or rec.get("verified") is not True:
                continue
            sc_name = rec.get("sidecar")
            if isinstance(sc_name, str) and sc_name:
                pre_verified_by_sidecar[sc_name] = rec

    for fname in sorted(flat_by_name.keys()):
        if not fname.endswith(".meta.json"):
            continue
        raw_meta, actual_meta_sha = flat_by_name[fname]

        pre_rec = pre_verified_by_sidecar.get(fname)
        if pre_rec is not None:
            pre_mid = pre_rec.get("matter_id")
            pre_tid = pre_rec.get("tenant_id")
            pre_meta_sha = pre_rec.get("sidecar_sha256")
            pre_pdf_name = pre_rec.get("name")
            pre_pdf_sha = pre_rec.get("pdf_sha256")
            pre_pdf_bytes = pre_rec.get("pdf_bytes")
            if (
                isinstance(pre_mid, str)
                and pre_mid == mid
                and isinstance(pre_tid, str)
                and pre_tid == tenant_id
                and isinstance(pre_meta_sha, str)
                and pre_meta_sha.lower() == actual_meta_sha.lower()
                and isinstance(pre_pdf_name, str)
                and pre_pdf_name in flat_by_name
                and isinstance(pre_pdf_sha, str)
                and isinstance(pre_pdf_bytes, int)
                and not isinstance(pre_pdf_bytes, bool)
            ):
                target_pdf_data, target_pdf_sha = flat_by_name[pre_pdf_name]
                if (
                    target_pdf_sha.lower() == pre_pdf_sha.lower()
                    and len(target_pdf_data) == pre_pdf_bytes
                ):
                    verified_count += 1
                    continue

        try:
            meta = json.loads(raw_meta.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BundleIntegrityError(
                "sidecar_integrity_error",
                f"Corrupt sidecar {fname}: {exc}",
                extra={"file": fname},
            ) from exc
        if not isinstance(meta, dict):
            raise BundleIntegrityError(
                "sidecar_integrity_error",
                f"Sidecar {fname} must be a JSON object",
                extra={"file": fname},
            )

        target_pdf = _resolve_sidecar_target_pdf(fname, meta)
        target_entry = flat_by_name.get(target_pdf)
        if target_entry is None:
            raise BundleIntegrityError(
                "sidecar_integrity_error",
                f"Missing target PDF {target_pdf} referenced by sidecar {fname}",
                extra={"file": fname, "target_pdf": target_pdf},
            )

        pdf_data, actual_sha = target_entry
        ok_sc, _sc_info, sc_err = typst_runner.validate_pdf_sidecar(
            meta,
            sidecar_name=fname,
            pdf_name=target_pdf,
            pdf_data=pdf_data,
            matter_id=mid,
            tenant_id=tenant_id,
            actual_sha256=actual_sha,
        )
        if not ok_sc:
            raise BundleIntegrityError(
                "sidecar_integrity_error",
                sc_err or f"Sidecar verification failed for {fname}",
                extra={"file": fname, "target_pdf": target_pdf},
            )
        verified_count += 1

    return verified_count


def verify_catalog_manifest(
    matter_id: str,
    tenant_id: str,
    flat_by_name: dict[str, tuple[bytes, str]],
    flat_by_arc: dict[str, tuple[bytes, str]],
) -> tuple[bool, int]:
    """Verify <mid>_catalog_manifest.json if present; return (present, verified_artifact_count)."""
    mid = doc_helpers.validate_matter_id(matter_id)
    manifest_name = f"{mid}_catalog_manifest.json"
    manifest_entry = flat_by_name.get(manifest_name)
    if manifest_entry is None:
        return False, 0

    raw_manifest, _ = manifest_entry
    try:
        catalog = json.loads(raw_manifest.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BundleIntegrityError(
            "catalog_integrity_error",
            f"Corrupt catalog manifest {manifest_name}: {exc}",
            extra={"file": manifest_name},
        ) from exc

    if (
        not isinstance(catalog, dict)
        or catalog.get("tenant_id") != tenant_id
        or catalog.get("matter_id") != mid
        or not isinstance(catalog.get("artifacts"), list)
    ):
        raise BundleIntegrityError(
            "catalog_integrity_error",
            f"Catalog manifest metadata mismatch in {manifest_name}",
            extra={"file": manifest_name},
        )

    verified_count = 0
    for entry in catalog["artifacts"]:
        if not isinstance(entry, dict):
            raise BundleIntegrityError(
                "catalog_integrity_error",
                f"Malformed artifact entry in {manifest_name}",
                extra={"file": manifest_name},
            )
        art_file = entry.get("file")
        exp_prefix = entry.get("sha256_prefix")
        exp_bytes = entry.get("bytes")
        if (
            not isinstance(art_file, str)
            or not art_file.strip()
            or not isinstance(exp_prefix, str)
            or not exp_prefix.strip()
            or isinstance(exp_bytes, bool)
            or not isinstance(exp_bytes, int)
            or exp_bytes < 0
        ):
            raise BundleIntegrityError(
                "catalog_integrity_error",
                f"Invalid artifact entry fields in {manifest_name}",
                extra={"file": manifest_name},
            )
        actual_entry = flat_by_arc.get(art_file)
        if actual_entry is None:
            raise BundleIntegrityError(
                "catalog_integrity_error",
                f"Missing committed catalog artifact: {art_file}",
                extra={"file": art_file, "manifest": manifest_name},
            )
        art_data, actual_sha = actual_entry
        if len(art_data) != exp_bytes or not actual_sha.startswith(exp_prefix.strip().lower()):
            raise BundleIntegrityError(
                "catalog_integrity_error",
                f"Catalog artifact digest or byte-length mismatch: {art_file}",
                extra={"file": art_file, "manifest": manifest_name},
            )
        verified_count += 1

    return True, verified_count
