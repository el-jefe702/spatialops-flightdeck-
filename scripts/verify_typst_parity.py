#!/usr/bin/env python3
"""
Cross-platform Typst 0.15.1 parity verification script for SpatialOps Flight Deck.

Compiles a fixed fixture matrix across all five brand entity configurations
(SpatialOps, SLCreations, Defiant Fungi, FieldIT, FieldIT-WhiteLabel) for both
Stage 02c deliverables and Stage 03-M2 commercial invoices, verifies repeated-run
SHA-256 determinism, records warning counts, and optionally compares against a
saved baseline manifest.

Exits 0 on parity match and non-zero on version mismatch, compile failure,
non-determinism, or baseline SHA-256 drift.
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import branding  # noqa: E402
import doc_helpers  # noqa: E402
import template_catalog  # noqa: E402
import typst_runner  # noqa: E402

FIXED_TIMESTAMP_ISO = "2026-01-01T00:00:00Z"
FIXED_CREATION_TIMESTAMP = 1767225600
FIXED_MATTER_ID = "MAT-20260101-001"
FIXED_REV = "v1.1"

ENTITY_MATRIX: tuple[tuple[str, bool], ...] = (
    ("SpatialOps", False),
    ("SLCreations", False),
    ("Defiant Fungi", False),
    ("FieldIT", False),
    ("FieldIT-WhiteLabel", True),
)

SAMPLE_SPEC_MD = """# Parity Fixture Spec
## 1. Mechanical & Electrical Envelope
- Verify **tolerance** of `+/-0.15mm` with `#` / `$` / `@` / `<` / `>` / `_` / `[` / `]` escaping.
- Mount `ESP32-P4` controller with M3 brass inserts.

### Assembly Sequence
1. Inspect laser-cut stock and verify kerf compensation.
2. Dry-fit interlocking tabs and verify **QA** sign-off.
"""

SAMPLE_BOM_CSV = """Line Item,Category,Qty/Hrs,Unit Rate ($),Line Total ($)
Precision Fabrication & QA,Manufacturing,2,$85.00,$170.00
Courtesy / Tier Credit (PARTNER_25),Credit,-,-,-$42.50
Net Locked Quote Total,TOTAL,-,-,$127.50
"""


def build_stage02c_fixture_source(entity_label: str, white_label: bool) -> str:
    """Build deterministic Stage 02c deliverable Typst source for a given entity."""
    theme_import = branding.typst_template_import_path()
    classification = "CLIENT-ISOLATED"
    slug = FIXED_MATTER_ID
    nick = f"Parity Fixture ({entity_label})"
    brief = f"Deterministic Stage 02c parity build for {entity_label}."
    questions = doc_helpers.fallback_discovery_questions(entity_label, brief)

    kpi_block = (
        "#kpi_grid((\n"
        '  (label: "FULL CUSTOM VALUE", value: "$170.00", note: "Baseline scope valuation"),\n'
        '  (label: "TIER / CREDIT", value: "-$42.50", note: "PARTNER_25"),\n'
        '  (label: "NET LOCKED QUOTE", value: "$127.50", note: "Commercial parity locked"),\n'
        f'  (label: "QA & FIREWALL", value: "PASS", note: {doc_helpers.typst_str(classification)}),\n'
        "))\n"
    )
    q_rows = ",\n    ".join(
        f"({doc_helpers.typst_str(q['id'])}, {doc_helpers.typst_str(q['question'])}, {doc_helpers.typst_str(q['answer'])},)"
        for q in questions
    )
    qa_block = (
        '#section_bar("01", "Project Scope & Locked Discovery Specifications")\n'
        f'#callout_box("SCOPE BRIEF", {doc_helpers.typst_str(brief)})\n#v(4pt)\n'
        "#brand_table(\n"
        "  columns: (68pt, 1fr, 1.2fr),\n"
        '  headers: ("SPEC ID", "SPECIFICATION QUESTION", "LOCKED ENGINEERING ANSWER"),\n'
        f"  rows: (\n    {q_rows},\n  ),\n"
        ")\n"
    )
    spec_block = (
        '\n#section_bar("02", "Build Specification & Assembly SOP")\n'
        f"{doc_helpers.md_to_typst(SAMPLE_SPEC_MD, drop_h1=True)}\n"
    )
    bom_block = (
        '\n#section_bar("03", "Commercial Value & Bill of Materials")\n'
        f"{doc_helpers.csv_bom_to_typst_table(SAMPLE_BOM_CSV)}"
    )
    manifest_block = (
        '\n#section_bar("04", "Produced Project Files & CAD Artifacts")\n'
        '#callout_box("ARTIFACTS", "Fixed parity fixture matrix.")\n'
    )
    return (
        f'#import "{theme_import}": *\n'
        f'#show: brand_page_setup.with(doc_code: {doc_helpers.typst_str(f"{slug} DELIVERABLE")}, '
        f'classification: {doc_helpers.typst_str(classification)}, rev: {doc_helpers.typst_str(FIXED_REV)})\n\n'
        "#doc_masthead(\n"
        '  "STAGE 02C · DELIVERABLE PACKAGE",\n'
        f"  {doc_helpers.typst_str(nick)},\n"
        f'  subtitle: {doc_helpers.typst_str(f"Matter {slug}")},\n'
        f"  matter_id: {doc_helpers.typst_str(slug)},\n"
        f"  rev: {doc_helpers.typst_str(FIXED_REV)},\n"
        f"  classification: {doc_helpers.typst_str(classification)},\n"
        f"  timestamp: {doc_helpers.typst_str(FIXED_TIMESTAMP_ISO)},\n"
        ")\n\n"
        f"{kpi_block}\n{qa_block}\n{spec_block}\n{bom_block}\n{manifest_block}\n"
    )


def build_stage03m2_fixture_source(entity_label: str, white_label: bool) -> str:
    """Build deterministic Stage 03-M2 commercial invoice Typst source for a given entity."""
    brand = branding.load_brand(entity_label, white_label=white_label)
    theme_import = branding.typst_template_import_path()
    classification = "CLIENT-ISOLATED"
    inv_name = f"INV-{FIXED_MATTER_ID}_{FIXED_REV}"
    project_line = f"Parity Fixture ({entity_label}) ({FIXED_MATTER_ID})"
    issuer = brand["issuer_line"]
    bom_table_markup = doc_helpers.csv_bom_to_typst_table(SAMPLE_BOM_CSV)

    return (
        f'#import "{theme_import}": *\n'
        f'#show: brand_page_setup.with(doc_code: {doc_helpers.typst_str(inv_name)}, '
        f'classification: {doc_helpers.typst_str(classification)}, rev: {doc_helpers.typst_str(FIXED_REV)})\n\n'
        "#doc_masthead(\n"
        '  "STAGE 03-M2 · COMMERCIAL INVOICE",\n'
        f'  {doc_helpers.typst_str(f"Invoice {inv_name}")},\n'
        f"  subtitle: {doc_helpers.typst_str(project_line)},\n"
        f"  matter_id: {doc_helpers.typst_str(FIXED_MATTER_ID)},\n"
        f"  rev: {doc_helpers.typst_str(FIXED_REV)},\n"
        f"  classification: {doc_helpers.typst_str(classification)},\n"
        f"  timestamp: {doc_helpers.typst_str(FIXED_TIMESTAMP_ISO)},\n"
        ")\n\n"
        "#grid(columns: (1fr, 1fr), gutter: 10pt,\n"
        f'  callout_box("ISSUED BY", {doc_helpers.typst_str(issuer)}),\n'
        f'  callout_box("PROJECT & SCOPE", {doc_helpers.typst_str(project_line)}),\n'
        ")\n\n"
        "#kpi_grid((\n"
        '  (label: "FULL CUSTOM VALUE", value: "$170.00", note: "Pre-credit baseline"),\n'
        '  (label: "TIER / COURTESY CREDIT", value: "-$42.50", note: "PARTNER_25"),\n'
        '  (label: "NET AMOUNT DUE", value: "$127.50", note: "Draft staged — manual send"),\n'
        "))\n\n"
        '#section_bar("01", "Itemized Value & Commercial Summary")\n'
        f"{bom_table_markup}\n"
        "#v(10pt)\n"
        '#callout_box("DISPATCH & REMITTANCE POLICY", "Delivered as a PLAIN_TEXT Gmail draft only (automated send disabled). Reference invoice number on remittance.")\n'
    )


def _discover_standalone_templates() -> list[dict[str, Any]]:
    """Discover standalone templates from the canonical catalog and verify disk parity."""
    discovered = doc_helpers.list_typst_templates(str(REPO_ROOT / "templates"))
    discovered_names = sorted(str(t["name"]) for t in discovered)
    catalog_names = sorted(template_catalog.CANONICAL_TEMPLATE_CATALOG.keys())
    if discovered_names != catalog_names:
        raise typst_runner.TypstCompileError(
            f"Template catalog mismatch: disk={discovered_names} vs catalog={catalog_names}",
            exit_code=1,
        )
    return discovered


def _discover_example_fixtures() -> list[tuple[str, Path]]:
    """Discover all example JSON payloads from the canonical catalog and verify none are unmapped."""
    examples_dir = REPO_ROOT / "templates" / "examples"
    catalog_pairs = template_catalog.iter_example_fixtures()
    mapped_rel_paths: set[str] = set()
    fixtures: list[tuple[str, Path]] = []
    for tpl_name, rel_path in catalog_pairs:
        norm_rel = rel_path.replace("\\", "/")
        abs_path = (REPO_ROOT / norm_rel).resolve()
        if not abs_path.is_file():
            raise typst_runner.TypstCompileError(
                f"Catalog example fixture not found on disk: {norm_rel}",
                exit_code=1,
            )
        mapped_rel_paths.add(norm_rel)
        fixtures.append((tpl_name, abs_path))

    disk_rel_paths = {
        f"templates/examples/{p.name}"
        for p in sorted(examples_dir.glob("*.json"))
        if p.is_file()
    }
    unmapped = sorted(disk_rel_paths - mapped_rel_paths)
    if unmapped:
        raise typst_runner.TypstCompileError(
            f"Unmapped example JSON fixtures found in templates/examples/: {unmapped}",
            exit_code=1,
        )
    return fixtures


def _compile_dynamic_parity_entry(
    *,
    tmp_path: Path,
    fixture_key: str,
    template_name: str,
    entity_label: str,
    white_label: bool,
    payload_file: Path | None,
    repeat: int,
    strict_warnings: bool,
    creation_timestamp: int,
    typst_version: str,
) -> tuple[dict[str, Any], bool]:
    """Compile a standalone template default or example fixture repeatedly and verify determinism."""
    safe_key = doc_helpers.safe_slug(fixture_key)
    digests: list[str] = []
    last_result: dict[str, Any] | None = None

    for run_idx in range(max(1, repeat)):
        pdf_file = tmp_path / f"{safe_key}_run{run_idx}.pdf"
        meta_file = tmp_path / f"{safe_key}_run{run_idx}.pdf.meta.json"
        try:
            res = branding.compile_dynamic_template(
                template_name,
                str(pdf_file),
                entity_label,
                payload_file=str(payload_file) if payload_file is not None else None,
                white_label=white_label,
                created_at=FIXED_TIMESTAMP_ISO,
                creation_timestamp=creation_timestamp,
                matter_id=FIXED_MATTER_ID,
                meta_path=str(meta_file),
                use_payload_file_input=payload_file is not None,
            )
        except Exception as exc:
            raise typst_runner.TypstCompileError(
                f"Standalone template compile failed for {fixture_key}: {exc}",
                exit_code=1,
                stderr=str(exc),
                typst_version=typst_version,
            ) from exc

        warnings = list(res.get("warnings") or [])
        if strict_warnings and warnings:
            raise typst_runner.TypstCompileError(
                f"Typst emitted {len(warnings)} warning(s) for {fixture_key} in strict mode",
                exit_code=1,
                stderr=str(res.get("stderr") or "\n".join(warnings)),
                typst_version=typst_version,
                warnings=warnings,
            )

        digests.append(str(res["pdf_sha256"]))
        last_result = res

    assert last_result is not None
    deterministic = len(set(digests)) == 1
    entry: dict[str, Any] = {
        "entity_input": entity_label,
        "entity_canonical": str(last_result["brand"]),
        "white_label": bool(last_result["white_label"]),
        "doc_type": "example_fixture" if payload_file is not None else "standalone_template_default",
        "template_name": template_name,
        "example_payload": (
            f"templates/examples/{payload_file.name}" if payload_file is not None else ""
        ),
        "pdf_sha256": str(last_result["pdf_sha256"]),
        "pdf_bytes": int(last_result["pdf_bytes"]),
        "warning_count": len(last_result.get("warnings") or []),
        "warnings": list(last_result.get("warnings") or []),
        "deterministic": deterministic,
        "runs": len(digests),
    }
    return entry, deterministic


def run_fixture_matrix(
    *,
    repeat: int = 2,
    strict_warnings: bool = False,
    creation_timestamp: int = FIXED_CREATION_TIMESTAMP,
) -> dict[str, Any]:
    """Compile all synthetic, standalone template, and example fixtures and verify SHA-256 determinism."""
    typst_version = typst_runner.verify_typst_version()
    standalone_templates = _discover_standalone_templates()
    example_fixtures = _discover_example_fixtures()

    fixtures: dict[str, dict[str, Any]] = {}
    nondeterministic: list[str] = []
    synthetic_count = 0
    standalone_count = 0
    example_count = 0

    with tempfile.TemporaryDirectory(prefix="flightdeck_typst_parity_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        for entity_label, white_label in ENTITY_MATRIX:
            slug = doc_helpers.safe_slug(entity_label)
            doc_specs = (
                ("stage02c_deliverable", build_stage02c_fixture_source(entity_label, white_label)),
                ("stage03m2_invoice", build_stage03m2_fixture_source(entity_label, white_label)),
            )
            for doc_type, typ_source in doc_specs:
                fixture_key = f"{entity_label}::{doc_type}"
                typ_file = tmp_path / f"{slug}_{doc_type}.typ"
                typ_file.write_text(typ_source, encoding="utf-8")

                digests: list[str] = []
                last_result: typst_runner.TypstCompileResult | None = None
                for run_idx in range(max(1, repeat)):
                    pdf_file = tmp_path / f"{slug}_{doc_type}_run{run_idx}.pdf"
                    log_file = tmp_path / f"{slug}_{doc_type}_run{run_idx}_build_log.json"
                    res = typst_runner.compile_typst(
                        str(typ_file),
                        str(pdf_file),
                        entity_label,
                        white_label=white_label,
                        build_log_path=str(log_file),
                        strict_warnings=strict_warnings,
                        creation_timestamp=creation_timestamp,
                    )
                    digests.append(res.pdf_sha256)
                    last_result = res

                assert last_result is not None
                deterministic = len(set(digests)) == 1
                if not deterministic:
                    nondeterministic.append(fixture_key)

                fixtures[fixture_key] = {
                    "entity_input": entity_label,
                    "entity_canonical": last_result.entity,
                    "white_label": white_label,
                    "doc_type": doc_type,
                    "pdf_sha256": last_result.pdf_sha256,
                    "pdf_bytes": last_result.pdf_bytes,
                    "warning_count": last_result.warning_count,
                    "warnings": last_result.warnings,
                    "deterministic": deterministic,
                    "runs": len(digests),
                }
                synthetic_count += 1

        # Compile all 11 standalone templates using their built-in default data
        for tpl in standalone_templates:
            tpl_name = str(tpl["name"])
            fixture_key = f"template::{tpl_name}::default"
            entry, deterministic = _compile_dynamic_parity_entry(
                tmp_path=tmp_path,
                fixture_key=fixture_key,
                template_name=tpl_name,
                entity_label="SpatialOps",
                white_label=False,
                payload_file=None,
                repeat=repeat,
                strict_warnings=strict_warnings,
                creation_timestamp=creation_timestamp,
                typst_version=typst_version,
            )
            if not deterministic:
                nondeterministic.append(fixture_key)
            fixtures[fixture_key] = entry
            standalone_count += 1

        # Compile all 16 templates/examples/*.json fixtures
        for tpl_name, example_path in example_fixtures:
            raw_fixture = json.loads(example_path.read_text(encoding="utf-8"))
            is_white_label = bool(isinstance(raw_fixture, dict) and raw_fixture.get("white_label", False))
            entity_label = "FieldIT-WhiteLabel" if is_white_label else "SpatialOps"
            fixture_key = f"example::{tpl_name}::{example_path.name}"
            entry, deterministic = _compile_dynamic_parity_entry(
                tmp_path=tmp_path,
                fixture_key=fixture_key,
                template_name=tpl_name,
                entity_label=entity_label,
                white_label=is_white_label,
                payload_file=example_path,
                repeat=repeat,
                strict_warnings=strict_warnings,
                creation_timestamp=creation_timestamp,
                typst_version=typst_version,
            )
            if not deterministic:
                nondeterministic.append(fixture_key)
            fixtures[fixture_key] = entry
            example_count += 1

    return {
        "schema_version": 1,
        "required_typst_version": typst_runner.REQUIRED_TYPST_VERSION,
        "typst_version": typst_version,
        "creation_timestamp": creation_timestamp,
        "platform": platform.platform(),
        "synthetic_fixture_count": synthetic_count,
        "standalone_template_count": standalone_count,
        "example_fixture_count": example_count,
        "fixture_count": len(fixtures),
        "deterministic_count": sum(1 for v in fixtures.values() if v["deterministic"]),
        "nondeterministic": nondeterministic,
        "fixtures": fixtures,
    }


def compare_with_baseline(
    current: dict[str, Any],
    baseline: dict[str, Any],
) -> list[dict[str, Any]]:
    """Compare current fixture SHA-256 digests against a baseline manifest."""
    mismatches: list[dict[str, Any]] = []
    cur_fixtures = current.get("fixtures") or {}
    base_fixtures = baseline.get("fixtures") or {}

    all_keys = sorted(set(cur_fixtures.keys()) | set(base_fixtures.keys()))
    for key in all_keys:
        if key not in base_fixtures:
            mismatches.append({"fixture": key, "reason": "missing_in_baseline", "actual": cur_fixtures[key].get("pdf_sha256")})
            continue
        if key not in cur_fixtures:
            mismatches.append({"fixture": key, "reason": "missing_in_current", "expected": base_fixtures[key].get("pdf_sha256")})
            continue
        expected_sha = base_fixtures[key].get("pdf_sha256")
        actual_sha = cur_fixtures[key].get("pdf_sha256")
        if expected_sha != actual_sha:
            mismatches.append(
                {
                    "fixture": key,
                    "reason": "sha256_drift",
                    "expected": expected_sha,
                    "actual": actual_sha,
                }
            )
    return mismatches


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify Typst 0.15.1 deterministic PDF SHA-256 parity across all FlightDeck brand entities."
    )
    parser.add_argument(
        "--baseline",
        type=str,
        default="",
        help="Path to a baseline JSON manifest to compare SHA-256 digests against.",
    )
    parser.add_argument(
        "--write-baseline",
        type=str,
        default="",
        help="Write the generated JSON manifest to this path.",
    )
    parser.add_argument(
        "--output",
        type=str,
        default="",
        help="Optional path to also save the current run's JSON manifest.",
    )
    parser.add_argument(
        "--repeat",
        type=int,
        default=2,
        help="Number of repeated compiles per fixture to verify determinism (default: 2).",
    )
    parser.add_argument(
        "--strict-warnings",
        action="store_true",
        help="Fail if Typst emits any warnings.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        manifest = run_fixture_matrix(
            repeat=args.repeat,
            strict_warnings=args.strict_warnings,
        )
    except typst_runner.TypstError as exc:
        err_report = {
            "status": "ERROR",
            **exc.to_error_payload(),
        }
        print(json.dumps(err_report, indent=2), file=sys.stderr)
        return exc.exit_code or 1

    if args.write_baseline:
        out_path = Path(args.write_baseline)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    exit_code = 0
    if manifest["nondeterministic"]:
        manifest["status"] = "FAIL_NONDETERMINISTIC"
        exit_code = 1

    if args.baseline:
        baseline_path = Path(args.baseline)
        if not baseline_path.is_file():
            manifest["status"] = "FAIL_MISSING_BASELINE"
            manifest["baseline_error"] = f"Baseline file not found: {baseline_path}"
            print(json.dumps(manifest, indent=2))
            return 1
        baseline_data = json.loads(baseline_path.read_text(encoding="utf-8"))
        mismatches = compare_with_baseline(manifest, baseline_data)
        manifest["baseline_checked"] = str(baseline_path)
        manifest["baseline_mismatches"] = mismatches
        if mismatches:
            manifest["status"] = "FAIL_SHA256_DRIFT"
            exit_code = 1
        elif exit_code == 0:
            manifest["status"] = "PASS"
    elif exit_code == 0:
        manifest["status"] = "PASS"

    print(json.dumps(manifest, indent=2))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
