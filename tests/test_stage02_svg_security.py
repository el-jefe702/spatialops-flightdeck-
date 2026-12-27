"""Regression tests for Stage 02 SVG escaping, upload sanitization, size limits, and CSP sandboxing."""
from __future__ import annotations

import base64
import io
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import db  # noqa: E402
from backend import routes_get  # noqa: E402
from backend import routes_stage02  # noqa: E402


class _DummyHandler:
    def __init__(self, path: str = "") -> None:
        self.path = path
        self.headers: dict[str, str] = {"X-Tenant-Id": "internal"}
        self.status_code: int = 0
        self.headers_out: dict[str, str] = {}
        self.json_body: Any = None
        self.wfile = io.BytesIO()

    def _send_json(self, code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = code
        self.json_body = payload

    def send_response(self, code: int) -> None:
        self.status_code = code

    def send_header(self, k: str, v: str) -> None:
        self.headers_out[k] = v

    def end_headers(self) -> None:
        pass

    def _ollama_generate(self, *args: Any, **kwargs: Any) -> tuple[str, str]:
        return "", "fallback"


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.init_db()
    db.seed_demo_matter()
    return data_dir


@pytest.mark.parametrize(
    ("entity", "intake_summary"),
    [
        ("SLCreations", "Laser-cut walnut jewelry tree stand"),
        ("SpatialOps", "Parametric enclosure bracket"),
    ],
)
def test_stage02_generate_escapes_nickname_in_svg_both_branches(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    entity: str,
    intake_summary: str,
) -> None:
    """Path A: quotes and angle brackets in nickname are XML-escaped in generated SVGs."""
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    poisoned_nick = 'test" data-canary="svg-attr-breakout"><script>alert(1)</script>'
    state = db.update_state(
        "internal",
        {
            "entity": entity,
            "nickname": poisoned_nick,
            "intake_summary": intake_summary,
            "gates": {"03-m1": "APPROVED"},
        },
        allow_quote_approval=True,
    )
    mid = state["matter_id"]

    h_gen = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(h_gen, "/api/stage02/generate", {"matter_id": mid, "kind": "cad"})
    assert h_gen.status_code == 200
    svg_files = [f for f in h_gen.json_body["generated"] if f.endswith(".svg")]
    assert len(svg_files) == 1
    svg_name = svg_files[0]

    svg_text = (data_dir / "tenants" / "internal" / mid / svg_name).read_text(encoding="utf-8")
    assert 'aria-label="test" data-canary=' not in svg_text
    assert "<script>" not in svg_text
    assert "&quot; data-canary=&quot;svg-attr-breakout&quot;&gt;&lt;script&gt;" in svg_text

    # Must parse as valid XML with no injected attributes or script elements
    root = ET.fromstring(svg_text)
    assert "data-canary" not in root.attrib
    assert not any(el.tag.lower().endswith("script") for el in root.iter())

    # Serving generated SVG via GET /api/stage02/file applies strict CSP sandbox
    h_get = _DummyHandler(f"/api/stage02/file?matter_id={mid}&name={urllib.parse.quote(svg_name)}")
    routes_get.handle_get(h_get, send_body=True)
    assert h_get.status_code == 200
    assert h_get.headers_out.get("Content-Type") == "image/svg+xml"
    assert h_get.headers_out.get("Content-Disposition", "").startswith("inline;")
    assert h_get.headers_out.get("Content-Security-Policy") == "sandbox; default-src 'none'"
    assert h_get.headers_out.get("X-Content-Type-Options") == "nosniff"


@pytest.mark.parametrize(
    ("entity", "intake_summary"),
    [
        ("SLCreations", "Laser-cut walnut jewelry tree stand"),
        ("SpatialOps", "Parametric enclosure bracket"),
    ],
)
def test_stage02_revise_escapes_nickname_and_feedback_in_svg(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    entity: str,
    intake_summary: str,
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    poisoned_nick = 'nick" onload="alert(1)<&>'
    poisoned_feedback = 'Make it taller & "wider" <script>alert(2)</script>'
    state = db.update_state(
        "internal",
        {
            "entity": entity,
            "nickname": poisoned_nick,
            "intake_summary": intake_summary,
            "gates": {"03-m1": "APPROVED"},
        },
        allow_quote_approval=True,
    )
    mid = state["matter_id"]

    h_rev = _DummyHandler("/api/stage02/revise")
    routes_stage02.handle_post_stage02(
        h_rev,
        "/api/stage02/revise",
        {"matter_id": mid, "feedback": poisoned_feedback},
    )
    assert h_rev.status_code == 200
    svg_files = [f for f in h_rev.json_body["generated"] if f.endswith(".svg")]
    assert len(svg_files) == 1
    svg_text = (data_dir / "tenants" / "internal" / mid / svg_files[0]).read_text(encoding="utf-8")

    assert 'onload="alert(1)' not in svg_text
    assert "<script>" not in svg_text
    assert "&quot;" in svg_text
    assert "&lt;script&gt;" in svg_text

    root = ET.fromstring(svg_text)
    assert "onload" not in root.attrib
    assert not any(el.tag.lower().endswith("script") for el in root.iter())


def test_stage02_save_sanitizes_svg_uploads_content_and_base64(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Path B: unsafe elements/attributes in uploaded SVGs are stripped for both text and base64."""
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    mid = db.get_state("internal")["matter_id"]
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)

    unsafe_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" '
        'data-canary="uploaded-svg" onload="alert(1)">'
        "<script>alert(1)</script>"
        '<foreignObject width="50" height="50"><body xmlns="http://www.w3.org/1999/xhtml">'
        '<img src="x" onerror="alert(2)"/></body></foreignObject>'
        '<a href="javascript:alert(3)"><rect width="5" height="5"/></a>'
        '<rect x="1" y="2" width="10" height="10" fill="#00F2FF" onclick="alert(4)"/>'
        '<text x="5" y="20">Safe Label</text>'
        "</svg>"
    )

    # 1. Text content upload
    h_text = _DummyHandler("/api/stage02/save")
    routes_stage02.handle_post_stage02(
        h_text,
        "/api/stage02/save",
        {"matter_id": mid, "name": "canary_upload.svg", "content": unsafe_svg},
    )
    assert h_text.status_code == 200
    saved_text = (data_dir / "tenants" / "internal" / mid / "canary_upload.svg").read_text(encoding="utf-8")
    assert "data-canary" not in saved_text
    assert "onload" not in saved_text
    assert "onclick" not in saved_text
    assert "script" not in saved_text.lower()
    assert "foreignobject" not in saved_text.lower()
    assert "javascript:" not in saved_text.lower()
    assert "Safe Label" in saved_text
    root = ET.fromstring(saved_text)
    rects = [el for el in root.iter() if el.tag.endswith("rect")]
    assert len(rects) == 1
    assert rects[0].attrib.get("width") == "10"
    assert rects[0].attrib.get("fill") == "#00F2FF"

    # 2. Base64 data URI upload
    b64_payload = "data:image/svg+xml;base64," + base64.b64encode(unsafe_svg.encode("utf-8")).decode("ascii")
    h_b64 = _DummyHandler("/api/stage02/save")
    routes_stage02.handle_post_stage02(
        h_b64,
        "/api/stage02/save",
        {"matter_id": mid, "name": "canary_b64.svg", "base64_data": b64_payload},
    )
    assert h_b64.status_code == 200
    saved_b64 = (data_dir / "tenants" / "internal" / mid / "canary_b64.svg").read_text(encoding="utf-8")
    assert "data-canary" not in saved_b64
    assert "onload" not in saved_b64
    assert "script" not in saved_b64.lower()
    assert "Safe Label" in saved_b64


@pytest.mark.parametrize(
    "bad_svg",
    [
        "",
        "not xml at all <<<",
        "<html><body><script>alert(1)</script></body></html>",
        '<!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><svg>&xxe;</svg>',
        '<?xml-stylesheet type="text/xsl" href="evil.xsl"?><svg/>',
    ],
)
def test_stage02_save_rejects_malformed_or_non_svg_uploads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bad_svg: str
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = db.get_state("internal")["matter_id"]
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)

    h = _DummyHandler("/api/stage02/save")
    routes_stage02.handle_post_stage02(
        h,
        "/api/stage02/save",
        {"matter_id": mid, "name": "bad.svg", "content": bad_svg},
    )
    assert h.status_code == 400
    assert h.json_body["error"] == "invalid_svg"


def test_stage02_save_enforces_upload_size_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = db.get_state("internal")["matter_id"]
    db.update_state("internal", {"matter_id": mid, "gates": {"03-m1": "APPROVED"}}, allow_quote_approval=True)
    monkeypatch.setattr(routes_stage02, "MAX_STAGE02_UPLOAD_BYTES", 64)

    # Oversized text content -> 413
    h_txt = _DummyHandler("/api/stage02/save")
    routes_stage02.handle_post_stage02(
        h_txt,
        "/api/stage02/save",
        {"matter_id": mid, "name": "big.md", "content": "A" * 65},
    )
    assert h_txt.status_code == 413
    assert h_txt.json_body["error"] == "file_too_large"
    assert h_txt.json_body["max_bytes"] == 64

    # Oversized base64 payload -> 413
    h_b64 = _DummyHandler("/api/stage02/save")
    routes_stage02.handle_post_stage02(
        h_b64,
        "/api/stage02/save",
        {
            "matter_id": mid,
            "name": "big.png",
            "base64_data": base64.b64encode(b"\x89PNG" + b"0" * 80).decode("ascii"),
        },
    )
    assert h_b64.status_code == 413
    assert h_b64.json_body["error"] == "file_too_large"


def test_stage02_generated_svg_round_trips_through_save_and_raw_and_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Operators editing generated SVGs in Stage 02 UI continue to work with raw=1, save, inline, and download=1."""
    _init_temp_db(monkeypatch, tmp_path)
    state = db.update_state(
        "internal",
        {
            "entity": "SLCreations",
            "nickname": "Walnut Jewelry Tree",
            "intake_summary": "Laser-cut walnut jewelry tree",
            "gates": {"03-m1": "APPROVED"},
        },
        allow_quote_approval=True,
    )
    mid = state["matter_id"]

    h_gen = _DummyHandler("/api/stage02/generate")
    routes_stage02.handle_post_stage02(h_gen, "/api/stage02/generate", {"matter_id": mid, "kind": "cad"})
    assert h_gen.status_code == 200
    svg_name = next(f for f in h_gen.json_body["generated"] if f.endswith(".svg"))

    # raw=1 returns JSON for the Stage 02 inline text editor
    h_raw = _DummyHandler(f"/api/stage02/file?matter_id={mid}&name={urllib.parse.quote(svg_name)}&raw=1")
    routes_get.handle_get(h_raw, send_body=True)
    assert h_raw.status_code == 200
    assert h_raw.json_body["name"] == svg_name
    raw_svg = h_raw.json_body["content"]
    assert "<svg" in raw_svg

    # Saving the generated SVG back via /api/stage02/save succeeds and keeps geometry/text
    h_save = _DummyHandler("/api/stage02/save")
    routes_stage02.handle_post_stage02(
        h_save,
        "/api/stage02/save",
        {"matter_id": mid, "name": svg_name, "content": raw_svg},
    )
    assert h_save.status_code == 200

    # download=1 returns attachment with CSP sandbox + nosniff
    h_dl = _DummyHandler(f"/api/stage02/file?matter_id={mid}&name={urllib.parse.quote(svg_name)}&download=1")
    routes_get.handle_get(h_dl, send_body=True)
    assert h_dl.status_code == 200
    assert h_dl.headers_out.get("Content-Disposition", "").startswith("attachment;")
    assert h_dl.headers_out.get("Content-Security-Policy") == "sandbox; default-src 'none'"
    assert h_dl.headers_out.get("X-Content-Type-Options") == "nosniff"
    assert b"PANEL A" in h_dl.wfile.getvalue()


@pytest.mark.parametrize(
    "bad_svg",
    [
        '<svg xmlns="http://www.w3.org/1999/xhtml"><rect width="10" height="10"/></svg>',
        '<?xml version="1.0"?><?xml-stylesheet type="text/xsl" href="evil.xsl"?><svg xmlns="http://www.w3.org/2000/svg"/>',
    ],
)
def test_stage02_sanitize_svg_rejects_non_svg_namespace_and_processing_instructions(bad_svg: str) -> None:
    with pytest.raises(ValueError):
        routes_stage02.sanitize_svg(bad_svg)


def test_stage02_sanitize_svg_strips_control_char_obfuscated_and_external_url_schemes() -> None:
    svg_payload = (
        '\ufeff<?xml version="1.0" encoding="UTF-8"?>'
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:custom="https://evil.example/ns" '
        'viewBox="0 0 100 100" custom:id="drop-me">'
        '<custom:rect width="5" height="5"/>'
        '<rect id="r1" width="10" height="10" '
        'fill="java&#x09;script:alert(1)" '
        'stroke="ht&#x0a;tp://evil.example/a" '
        'aria-label="https://evil.example/b" '
        'class="file:///etc/passwd" '
        'font-family="ftp://evil.example/font" '
        'transform="@im&#x0d;port url(x)"/>'
        '<circle cx="12" cy="12" r="6" fill="#00F2FF" stroke-miterlimit="4" visibility="visible"/>'
        "</svg>"
    )
    cleaned = routes_stage02.sanitize_svg(svg_payload)
    lowered = cleaned.lower()
    for forbidden in ("evil.example", "javascript", "file:", "ftp:", "@import", "drop-me"):
        assert forbidden not in lowered

    root = ET.fromstring(cleaned)
    rects = [el for el in root.iter() if el.tag.endswith("rect")]
    assert len(rects) == 1
    assert rects[0].attrib == {"id": "r1", "width": "10", "height": "10"}
    circles = [el for el in root.iter() if el.tag.endswith("circle")]
    assert len(circles) == 1
    assert circles[0].attrib.get("fill") == "#00F2FF"
    assert circles[0].attrib.get("stroke-miterlimit") == "4"
    assert circles[0].attrib.get("visibility") == "visible"
