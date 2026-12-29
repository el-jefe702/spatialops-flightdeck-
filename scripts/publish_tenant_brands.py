#!/usr/bin/env python3
"""
CLI to validate SQLite tenant_brands rows, atomically publish per-tenant Nginx
static bundles (brand.css, site.webmanifest, favicon.svg, index.html, logo),
and optionally reload Nginx.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(SCRIPT_DIR)
BACKEND_DIR = os.path.join(PROJECT_ROOT, "backend")
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import brand_publisher  # noqa: E402


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"invalid integer value: {value!r}") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be a positive integer (>= 1)")
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Publish validated FieldIT tenant brand static bundles for Nginx."
    )
    parser.add_argument(
        "--slug",
        default="",
        help="Publish a single tenant subdomain slug (default: publish all tenant_brands rows).",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Target tenants static directory (default: FLIGHTDECK_TENANTS_DIR or /usr/share/nginx/tenants).",
    )
    parser.add_argument(
        "--dashboard-dir",
        default=None,
        help="Source dashboard directory containing index.html.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Republish all tenant bundles even when already up to date.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero if any tenant fails reconciliation.",
    )
    parser.add_argument(
        "--reload-nginx",
        action="store_true",
        help="Run 'nginx -t && nginx -s reload' after publishing.",
    )
    parser.add_argument(
        "--workers",
        type=_positive_int,
        default=None,
        help="Maximum parallel worker threads for batch reconciliation (default: bounded by CPU count, max 4).",
    )
    args = parser.parse_args(argv)

    if args.slug:
        published = [
            brand_publisher.publish_tenant_brand(
                args.slug,
                output_dir=args.output_dir,
                dashboard_dir=args.dashboard_dir,
            )
        ]
    else:
        published = brand_publisher.publish_all_tenant_brands(
            output_dir=args.output_dir,
            dashboard_dir=args.dashboard_dir,
            skip_unchanged=not args.force,
            workers=args.workers,
        )

    errors = [item for item in published if item.get("status") == "error"]
    result: dict[str, object] = {
        "ok": len(errors) == 0,
        "published": published,
        "errors": errors,
    }
    if args.reload_nginx:
        reloaded, msg = brand_publisher.reload_nginx()
        result["nginx_reloaded"] = reloaded
        result["nginx_message"] = msg
        if not reloaded:
            print(json.dumps(result, indent=2), file=sys.stderr)
            return 1

    print(json.dumps(result, indent=2))
    if args.strict and errors:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
