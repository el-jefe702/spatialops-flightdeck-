"""Unit tests for offline encoding and text-hygiene checks in scripts/check_encoding.py."""

from __future__ import annotations

import importlib.util
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "scripts" / "check_encoding.py"


def _load_check_encoding():
    spec = importlib.util.spec_from_file_location("check_encoding_under_test", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_clean_files_and_empty_file_pass(tmp_path):
    mod = _load_check_encoding()
    py_file = tmp_path / "ok.py"
    py_file.write_text("x = 1\n", encoding="utf-8")
    json_file = tmp_path / "ok.json"
    json_file.write_text('{"ok": true}\n', encoding="utf-8")
    txt_file = tmp_path / "notes.md"
    txt_file.write_text("# Heading\n\nClean line.\n", encoding="utf-8")
    empty_file = tmp_path / "empty.txt"
    empty_file.write_bytes(b"")

    errors = mod.check_paths([py_file, json_file, txt_file, empty_file], root=tmp_path)
    assert errors == []


def test_detects_utf8_bom_and_parse_errors(tmp_path):
    mod = _load_check_encoding()
    bom_file = tmp_path / "bom.txt"
    bom_file.write_bytes(b"\xef\xbb\xbfhello\n")
    bad_py = tmp_path / "bad.py"
    bad_py.write_text("def broken(:\n", encoding="utf-8")
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{invalid json}\n", encoding="utf-8")

    errors = mod.check_paths([bom_file, bad_py, bad_json], root=tmp_path)
    assert any("UTF-8 BOM detected: bom.txt" in err for err in errors)
    assert any("Python ast.parse() failed for bad.py" in err for err in errors)
    assert any("JSON json.loads() failed for bad.json" in err for err in errors)


def test_detects_trailing_whitespace_spaces_and_tabs(tmp_path):
    mod = _load_check_encoding()
    sample = tmp_path / "ws.py"
    sample.write_text("a = 1  \nb = 2\nc = 3\t\n", encoding="utf-8")

    errors = mod.check_paths([sample], root=tmp_path)
    assert "Trailing whitespace detected: ws.py:1" in errors
    assert "Trailing whitespace detected: ws.py:3" in errors
    assert len(errors) == 2


def test_detects_missing_eof_newline(tmp_path):
    mod = _load_check_encoding()
    sample = tmp_path / "no_eof.yml"
    sample.write_bytes(b"name: CI")

    errors = mod.check_paths([sample], root=tmp_path)
    assert errors == ["Missing trailing newline at EOF: no_eof.yml"]


def test_detects_merge_conflict_markers(tmp_path):
    mod = _load_check_encoding()
    sample = tmp_path / "conflict.txt"
    content = (
        "before\n"
        + ("<" * 7) + " HEAD\n"
        + "ours\n"
        + ("|" * 7) + " base\n"
        + "ancestor\n"
        + ("=" * 7) + "\n"
        + "theirs\n"
        + (">" * 7) + " feature\n"
    )
    sample.write_text(content, encoding="utf-8")

    errors = mod.check_paths([sample], root=tmp_path)
    assert "Merge conflict marker detected: conflict.txt:2" in errors
    assert "Merge conflict marker detected: conflict.txt:4" in errors
    assert "Merge conflict marker detected: conflict.txt:6" in errors
    assert "Merge conflict marker detected: conflict.txt:8" in errors
    assert len(errors) == 4


def test_skips_binary_files_for_hygiene_checks(tmp_path):
    mod = _load_check_encoding()
    png_like = tmp_path / "logo.png"
    png_like.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR   ")
    non_utf8 = tmp_path / "raw.bin"
    non_utf8.write_bytes(b"\xff\xfe\xfa\xfb   ")

    errors = mod.check_paths([png_like, non_utf8], root=tmp_path)
    assert errors == []


def test_skips_vendor_and_fonts_assets_for_hygiene_checks(tmp_path):
    mod = _load_check_encoding()
    vendor_dir = tmp_path / "stitch_spatialops_flightdeck_dashboard" / "assets" / "vendor"
    fonts_dir = tmp_path / "stitch_spatialops_flightdeck_dashboard" / "assets" / "fonts"
    vendor_dir.mkdir(parents=True)
    fonts_dir.mkdir(parents=True)

    vendor_css = vendor_dir / "tailwind.min.css"
    vendor_css.write_text(".a{color:red}   ", encoding="utf-8")
    font_meta = fonts_dir / "font.css"
    font_meta.write_text("@font-face{}  ", encoding="utf-8")

    errors = mod.check_paths([vendor_css, font_meta], root=tmp_path)
    assert errors == []

    # Absolute paths without root must also respect vendor/fonts exclusions
    errors_no_root = mod.check_paths([vendor_css, font_meta], root=None)
    assert errors_no_root == []


def test_main_cli_exit_codes(tmp_path, capsys):
    mod = _load_check_encoding()
    clean = tmp_path / "clean.txt"
    clean.write_text("ok\n", encoding="utf-8")
    dirty = tmp_path / "dirty.txt"
    dirty.write_text("trailing   ", encoding="utf-8")

    assert mod.main([str(clean)]) == 0
    captured = capsys.readouterr()
    assert "Encoding check passed" in captured.out

    assert mod.main([str(dirty)]) == 1
    captured = capsys.readouterr()
    assert "Trailing whitespace detected" in captured.err
    assert "Missing trailing newline at EOF" in captured.err
