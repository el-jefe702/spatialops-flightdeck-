#!/usr/bin/env python3
"""Automated Zola 0.23.6 4-brand multi-page site build & scrub parity gate.

Compiles all four canonical brands (spatialops, slcreations, defiant_fungi,
and it_whitelabel) twice with identical SOURCE_DATE_EPOCH, enforces zero
JavaScript and deterministic SHA-256 manifests across all four brands, and
enforces parent-brand scrub checks, store_matter_site_tree(), and atomic
brand_publisher.publish_tenant_site() verification on it_whitelabel.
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

CANONICAL_PARITY_BRANDS: tuple[tuple[str, bool], ...] = (
    ("spatialops", False),
    ("slcreations", False),
    ("defiant_fungi", False),
    ("it_whitelabel", True),
)

_STANDARD_PARITY_PAGES: list[dict[str, str]] = [
    {
        "slug": "services",
        "title": "Services",
        "description": "Operational capabilities and deliverables.",
        "body": "Deterministic static deliverables compiled with pinned toolchains.",
    },
    {
        "slug": "contact",
        "title": "Contact",
        "description": "Operations contact details.",
        "body": "Reach the engineering operations team for project support.",
    },
    {
        "slug": "terms",
        "title": "Terms",
        "description": "Standard service terms.",
        "body": "Deliverables are issued under standard operational terms.",
    },
]


def _verify_brand_pair(
    tmp_path: Path,
    *,
    brand_key: str,
    white_label: bool,
    site_title: str | None,
    site_description: str | None,
    index_body: str,
    base_url: str,
    extra_pages: list[dict[str, str]],
    expected_version: str,
    binary: str | None,
    portable_urls: bool = False,
    tenant_id: str | None = None,
    tenant_slug: str | None = None,
    run_cmd: Any | None = None,
) -> tuple[zola_runner.ZolaBuildResult, Path]:
    """Compile a brand site twice with SAMPLE_EPOCH and verify determinism, zero-JS, and scrub rules."""
    out_a = tmp_path / f"{brand_key}_build_a"
    out_b = tmp_path / f"{brand_key}_build_b"

    build_kwargs: dict[str, Any] = {
        "white_label": white_label,
        "site_title": site_title,
        "site_description": site_description,
        "index_body": index_body,
        "base_url": base_url,
        "portable_urls": portable_urls,
        "extra_pages": extra_pages,
        "expected_version": expected_version,
        "source_date_epoch": SAMPLE_EPOCH,
        "binary": binary,
        "tenant_id": tenant_id,
        "tenant_slug": tenant_slug,
        "run_cmd": run_cmd,
    }
    res_a = zola_runner.build_zola_site(str(out_a), brand_key, **build_kwargs)
    res_b = zola_runner.build_zola_site(str(out_b), brand_key, **build_kwargs)

    violations_a = zola_runner.validate_compiled_site(str(out_a), white_label=white_label)
    if violations_a:
        raise RuntimeError(f"validate_compiled_site({brand_key} build_a) failed: {'; '.join(violations_a)}")
    violations_b = zola_runner.validate_compiled_site(str(out_b), white_label=white_label)
    if violations_b:
        raise RuntimeError(f"validate_compiled_site({brand_key} build_b) failed: {'; '.join(violations_b)}")

    if res_a.manifest_sha256 != res_b.manifest_sha256 or res_a.files != res_b.files:
        raise RuntimeError(
            f"Non-deterministic Zola manifest digest for {brand_key}: "
            f"build_a={res_a.manifest_sha256} != build_b={res_b.manifest_sha256}"
        )

    required_html = ["index.html"] + [f"{p['slug']}/index.html" for p in extra_pages]
    for rel in required_html:
        target = out_a / rel
        if not target.is_file():
            raise RuntimeError(f"Missing expected multi-page output for {brand_key}: {rel}")
        html_text = target.read_text(encoding="utf-8")
        if "<script" in html_text.lower():
            raise RuntimeError(f"Forbidden <script> tag found in {brand_key}/{rel}")
        if white_label and branding.contains_parent_brand(zola_runner.scrub_tenant_hosting_urls(html_text)):
            raise RuntimeError(f"Parent-brand mark leaked into {brand_key}/{rel}")

    brand_css_path = out_a / "brand.css"
    if brand_css_path.is_file():
        css_text = brand_css_path.read_text(encoding="utf-8")
        if 'url("/brand/' in css_text or "url('/brand/" in css_text:
            raise RuntimeError(f"Root-relative /brand/ logo URL found in {brand_key}/brand.css")

    return res_a, out_a


def run_parity_check(
    *,
    binary: str | None = None,
    expected_version: str = zola_runner.REQUIRED_ZOLA_VERSION,
    run_cmd: Any | None = None,
) -> dict[str, Any]:
    """Execute the full 4-brand Zola multi-page parity verification in an isolated temp workspace."""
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

            brands_summary: dict[str, dict[str, Any]] = {}
            wl_res: zola_runner.ZolaBuildResult | None = None
            wl_stored: dict[str, Any] | None = None
            wl_published: dict[str, Any] | None = None

            for brand_key, is_white_label in CANONICAL_PARITY_BRANDS:
                if is_white_label:
                    res_a, out_a = _verify_brand_pair(
                        tmp_path,
                        brand_key=brand_key,
                        white_label=True,
                        site_title=site_payload["title"],
                        site_description=site_payload["description"],
                        index_body=site_payload["index_body"],
                        base_url=f"https://{SAMPLE_SLUG}.fieldit.app/site",
                        portable_urls=False,
                        extra_pages=active_pages,
                        expected_version=expected_version,
                        binary=binary,
                        tenant_id=SAMPLE_SLUG,
                        tenant_slug=SAMPLE_SLUG,
                        run_cmd=run_cmd,
                    )

                    required_html_count = 1 + len(active_pages)
                    stored = doc_helpers.store_matter_site_tree(
                        tb.DEFAULT_SITE_MATTER_ID,
                        tb.DEFAULT_SITE_REVISION,
                        out_a,
                        tenant_id=SAMPLE_SLUG,
                        isolated=True,
                    )
                    if int(stored["manifest"]["file_count"]) < required_html_count:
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

                    wl_res = res_a
                    wl_stored = stored
                    wl_published = published
                    brands_summary[brand_key] = {
                        "entity": res_a.entity,
                        "white_label": True,
                        "portable_urls": False,
                        "tenant_slug": SAMPLE_SLUG,
                        "manifest_sha256": res_a.manifest_sha256,
                        "deterministic": True,
                        "file_count": res_a.file_count,
                        "total_bytes": res_a.total_bytes,
                        "pages": [p["slug"] for p in active_pages],
                        "stored_manifest": stored["manifest_name"],
                        "published_files": len(published.get("site_files", [])),
                    }
                else:
                    brand_cfg = branding.load_brand(brand_key, white_label=False)
                    res_a, _out_a = _verify_brand_pair(
                        tmp_path,
                        brand_key=brand_key,
                        white_label=False,
                        site_title=f"{brand_cfg['display_name']} Operations Portal",
                        site_description=brand_cfg["tagline"],
                        index_body=f"Deterministic static portal for {brand_cfg['display_name']}.",
                        base_url="https://deliverable.invalid",
                        portable_urls=True,
                        extra_pages=_STANDARD_PARITY_PAGES,
                        expected_version=expected_version,
                        binary=binary,
                        run_cmd=run_cmd,
                    )
                    brands_summary[brand_key] = {
                        "entity": res_a.entity,
                        "white_label": False,
                        "portable_urls": True,
                        "manifest_sha256": res_a.manifest_sha256,
                        "deterministic": True,
                        "file_count": res_a.file_count,
                        "total_bytes": res_a.total_bytes,
                        "pages": [p["slug"] for p in _STANDARD_PARITY_PAGES],
                    }

            assert wl_res is not None and wl_stored is not None and wl_published is not None
            return {
                "ok": True,
                "zola_version": wl_res.zola_version,
                "deterministic": True,
                "brand_count": len(brands_summary),
                "brands": brands_summary,
                "manifest_sha256": wl_res.manifest_sha256,
                "file_count": wl_res.file_count,
                "pages": [p["slug"] for p in active_pages],
                "stored_manifest": wl_stored["manifest_name"],
                "published_files": len(wl_published.get("site_files", [])),
            }
        finally:
            db.DATA_DIR = orig_data_dir
            db.DB_PATH = orig_db_path
            db.reset_init_state()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Zola 0.23.6 4-brand site build and scrub parity.")
    parser.add_argument("--binary", default=os.environ.get("ZOLA_BIN") or None, help="Path to zola binary")
    parser.add_argument("--expected-version", default=zola_runner.REQUIRED_ZOLA_VERSION, help="Expected Zola version")
    args = parser.parse_args(argv)
    summary = run_parity_check(binary=args.binary, expected_version=args.expected_version)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
