from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import db
import routes_stage01


class FakeHandler:
    def __init__(self) -> None:
        self.headers = {"X-Tenant-Id": "internal"}
        self.payload = None
        self.status_code = None

    def _send_json(self, status_code, payload):
        self.status_code = status_code
        self.payload = payload


def test_hard_failure_ends_project_and_queues_reason_for_stage05(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    db.init_db()
    db.create_matter("internal", "MAT-20261225-099")

    handler = FakeHandler()
    reason = "CAD geometry intersects the enclosure wall"
    routes_stage01.handle_post_stage01(
        handler,
        "/api/matter/fail_hard",
        {"matter_id": "MAT-20261225-099", "reason": reason},
    )

    assert handler.status_code == 200
    assert handler.payload["status"] == "failed_hard"
    assert handler.payload["project_ended"] is True
    assert handler.payload["selectedStage"] == "05"
    state = handler.payload["state"]
    assert state["selectedStage"] == "05"
    assert state["frozenRelease"] is True
    assert state["gates"]["02"] == "FAILED_HARD"
    assert state["gates"]["05"] == "TRIAGE_OPEN"
    assert any(item["priority"] == "P1" and reason in item["detail"] for item in state["triage"])
    lesson_file = Path(handler.payload["lesson_path"])
    assert lesson_file.is_file()
    assert reason in lesson_file.read_text(encoding="utf-8")


def test_hard_failure_requires_reason(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data" / "flightdeck.db"))
    db.init_db()
    handler = FakeHandler()

    routes_stage01.handle_post_stage01(handler, "/api/matter/fail_hard", {"matter_id": "MAT-20261216-001"})

    assert handler.status_code == 400
    assert handler.payload["error"] == "failure reason is required"
