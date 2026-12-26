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
        "--reload-nginx",
        action="store_true",
        help="Run 'nginx -t && nginx -s reload' after publishing.",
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
        )

    result: dict[str, object] = {"ok": True, "published": published}
    if args.reload_nginx:
        reloaded, msg = brand_publisher.reload_nginx()
        result["nginx_reloaded"] = reloaded
        result["nginx_message"] = msg
        if not reloaded:
            print(json.dumps(result, indent=2), file=sys.stderr)
            return 1

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
