"""Session cookie, expected-role guard, brief validation and the SPA's CSP."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from analyst.api.app import SPA_CSP, _mount_spa, router


def client() -> TestClient:
    app = FastAPI()
    app.include_router(router)
    # only the session routes read it (the notice); the other guards fail first
    app.state.container = SimpleNamespace(model_notice=None)
    return TestClient(app)


def test_non_latin1_names_can_log_in_and_round_trip() -> None:
    c = client()
    for name in ("Łukasz", "李雷", "José Ñ"):
        resp = c.post("/api/session", json={"user_name": name, "role": "finance"})
        assert resp.status_code == 200, name
        assert c.get("/api/session").json()["user_name"] == name


def test_the_session_carries_the_model_notice() -> None:
    c = client()
    assert c.get("/api/session").json()["model_notice"] is None
    c.app.state.container = SimpleNamespace(model_notice="Demo mode")  # type: ignore[attr-defined]
    assert c.get("/api/session").json()["model_notice"] == "Demo mode"
    resp = c.post("/api/session", json={"user_name": "dana", "role": "finance"})
    assert resp.json()["model_notice"] == "Demo mode"


def test_a_stale_expected_role_is_a_409_not_data_under_another_role() -> None:
    c = client()
    c.post("/api/session", json={"user_name": "dana", "role": "finance"})
    # routes that need a role fail with 409 before touching the container
    assert (
        c.post(
            "/api/ask", json={"question": "q"}, headers={"X-Expected-Role": "regional_emea"}
        ).status_code
        == 409
    )
    assert c.get("/api/runs", headers={"X-Expected-Role": "regional_emea"}).status_code == 409


def test_blank_report_brief_is_rejected() -> None:
    c = client()
    c.post("/api/session", json={"user_name": "dana", "role": "finance"})
    assert c.post("/api/reports", json={"brief": "   "}).status_code == 422


def test_spa_is_served_with_a_locked_down_csp(tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    app = FastAPI()
    _mount_spa(app, tmp_path)
    resp = TestClient(app).get("/ask")
    assert resp.headers["content-security-policy"] == SPA_CSP
    assert "default-src 'self'" in SPA_CSP
    assert "connect-src 'self'" in SPA_CSP
    assert "http" not in SPA_CSP  # no remote origin is ever allowed
