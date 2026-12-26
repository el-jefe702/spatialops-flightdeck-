#!/usr/bin/env python3
"""
Subset Material Symbols Outlined WOFF2 font to only the icon ligatures used
across SpatialOps FlightDeck dashboard HTML and JavaScript files.

Usage:
  # Subset in place (from the existing font_fd19e771c0.woff2):
  python3 scripts/subset_material_symbols.py

  # Re-subset from a full upstream WOFF2 (e.g., after adding a new icon):
  python3 scripts/subset_material_symbols.py --source /path/to/full-material-symbols.woff2

  # Verify the current WOFF2 contains all used icon ligatures without modifying it:
  python3 scripts/subset_material_symbols.py --check

Requirements:
  pip install fonttools brotli
"""
from __future__ import annotations

import argparse
import glob
import os
import re
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Set, Tuple

PROJECT_DIR = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = PROJECT_DIR / "stitch_spatialops_flightdeck_dashboard"
DEFAULT_FONT_PATH = DASHBOARD_DIR / "assets" / "fonts" / "font_fd19e771c0.woff2"

# Matches <span class="... material-symbols-outlined ...">icon_name</span>
_HTML_JS_ICON_RE = re.compile(
    r"material-symbols-(?:outlined|rounded|sharp)[^>]*>\s*([a-z0-9_]+)\s*<",
    re.MULTILINE,
)
# Matches .querySelector('.material-symbols-outlined').textContent = 'icon_name'
_JS_TEXTCONTENT_RE = re.compile(
    r"material-symbols-(?:outlined|rounded|sharp)[^\n;]*\.textContent\s*=\s*['\"]([a-z0-9_]+)['\"]",
)


def collect_used_icons(dashboard_dir: Path = DASHBOARD_DIR) -> List[str]:
    """Scan all dashboard HTML and JS files for Material Symbols ligature names."""
    icons: Set[str] = set()
    scan_paths = sorted(
        glob.glob(str(dashboard_dir / "**" / "*.html"), recursive=True)
        + glob.glob(str(dashboard_dir / "assets" / "*.js"))
    )
    for path in scan_paths:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
        for match in _HTML_JS_ICON_RE.finditer(text):
            icons.add(match.group(1).strip())
        for match in _JS_TEXTCONTENT_RE.finditer(text):
            icons.add(match.group(1).strip())
    return sorted(icons)


def verify_ligatures_in_font(font_path: Path, icons: Iterable[str]) -> Tuple[bool, List[str]]:
    """
    Verify that every icon ligature name resolves through the font's cmap + GSUB
    LigatureSubst lookups.
    """
    from fontTools.ttLib import TTFont

    font = TTFont(str(font_path))
    try:
        cmap: Dict[int, str] = font.getBestCmap() or {}
        if "GSUB" not in font:
            return False, list(icons)

        ligature_map: Dict[Tuple[str, ...], str] = {}
        gsub = font["GSUB"].table
        if gsub.LookupList:
            for lookup in gsub.LookupList.Lookup:
                for subtable in lookup.SubTable:
                    # ExtensionSubst (type 7) wraps the actual subtable in .ExtSubTable
                    actual = getattr(subtable, "ExtSubTable", subtable)
                    ligs = getattr(actual, "ligatures", None)
                    if not ligs:
                        continue
                    for first_glyph, lig_list in ligs.items():
                        for lig in lig_list:
                            seq = (first_glyph, *lig.Component)
                            ligature_map[seq] = lig.LigGlyph

        missing: List[str] = []
        for icon in icons:
            glyph_seq: List[str] = []
            for ch in icon:
                g = cmap.get(ord(ch))
                if not g:
                    glyph_seq = []
                    break
                glyph_seq.append(g)
            if not glyph_seq or tuple(glyph_seq) not in ligature_map:
                missing.append(icon)
        return len(missing) == 0, missing
    finally:
        font.close()


def subset_font(source_path: Path, output_path: Path, icons: List[str]) -> Tuple[int, int]:
    """
    Subset source_path WOFF2 to ONLY the glyphs and GSUB ligatures needed for `icons`.

    Material Symbols maps lowercase ASCII strings (e.g. 'rocket_launch') to icon glyphs
    via GSUB LigatureSubst. Standard pyftsubset closure over ASCII characters would pull
    in all ~3,500 icons whose names use those letters, so we first prune GSUB ligature
    entries to the exact target icon sequences, then run fontTools Subsetter to drop all
    unreferenced glyphs and compress to WOFF2.
    """
    from fontTools.subset import Options, Subsetter
    from fontTools.ttLib import TTFont

    if not icons:
        raise ValueError("No Material Symbols icons discovered; refusing to subset to empty set.")

    before_bytes = source_path.stat().st_size
    tmp_out = output_path.with_suffix(".woff2.tmp")

    font = TTFont(str(source_path))
    try:
        cmap: Dict[int, str] = font.getBestCmap() or {}
        target_seqs: Set[Tuple[str, ...]] = set()
        used_chars: Set[str] = set()
        for icon in icons:
            seq: List[str] = []
            for ch in icon:
                g = cmap.get(ord(ch))
                if not g:
                    raise RuntimeError(f"Character {ch!r} from icon {icon!r} not in font cmap")
                seq.append(g)
                used_chars.add(ch)
            target_seqs.add(tuple(seq))

        # Prune GSUB LigatureSubst subtables to ONLY the target icon ligature sequences
        if "GSUB" in font and font["GSUB"].table.LookupList:
            for lookup in font["GSUB"].table.LookupList.Lookup:
                for subtable in lookup.SubTable:
                    actual = getattr(subtable, "ExtSubTable", subtable)
                    ligs = getattr(actual, "ligatures", None)
                    if not ligs:
                        continue
                    new_ligs: Dict[str, list] = {}
                    for first_glyph, lig_list in ligs.items():
                        kept = [
                            lig
                            for lig in lig_list
                            if (first_glyph, *lig.Component) in target_seqs
                        ]
                        if kept:
                            new_ligs[first_glyph] = kept
                    actual.ligatures = new_ligs

        options = Options()
        options.flavor = "woff2"
        options.layout_features = ["liga", "rlig"]
        options.hinting = False
        options.desubroutinize = True

        subsetter = Subsetter(options=options)
        subsetter.populate(text="".join(sorted(used_chars)))
        subsetter.subset(font)
        font.save(str(tmp_out))
    finally:
        font.close()

    raw = tmp_out.read_bytes()
    if raw[:4] != b"wOF2":
        tmp_out.unlink(missing_ok=True)
        raise RuntimeError(f"Subset output does not have valid wOF2 magic bytes: {raw[:4]!r}")
    if len(raw) <= 1000:
        tmp_out.unlink(missing_ok=True)
        raise RuntimeError(f"Subset output unexpectedly small ({len(raw)} bytes)")

    ok, missing = verify_ligatures_in_font(tmp_out, icons)
    if not ok:
        tmp_out.unlink(missing_ok=True)
        raise RuntimeError(f"Subsetted font is missing {len(missing)} icon ligature(s): {missing}")

    os.replace(tmp_out, output_path)
    return before_bytes, len(raw)


def main() -> int:
    parser = argparse.ArgumentParser(description="Subset Material Symbols Outlined WOFF2 to used icons.")
    parser.add_argument("--source", type=Path, default=DEFAULT_FONT_PATH, help="Source WOFF2 font path")
    parser.add_argument("--output", type=Path, default=DEFAULT_FONT_PATH, help="Destination WOFF2 font path")
    parser.add_argument("--check", action="store_true", help="Verify ligatures without modifying the font")
    args = parser.parse_args()

    icons = collect_used_icons(DASHBOARD_DIR)
    print(f"[subset-fonts] Discovered {len(icons)} unique Material Symbols icons.")

    if args.check:
        raw = args.output.read_bytes()
        assert raw[:4] == b"wOF2", "Invalid wOF2 header"
        assert len(raw) > 1000, f"Font too small: {len(raw)} bytes"
        ok, missing = verify_ligatures_in_font(args.output, icons)
        if not ok:
            print(f"[subset-fonts] FAIL: missing ligatures: {missing}", file=sys.stderr)
            return 1
        print(f"[subset-fonts] PASS: {args.output.name} ({len(raw):,} bytes) maps all {len(icons)} icons.")
        return 0

    before, after = subset_font(args.source, args.output, icons)
    saved = before - after
    pct = (saved / before * 100.0) if before else 0.0
    print(
        f"[subset-fonts] Subsetted {args.output.name}: "
        f"{before:,} -> {after:,} bytes (saved {saved:,} bytes, {pct:.1f}% reduction; {len(icons)} icons verified)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
