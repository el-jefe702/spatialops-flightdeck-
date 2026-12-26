"""Regression tests for Stage 02 revision Spec/BOM carry-forward, overage fee sync, and Stage 02c/03 hydration."""
from __future__ import annotations

import csv
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))

import db  # noqa: E402
import doc_helpers  # noqa: E402
import integrations  # noqa: E402
import routes_stage02  # noqa: E402
import routes_stage02c_04  # noqa: E402

ASSETS_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "assets"
STAGE03_HTML = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard" / "stage_03_rev_invoicer_mode_1_mode_2" / "code.html"


class FakeHandler:
    def __init__(self) -> None:
        self.payload: Any = None
        self.status_code: int | None = None

    def _send_json(self, status_code: int, payload: Any, send_body: bool = True) -> None:
        self.status_code = status_code
        self.payload = payload

    @staticmethod
    def _ollama_generate(*args: Any, **kwargs: Any) -> tuple[str, str]:
        return "", "fallback"


def _init_temp_db(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    monkeypatch.setattr(db, "DATA_DIR", str(data_dir))
    monkeypatch.setattr(db, "DB_PATH", str(data_dir / "flightdeck.db"))
    db.reset_init_state()
    db.init_db()
    return data_dir


def _read_csv(path: Path) -> List[List[str]]:
    with path.open("r", encoding="utf-8", newline="") as f:
        return [r for r in csv.reader(f) if any(c.strip() for c in r)]


def _mock_typst(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        if len(cmd) >= 2 and cmd[1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1\n", stderr="")
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\n%mock\n")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", _fake_run)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "typst 0.15.1\n")

    def fake_check_call(cmd: list[str], *a: Any, **kw: Any) -> int:
        Path(cmd[-1]).write_bytes(b"%PDF-1.4\n%mock\n")
        return 0

    def fake_run(cmd: list[str], *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        if "--version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="typst 0.15.1\n", stderr="")
        if "compile" in cmd:
            Path(cmd[-1]).write_bytes(b"%PDF-1.4\n%mock\n")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "check_call", fake_check_call)
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(integrations, "create_gmail_draft", lambda payload, pdf_path: {"mode": "mock", "ok": True})


def test_resolve_matter_artifact_exact_and_highest_numeric_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261225-201"
    mdir = data_dir / mid
    mdir.mkdir(parents=True, exist_ok=True)

    # Absent returns None
    assert doc_helpers.resolve_matter_artifact(str(mdir), mid, "Spec", ".md", rev="v1.3") is None

    # Populate multiple revisions including v1.10 to verify numeric (not lexicographic) ordering
    f1 = mdir / f"{mid}_Spec_v1.1.md"
    f2 = mdir / f"{mid}_Spec_v1.2.md"
    f10 = mdir / f"{mid}_Spec_v1.10.md"
    f1.write_text("# v1.1", encoding="utf-8")
    f2.write_text("# v1.2", encoding="utf-8")
    f10.write_text("# v1.10", encoding="utf-8")

    # Exact hit returns exact file
    assert Path(doc_helpers.resolve_matter_artifact(str(mdir), mid, "Spec", ".md", rev="v1.2") or "") == f2
    # Missing exact rev falls back to highest numeric revision (v1.10 > v1.2 > v1.1)
    assert Path(doc_helpers.resolve_matter_artifact(str(mdir), mid, "Spec", ".md", rev="v1.11") or "") == f10


def test_stage02_revise_carries_forward_spec_bom_and_syncs_overages_without_double_charging(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261225-202"
    db.create_matter(
        mid,
        entity="SLCreations",
        nickname="Walnut Jewelry Tree",
        intake_summary="Laser-cut walnut jewelry tree stand with ring dish base",
    )
    db.update_state({"matter_id": mid, "gates": {"03-m1": "APPROVED"}})

    # Generate initial v1.1 Spec, BOM, SCAD, SVG
    gen = FakeHandler()
    routes_stage02.handle_post_stage02(gen, "/api/stage02/generate", {"matter_id": mid, "kind": "all"})
    assert gen.status_code == 200
    assert gen.payload["state"]["full_value_usd"] == 220.0
    assert gen.payload["state"]["quote_usd"] == 165.0

    mdir = data_dir / mid
    assert (mdir / f"{mid}_Spec_v1.1.md").is_file()
    assert (mdir / f"{mid}_BOM_Pricing_v1.1.csv").is_file()

    # Revision 1: v1.1 -> v1.2 (included revision, $0 overage)
    r1 = FakeHandler()
    routes_stage02.handle_post_stage02(
        r1,
        "/api/stage02/revise",
        {"matter_id": mid, "feedback": "Make branches fuller with extra earring hooks"},
    )
    assert r1.status_code == 200
    assert r1.payload["revision"] == "v1.2"
    assert r1.payload["revision_stats"]["rev_count"] == 1
    assert r1.payload["revision_stats"]["overage_count"] == 0
    assert r1.payload["revision_stats"]["extra_fee_usd"] == 0.0
    assert f"{mid}_Spec_v1.2.md" in r1.payload["generated"]
    assert f"{mid}_BOM_Pricing_v1.2.csv" in r1.payload["generated"]
    assert r1.payload["state"]["full_value_usd"] == 220.0
    assert r1.payload["state"]["quote_usd"] == 165.0

    spec_v12 = (mdir / f"{mid}_Spec_v1.2.md").read_text(encoding="utf-8")
    assert "## Revision Log" in spec_v12
    assert "Make branches fuller with extra earring hooks" in spec_v12

    bom_v12 = _read_csv(mdir / f"{mid}_BOM_Pricing_v1.2.csv")
    assert not any(r[0] == "Client Revision Overage" for r in bom_v12)
    assert bom_v12[-1] == ["Net Locked Quote Total", "TOTAL", "-", "-", "165.00"]

    # Revision 2: v1.2 -> v1.3 (+$40.00 overage)
    r2 = FakeHandler()
    routes_stage02.handle_post_stage02(
        r2,
        "/api/stage02/revise",
        {"matter_id": mid, "feedback": "Widen base dish to 148mm"},
    )
    assert r2.status_code == 200
    assert r2.payload["revision"] == "v1.3"
    assert r2.payload["revision_stats"]["rev_count"] == 2
    assert r2.payload["revision_stats"]["overage_count"] == 1
    assert r2.payload["revision_stats"]["extra_fee_usd"] == 40.0
    assert f"{mid}_Spec_v1.3.md" in r2.payload["generated"]
    assert f"{mid}_BOM_Pricing_v1.3.csv" in r2.payload["generated"]
    assert r2.payload["state"]["full_value_usd"] == 260.0
    assert r2.payload["state"]["quote_usd"] == 205.0

    spec_v13 = (mdir / f"{mid}_Spec_v1.3.md").read_text(encoding="utf-8")
    assert "Make branches fuller with extra earring hooks" in spec_v13
    assert "Widen base dish to 148mm" in spec_v13

    bom_v13 = _read_csv(mdir / f"{mid}_BOM_Pricing_v1.3.csv")
    overage_rows_v13 = [r for r in bom_v13 if r[0] == "Client Revision Overage"]
    assert overage_rows_v13 == [["Client Revision Overage", "Revision", "1 rev", "40.00", "40.00"]]
    assert ["Full Custom Value Subtotal", "Subtotal", "-", "-", "260.00"] in bom_v13
    assert ["Courtesy / Tier Credit (PARTNER_25)", "Credit", "-", "-", "-55.00"] in bom_v13
    assert bom_v13[-1] == ["Net Locked Quote Total", "TOTAL", "-", "-", "205.00"]

    # Revision 3: v1.3 -> v1.4 (+$40.00 incremental only, total $80.00 overage — no double-charging)
    r3 = FakeHandler()
    routes_stage02.handle_post_stage02(
        r3,
        "/api/stage02/revise",
        {"matter_id": mid, "feedback": "Use thicker 4.5mm walnut stock"},
    )
    assert r3.status_code == 200
    assert r3.payload["revision"] == "v1.4"
    assert r3.payload["revision_stats"]["rev_count"] == 3
    assert r3.payload["revision_stats"]["overage_count"] == 2
    assert r3.payload["revision_stats"]["extra_fee_usd"] == 80.0
    assert r3.payload["state"]["full_value_usd"] == 300.0
    assert r3.payload["state"]["quote_usd"] == 245.0

    bom_v14 = _read_csv(mdir / f"{mid}_BOM_Pricing_v1.4.csv")
    overage_rows_v14 = [r for r in bom_v14 if r[0] == "Client Revision Overage"]
    assert overage_rows_v14 == [["Client Revision Overage", "Revision", "2 rev", "40.00", "80.00"]]
    assert ["Full Custom Value Subtotal", "Subtotal", "-", "-", "300.00"] in bom_v14
    assert ["Courtesy / Tier Credit (PARTNER_25)", "Credit", "-", "-", "-55.00"] in bom_v14
    assert bom_v14[-1] == ["Net Locked Quote Total", "TOTAL", "-", "-", "245.00"]


def test_stage02_revise_pilot_zero_keeps_quote_zero_and_updates_full_value(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261225-203"
    db.create_matter(mid, entity="SLCreations", nickname="Pilot Zero Tree", intake_summary="Pilot jewelry tree")
    db.update_state({
        "matter_id": mid,
        "pricing_tier": "PILOT_ZERO",
        "full_value_usd": 220.0,
        "quote_usd": 0.0,
        "gates": {"03-m1": "PILOT_ZERO"},
    })

    gen = FakeHandler()
    routes_stage02.handle_post_stage02(gen, "/api/stage02/generate", {"matter_id": mid, "kind": "all"})
    assert gen.status_code == 200

    # v1.1 -> v1.2 (included)
    r1 = FakeHandler()
    routes_stage02.handle_post_stage02(r1, "/api/stage02/revise", {"matter_id": mid, "feedback": "Rev 1 tweak"})
    assert r1.status_code == 200
    assert r1.payload["state"]["full_value_usd"] == 220.0
    assert r1.payload["state"]["quote_usd"] == 0.0

    # v1.2 -> v1.3 (+$40 overage updates full_value_usd while quote_usd remains $0.00)
    r2 = FakeHandler()
    routes_stage02.handle_post_stage02(r2, "/api/stage02/revise", {"matter_id": mid, "feedback": "Rev 2 overage"})
    assert r2.status_code == 200
    assert r2.payload["state"]["full_value_usd"] == 260.0
    assert r2.payload["state"]["quote_usd"] == 0.0

    bom_v13 = _read_csv(data_dir / mid / f"{mid}_BOM_Pricing_v1.3.csv")
    assert ["Client Revision Overage", "Revision", "1 rev", "40.00", "40.00"] in bom_v13
    assert ["Full Custom Value Subtotal", "Subtotal", "-", "-", "260.00"] in bom_v13
    assert ["Courtesy / Tier Credit (PILOT_ZERO)", "Credit", "-", "-", "-260.00"] in bom_v13
    assert bom_v13[-1] == ["Net Locked Quote Total", "TOTAL", "-", "-", "0.00"]


def test_stage02_revise_skips_spec_and_bom_cleanly_when_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _init_temp_db(monkeypatch, tmp_path)
    mid = "MAT-20261225-204"
    db.create_matter(mid, entity="SpatialOps", nickname="Fresh Enclosure", intake_summary="Enclosure box")
    db.update_state({"matter_id": mid, "gates": {"03-m1": "APPROVED"}})

    rev = FakeHandler()
    routes_stage02.handle_post_stage02(
        rev,
        "/api/stage02/revise",
        {"matter_id": mid, "feedback": "Increase wall thickness"},
    )
    assert rev.status_code == 200
    assert rev.payload["revision"] == "v1.2"
    assert rev.payload["generated"] == [f"{mid}_Parametric_v1.2.scad", f"{mid}_LaserLayout_v1.2.svg"]


def test_stage02c_and_stage03m2_compile_with_carried_forward_and_fallback_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    data_dir = _init_temp_db(monkeypatch, tmp_path)
    _mock_typst(monkeypatch)

    # Case A: Carried-forward v1.3 matter with +$40 overage
    mid_a = "MAT-20261225-205"
    db.create_matter(mid_a, entity="SLCreations", nickname="Synced Tree", intake_summary="Walnut jewelry tree")
    db.update_state({"matter_id": mid_a, "gates": {"03-m1": "APPROVED"}})
    routes_stage02.handle_post_stage02(FakeHandler(), "/api/stage02/generate", {"matter_id": mid_a, "kind": "all"})
    routes_stage02.handle_post_stage02(FakeHandler(), "/api/stage02/revise", {"matter_id": mid_a, "feedback": "Round 1"})
    routes_stage02.handle_post_stage02(FakeHandler(), "/api/stage02/revise", {"matter_id": mid_a, "feedback": "Round 2 overage"})

    c_a = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        c_a,
        "/api/stage02c/compile",
        {"matter_id": mid_a, "waive_reference_photo": True},
    )
    assert c_a.status_code == 200
    typ_02c_a = (data_dir / f"{mid_a}_Deliverable_v1.3.typ").read_text(encoding="utf-8")
    assert '#section_bar("02", "Build Specification & Assembly SOP")' in typ_02c_a
    assert "Round 2 overage" in typ_02c_a
    assert "Client Revision Overage" in typ_02c_a
    assert "205.00" in typ_02c_a

    inv_a = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(inv_a, "/api/stage03m2/invoice", {"matter_id": mid_a})
    assert inv_a.status_code == 200
    assert inv_a.payload["invoice_pdf"] == f"INV-{mid_a}_v1.3.pdf"
    assert f"INV-{mid_a}_v1.3" in inv_a.payload["draft"]["subject"]
    typ_inv_a = (data_dir / f"INV-{mid_a}_v1.3.typ").read_text(encoding="utf-8")
    assert "Client Revision Overage" in typ_inv_a
    assert "$205.00" in typ_inv_a

    # Case B: Legacy revised matter at v1.3 where ONLY v1.1 Spec/BOM/SVG exist on disk
    mid_b = "MAT-20261225-206"
    db.create_matter(mid_b, entity="SLCreations", nickname="Legacy Revised Tree", intake_summary="Walnut jewelry tree")
    db.update_state({"matter_id": mid_b, "gates": {"03-m1": "APPROVED"}})
    routes_stage02.handle_post_stage02(FakeHandler(), "/api/stage02/generate", {"matter_id": mid_b, "kind": "all"})
    db.update_state({"matter_id": mid_b, "revision": "v1.3", "gates": {"02": "REVISED_V1_3"}})

    c_b = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(
        c_b,
        "/api/stage02c/compile",
        {"matter_id": mid_b, "waive_reference_photo": True},
    )
    assert c_b.status_code == 200
    typ_02c_b = (data_dir / f"{mid_b}_Deliverable_v1.3.typ").read_text(encoding="utf-8")
    assert '#section_bar("02", "Build Specification & Assembly SOP")' in typ_02c_b
    assert "CAD / Design / Engineering Labor" in typ_02c_b
    assert f"{mid_b}_LaserLayout_v1.1.svg" in typ_02c_b

    inv_b = FakeHandler()
    routes_stage02c_04.handle_post_stage02c_04(inv_b, "/api/stage03m2/invoice", {"matter_id": mid_b})
    assert inv_b.status_code == 200
    typ_inv_b = (data_dir / f"INV-{mid_b}_v1.3.typ").read_text(encoding="utf-8")
    assert "CAD / Design / Engineering Labor" in typ_inv_b
    assert "Project Execution —" not in typ_inv_b


def test_frontend_stage02_syncs_totals_and_stage03_hydrates_live_revision() -> None:
    stage02_js = (ASSETS_DIR / "flightdeck-stage02.js").read_text(encoding="utf-8")
    assert "res.state.quote_usd" in stage02_js
    assert "res.state.full_value_usd" in stage02_js

    node_bin = shutil.which("node")
    if not node_bin:
        pytest.skip("node not available in PATH")

    core_js = (ASSETS_DIR / "flightdeck-core.js").read_text(encoding="utf-8")
    html_src = STAGE03_HTML.read_text(encoding="utf-8")
    m_fn = re.search(r"function updateDraftPreview\(label, amount\)\s*\{[\s\S]*?\n    \}", html_src)
    assert m_fn is not None, "updateDraftPreview not found in stage 03 code.html"
    inline_fn = m_fn.group(0)

    script = f"""
const store = new Map();
const elements = {{
  'active-quote-total': {{ textContent: '' }},
  'fd-courtesy-credit-readout': {{ textContent: '' }},
  'fd-s03m2-draft-status': {{ id: 'fd-s03m2-draft-status', textContent: 'AWAITING PREVIEW & STAGE · v1.1' }},
  'gmail-draft-preview': {{ textContent: '', dataset: {{}} }}
}};
global.window = {{
  location: {{ pathname: '/stage_03_rev_invoicer_mode_1_mode_2/code.html', hash: '#mode-2' }},
  localStorage: {{
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k)
  }}
}};
global.document = {{
  activeElement: null,
  getElementById: (id) => elements[id] || null,
  querySelectorAll: () => []
}};
{core_js}
{inline_fn}

saveLocalOnly({{
  matter_id: 'MAT-20261225-205',
  nickname: 'Synced Tree',
  entity: 'SLCreations',
  revision: 'v1.3',
  pricing_tier: 'PARTNER_25',
  full_value_usd: 260,
  overhead_floor_usd: 65,
  quote_usd: 205
}});
refreshStage03PricingUI(loadState());
const afterRefresh = {{
  total: elements['active-quote-total'].textContent,
  credit: elements['fd-courtesy-credit-readout'].textContent,
  revLabel: elements['fd-s03m2-draft-status'].textContent,
  draft: elements['gmail-draft-preview'].textContent
}};

updateDraftPreview('Partner (-25%)', '$205.00');
const afterInline = {{
  revLabel: elements['fd-s03m2-draft-status'].textContent,
  draft: elements['gmail-draft-preview'].textContent
}};
console.log(JSON.stringify({{ afterRefresh, afterInline }}));
"""
    res = subprocess.run([node_bin, "-e", script], capture_output=True, text=True, check=False)
    assert res.returncode == 0, f"Node test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    out: Dict[str, Any] = json.loads(res.stdout.strip())

    assert out["afterRefresh"]["total"] == "$205.00"
    assert "Full Custom Value: $260.00" in out["afterRefresh"]["credit"]
    assert "-$55.00" in out["afterRefresh"]["credit"]
    assert out["afterRefresh"]["revLabel"] == "AWAITING PREVIEW & STAGE · v1.3"
    assert "INV-MAT-20261225-205_v1.3" in out["afterRefresh"]["draft"]
    assert "Attached: INV-MAT-20261225-205_v1.3.pdf" in out["afterRefresh"]["draft"]
    assert "Net Amount Due: $205.00" in out["afterRefresh"]["draft"]
    assert "_v1.1" not in out["afterRefresh"]["draft"]

    assert out["afterInline"]["revLabel"] == "AWAITING PREVIEW & STAGE · v1.3"
    assert "INV-MAT-20261225-205_v1.3" in out["afterInline"]["draft"]
    assert "Attached: INV-MAT-20261225-205_v1.3.pdf" in out["afterInline"]["draft"]
    assert "v1.1" not in out["afterInline"]["draft"]
