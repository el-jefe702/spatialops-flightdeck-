"""Shared stdlib-only SVG XML allowlist sanitizer for backend upload workflows."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

_SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", _SVG_NS)

# Strict SVG allowlist: explicitly excludes <script>, <foreignObject>, <use>, <image>,
# <iframe>, <object>, <embed>, <style>, <animate*>, <set>, <a>.
_SAFE_SVG_TAGS: dict[str, str] = {
    "svg": "svg",
    "g": "g",
    "rect": "rect",
    "circle": "circle",
    "ellipse": "ellipse",
    "line": "line",
    "polyline": "polyline",
    "polygon": "polygon",
    "path": "path",
    "text": "text",
    "tspan": "tspan",
    "title": "title",
    "desc": "desc",
    "defs": "defs",
    "clippath": "clipPath",
    "lineargradient": "linearGradient",
    "radialgradient": "radialGradient",
    "stop": "stop",
    "pattern": "pattern",
    "marker": "marker",
    "symbol": "symbol",
}

_SAFE_SVG_ATTRS: frozenset[str] = frozenset({
    "id", "class", "viewbox", "width", "height",
    "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry",
    "d", "points", "transform", "preserveaspectratio",
    "fill", "fill-opacity", "fill-rule",
    "stroke", "stroke-width", "stroke-opacity", "stroke-linecap",
    "stroke-linejoin", "stroke-dasharray", "stroke-dashoffset", "stroke-miterlimit",
    "opacity", "visibility", "display", "vector-effect", "shape-rendering",
    "font-family", "font-size", "font-weight", "font-style",
    "text-anchor", "dominant-baseline", "dx", "dy", "letter-spacing",
    "role", "aria-label", "aria-hidden",
    "offset", "stop-color", "stop-opacity",
    "gradientunits", "gradienttransform", "spreadmethod", "fx", "fy",
    "markerwidth", "markerheight", "refx", "refy", "orient", "markerunits",
    "patternunits",
})

_SAFE_SVG_ATTR_CANONICAL: dict[str, str] = {
    "viewbox": "viewBox",
    "preserveaspectratio": "preserveAspectRatio",
    "gradientunits": "gradientUnits",
    "gradienttransform": "gradientTransform",
    "spreadmethod": "spreadMethod",
    "markerwidth": "markerWidth",
    "markerheight": "markerHeight",
    "refx": "refX",
    "refy": "refY",
    "markerunits": "markerUnits",
    "patternunits": "patternUnits",
}

_UNSAFE_XML_DECL_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY|ELEMENT|ATTLIST)\b", re.IGNORECASE)
_XML_PROLOG_RE = re.compile(r"^\s*<\?xml(?=\s)[^>]*\?>\s*", re.IGNORECASE)
_UNSAFE_ATTR_VAL_RE = re.compile(
    r"(?:javascript|vbscript|data|http|https|file|ftp)\s*:|expression\s*\(|url\s*\(|@import",
    re.IGNORECASE,
)


def _split_xml_tag(tag: Any) -> tuple[str, str]:
    if not isinstance(tag, str):
        return "", ""
    if tag.startswith("{"):
        end = tag.find("}")
        if end != -1:
            return tag[1:end], tag[end + 1:]
    return "", tag


def _sanitize_svg_element(elem: ET.Element) -> ET.Element | None:
    ns, local = _split_xml_tag(elem.tag)
    if ns not in ("", _SVG_NS):
        return None
    canonical_tag = _SAFE_SVG_TAGS.get(local.lower())
    if not canonical_tag:
        return None

    clean_attrs: dict[str, str] = {}
    for attr_name, attr_val in elem.attrib.items():
        attr_ns, attr_local = _split_xml_tag(attr_name)
        if attr_ns:
            continue
        lower_attr = attr_local.lower()
        if not lower_attr or lower_attr.startswith("on") or lower_attr not in _SAFE_SVG_ATTRS:
            continue
        val_str = str(attr_val or "")
        compact_val = re.sub(r"[\x00-\x20]+", "", val_str)
        if _UNSAFE_ATTR_VAL_RE.search(compact_val):
            continue
        out_name = _SAFE_SVG_ATTR_CANONICAL.get(lower_attr, lower_attr)
        clean_attrs[out_name] = val_str

    clean_el = ET.Element(f"{{{_SVG_NS}}}{canonical_tag}", clean_attrs)
    if elem.text is not None:
        clean_el.text = elem.text
    for child in elem:
        clean_child = _sanitize_svg_element(child)
        if clean_child is not None:
            if child.tail is not None:
                clean_child.tail = child.tail
            clean_el.append(clean_child)
    return clean_el


def sanitize_svg(raw_svg: str) -> str:
    """Parse and sanitize SVG XML, keeping only safe geometric/text elements and non-event attributes."""
    if not isinstance(raw_svg, str):
        raise ValueError("SVG content must be a UTF-8 string")
    text = raw_svg.lstrip("\ufeff").strip()
    if not text:
        raise ValueError("SVG content is empty")
    if _UNSAFE_XML_DECL_RE.search(text):
        raise ValueError("SVG XML declarations (DOCTYPE/ENTITY/ELEMENT/ATTLIST) are not allowed")
    text = _XML_PROLOG_RE.sub("", text, count=1)
    if "<?" in text:
        raise ValueError("SVG processing instructions are not allowed")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"Malformed SVG XML: {exc}") from exc

    ns, local = _split_xml_tag(root.tag)
    if ns not in ("", _SVG_NS) or local.lower() != "svg":
        raise ValueError("Root element must be <svg>")

    clean_root = _sanitize_svg_element(root)
    if clean_root is None:
        raise ValueError("Root element must be <svg>")
    return ET.tostring(clean_root, encoding="unicode")
