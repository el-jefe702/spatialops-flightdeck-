#!/usr/bin/env python3
"""Automated Zola 0.23.6 white-label multi-page site build & scrub parity gate.

Compiles a sample white-label tenant site (Home, Services, Contact, Terms) twice
with identical SOURCE_DATE_EPOCH, runs validate_compiled_site(white_label=True),
asserts zero JavaScript, zero <script> tags, zero parent-brand marks, and
deterministic SHA-256 manifests, then verifies store_matter_site_tree() and
atomic brand_publisher.publish_tenant_site() output.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
for _p in (str(REPO_ROOT), str(BACKEND_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import brand_publisher  # noqa: E402
import branding  # noqa: E402
import db  # noqa: E402
import doc_helpers  # noqa: E402
import zola_runner  # noqa: E402
from whitelabel import engine as tb  # noqa: E402

SAMPLE_SLUG = "parity-field"
SAMPLE_EPOCH = 1735171200


def run_parity_check(
    *,
    binary: str | None = None,
    expected_version: str = zola_runner.REQUIRED_ZOLA_VERSION,
    run_cmd: Any | None = None,
) -> dict[str, Any]:
    """Execute the full Zola white-label multi-page parity verification in an isolated temp workspace."""
    orig_data_dir = db.DATA_DIR
    orig_db_path = db.DB_PATH

    with tempfile.TemporaryDirectory(prefix="flightdeck_zola_parity_") as tmp:
        tmp_path = Path(tmp)
        data_dir = tmp_path / "data"
        tenants_out = tmp_path / "tenants"
        data_dir.mkdir(parents=True, exist_ok=True)
        tenants_out.mkdir(parents=True, exist_ok=True)

        db.DATA_DIR = str(data_dir)
        db.DB_PATH = str(data_dir / "flightdeck.db")
        db.reset_init_state()
        try:
            db.init_db()
            site_payload = tb.default_site_config(
                "Parity Field Networks",
                SAMPLE_SLUG,
                tagline="Deterministic Field Infrastructure",
                support_label="noc@parityfield.example",
            )
            site_payload["enabled"] = True

            tb.save_tenant_brand(
                SAMPLE_SLUG,
                {
                    "slug": SAMPLE_SLUG,
                    "identity": {
                        "brand_name": "Parity Field Networks",
                        "workspace_title": "DISPATCH COMMAND",
                        "tagline": "Deterministic Field Infrastructure",
                        "domain": "ops.parityfield.example",
                        "footer_label": "Parity Field Networks · Private Workspace",
                        "support_label": "noc@parityfield.example",
                    },
                    "theme": {
                        "preset_id": "arctic-telemetry",
                        "canvas": "#0B0D14",
                        "surface": "#111827",
                        "primary": "#38BDF8",
                        "secondary": "#818CF8",
                    },
                    "site": site_payload,
                },
            )

            active_pages = [
                {
                    "slug": p["slug"],
                    "title": p["title"],
                    "description": p["description"],
                    "body": p["body"],
                }
                for p in site_payload["extra_pages"]
                if p.get("enabled", True)
            ]

            out_a = tmp_path / "build_a"
            out_b = tmp_path / "build_b"

            res_a = zola_runner.build_zola_site(
                str(out_a),
                "it_whitelabel",
                white_label=True,
                site_title=site_payload["title"],
                site_description=site_payload["description"],
                index_body=site_payload["index_body"],
                base_url=f"https://{SAMPLE_SLUG}.fieldit.app/site",
                extra_pages=active_pages,
                expected_version=expected_version,
                source_date_epoch=SAMPLE_EPOCH,
                binary=binary,
                tenant_id=SAMPLE_SLUG,
                tenant_slug=SAMPLE_SLUG,
                run_cmd=run_cmd,
            )
            res_b = zola_runner.build_zola_site(
                str(out_b),
                "it_whitelabel",
                white_label=True,
                site_title=site_payload["title"],
                site_description=site_payload["description"],
                index_body=site_payload["index_body"],
                base_url=f"https://{SAMPLE_SLUG}.fieldit.app/site",
                extra_pages=active_pages,
                expected_version=expected_version,
                source_date_epoch=SAMPLE_EPOCH,
                binary=binary,
                tenant_id=SAMPLE_SLUG,
                tenant_slug=SAMPLE_SLUG,
                run_cmd=run_cmd,
            )

            violations_a = zola_runner.validate_compiled_site(str(out_a), white_label=True)
            if violations_a:
                raise RuntimeError(f"validate_compiled_site(build_a) failed: {'; '.join(violations_a)}")
            violations_b = zola_runner.validate_compiled_site(str(out_b), white_label=True)
            if violations_b:
                raise RuntimeError(f"validate_compiled_site(build_b) failed: {'; '.join(violations_b)}")

            if res_a.manifest_sha256 != res_b.manifest_sha256 or res_a.files != res_b.files:
                raise RuntimeError(
                    "Non-deterministic Zola manifest digest: "
                    f"build_a={res_a.manifest_sha256} != build_b={res_b.manifest_sha256}"
                )

            required_html = [
                "index.html",
                "services/index.html",
                "contact/index.html",
                "terms/index.html",
            ]
            for rel in required_html:
                target = out_a / rel
                if not target.is_file():
                    raise RuntimeError(f"Missing expected multi-page output: {rel}")
                html_text = target.read_text(encoding="utf-8")
                if branding.contains_parent_brand(zola_runner.scrub_tenant_hosting_urls(html_text)):
                    raise RuntimeError(f"Parent-brand mark leaked into {rel}")
                if "<script" in html_text.lower():
                    raise RuntimeError(f"Forbidden <script> tag found in {rel}")

            stored = doc_helpers.store_matter_site_tree(
                tb.DEFAULT_SITE_MATTER_ID,
                tb.DEFAULT_SITE_REVISION,
                out_a,
                tenant_id=SAMPLE_SLUG,
                isolated=True,
            )
            if int(stored["manifest"]["file_count"]) < len(required_html):
                raise RuntimeError("store_matter_site_tree() persisted fewer files than expected")

            published = brand_publisher.publish_tenant_site(
                SAMPLE_SLUG,
                str(out_a),
                output_dir=str(tenants_out),
            )
            pub_site_dir = tenants_out / SAMPLE_SLUG / "site"
            pub_violations = zola_runner.validate_compiled_site(str(pub_site_dir), white_label=True)
            if pub_violations:
                raise RuntimeError(f"Published site failed validation: {'; '.join(pub_violations)}")

            return {
                "ok": True,
                "zola_version": res_a.zola_version,
                "manifest_sha256": res_a.manifest_sha256,
                "deterministic": True,
                "file_count": res_a.file_count,
                "pages": [p["slug"] for p in active_pages],
                "stored_manifest": stored["manifest_name"],
                "published_files": len(published.get("site_files", [])),
            }
        finally:
            db.DATA_DIR = orig_data_dir
            db.DB_PATH = orig_db_path
            db.reset_init_state()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Zola 0.23.6 white-label site build and scrub parity.")
    parser.add_argument("--binary", default=os.environ.get("ZOLA_BIN") or None, help="Path to zola binary")
    parser.add_argument("--expected-version", default=zola_runner.REQUIRED_ZOLA_VERSION, help="Expected Zola version")
    args = parser.parse_args(argv)
    summary = run_parity_check(binary=args.binary, expected_version=args.expected_version)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
