#!/usr/bin/env python3
"""
Pure standard-library WCAG 2.2 color parsing, blending, luminance, and contrast helpers.

Shared by backend/brand_publisher.py and backend/whitelabel/engine.py so studio
previews and static tenant publishing evaluate identical unrounded WCAG 2.2
contrast ratios with zero circular-import risk.
"""
from __future__ import annotations

from collections.abc import Sequence
import re

_HEX_6_RE = re.compile(r"^[0-9a-fA-F]{6}$")
_HEX_3_RE = re.compile(r"^[0-9a-fA-F]{3}$")

DEFAULT_CONTRAST_SURFACES: tuple[tuple[int, int, int], ...] = (
    (15, 23, 42),   # #0F172A
    (30, 41, 59),   # #1E293B
)


def parse_hex_rgb(hex_color: str) -> tuple[int, int, int] | None:
    """Parse a 3- or 6-digit hex color string into an (R, G, B) tuple, or None if invalid."""
    if not isinstance(hex_color, str):
        return None
    cleaned = hex_color.strip().lstrip("#")
    if _HEX_6_RE.fullmatch(cleaned):
        return (
            int(cleaned[0:2], 16),
            int(cleaned[2:4], 16),
            int(cleaned[4:6], 16),
        )
    if _HEX_3_RE.fullmatch(cleaned):
        return (
            int(cleaned[0], 16) * 17,
            int(cleaned[1], 16) * 17,
            int(cleaned[2], 16) * 17,
        )
    return None


def rgb_to_hex(rgb: tuple[float | int, float | int, float | int]) -> str:
    """Format an (R, G, B) tuple as an uppercase #RRGGBB hex string."""
    r = max(0, min(255, int(round(rgb[0]))))
    g = max(0, min(255, int(round(rgb[1]))))
    b = max(0, min(255, int(round(rgb[2]))))
    return f"#{r:02X}{g:02X}{b:02X}"


def blend_rgb(
    source: tuple[int, int, int],
    target: tuple[int, int, int],
    factor: float,
) -> tuple[int, int, int]:
    """Linearly blend two 8-bit RGB tuples by factor clamped to [0.0, 1.0]."""
    w = max(0.0, min(1.0, float(factor)))
    return (
        max(0, min(255, round(source[0] + (target[0] - source[0]) * w))),
        max(0, min(255, round(source[1] + (target[1] - source[1]) * w))),
        max(0, min(255, round(source[2] + (target[2] - source[2]) * w))),
    )


def mix_hex(hex_a: str, hex_b: str, weight_b: float) -> str:
    """Blend two hex colors by weight_b in [0.0, 1.0] and return uppercase #RRGGBB."""
    rgb_a = parse_hex_rgb(hex_a)
    if rgb_a is None:
        raise ValueError(f"Invalid hex color: {hex_a!r}")
    rgb_b = parse_hex_rgb(hex_b)
    if rgb_b is None:
        raise ValueError(f"Invalid hex color: {hex_b!r}")
    return rgb_to_hex(blend_rgb(rgb_a, rgb_b, weight_b))


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    """Compute WCAG 2.2 relative luminance for an 8-bit sRGB color tuple."""
    channels: list[float] = []
    for channel in rgb:
        srgb = max(0, min(255, int(channel))) / 255.0
        if srgb <= 0.04045:
            channels.append(srgb / 12.92)
        else:
            channels.append(((srgb + 0.055) / 1.055) ** 2.4)
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast_ratio(
    fg_rgb: tuple[int, int, int],
    bg_rgb: tuple[int, int, int],
    *,
    round_digits: int | None = None,
) -> float:
    """Compute WCAG 2.2 contrast ratio between two 8-bit sRGB colors (range 1.0 to 21.0).

    Returns the unrounded ratio by default so pass/fail threshold checks remain exact.
    Pass round_digits (e.g., 2) only for display or serialized report fields.
    """
    lum_fg = relative_luminance(fg_rgb)
    lum_bg = relative_luminance(bg_rgb)
    lighter = max(lum_fg, lum_bg)
    darker = min(lum_fg, lum_bg)
    ratio = (lighter + 0.05) / (darker + 0.05)
    if round_digits is not None:
        return round(ratio, round_digits)
    return ratio


def ensure_aa_contrast(
    source_hex: str,
    surfaces: Sequence[str],
    *,
    min_ratio: float = 4.5,
    fallback_hex: str = "",
) -> str:
    """Return a deterministic hex color achieving >= min_ratio contrast against all surfaces.

    Preserves the source hex when it already passes; otherwise deterministically
    lightens toward #FFFFFF or darkens toward #000000 to preserve hue fidelity.
    Falls back to fallback_hex (e.g. masthead_text) or #FFFFFF / #000000 / #767676
    when clamping cannot achieve min_ratio across all surfaces.
    """
    parsed_surfaces = [
        rgb for surface in surfaces if (rgb := parse_hex_rgb(surface)) is not None
    ]
    surface_rgbs = tuple(parsed_surfaces) if parsed_surfaces else DEFAULT_CONTRAST_SURFACES

    def _min_contrast(rgb: tuple[int, int, int]) -> float:
        return min(contrast_ratio(rgb, bg) for bg in surface_rgbs)

    source_rgb = parse_hex_rgb(source_hex)
    if source_rgb is not None:
        if _min_contrast(source_rgb) >= min_ratio:
            return rgb_to_hex(source_rgb)

        best_step: int | None = None
        best_rgb: tuple[int, int, int] | None = None
        steps = 200
        for target in ((255, 255, 255), (0, 0, 0)):
            for step in range(1, steps + 1):
                if best_step is not None and step >= best_step:
                    break
                candidate = blend_rgb(source_rgb, target, step / steps)
                if _min_contrast(candidate) >= min_ratio:
                    best_step = step
                    best_rgb = candidate
                    break
        if best_rgb is not None:
            return rgb_to_hex(best_rgb)

    fallback_rgb = parse_hex_rgb(fallback_hex)
    if fallback_rgb is not None and _min_contrast(fallback_rgb) >= min_ratio:
        return rgb_to_hex(fallback_rgb)

    neutral_candidates: list[tuple[int, int, int]] = [
        (255, 255, 255),
        (0, 0, 0),
        (118, 118, 118),  # #767676 passes 4.5:1 against both #000000 and #FFFFFF
    ]
    passing_neutrals = [c for c in neutral_candidates if _min_contrast(c) >= min_ratio]
    if passing_neutrals:
        best_neutral = max(passing_neutrals, key=_min_contrast)
        return rgb_to_hex(best_neutral)

    all_fallbacks: list[tuple[int, int, int]] = []
    if fallback_rgb is not None:
        all_fallbacks.append(fallback_rgb)
    all_fallbacks.extend(neutral_candidates)
    best_overall = max(
        all_fallbacks,
        key=lambda rgb: (_min_contrast(rgb), contrast_ratio(rgb, surface_rgbs[0])),
    )
    return rgb_to_hex(best_overall)
