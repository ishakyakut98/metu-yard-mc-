"""Masaüstü köprüsü (FastAPI): token, host kontrolü, tool sonucu biçimi, iki adımlı yazma onayı."""

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from odtu_asistan.interfaces.api import Setup, build_app  # noqa: E402
from odtu_asistan.tools.grades import PendingWrite, WriteTool  # noqa: E402

TOKEN = "t0k"


def _client(ctx, **kw):
    app = build_app(ctx, TOKEN, **kw)
    return TestClient(app, base_url="http://127.0.0.1:8123")


def _h():
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def ctx(tmp_path):
    from datetime import UTC, datetime

    from odtu_asistan.harness.tools import ToolContext
    from odtu_asistan.store.db import connect
    from odtu_asistan.store.repo import Store

    from .test_planning import seed

    store = Store(connect(":memory:", check_same_thread=False))
    seed(store)
    return ToolContext(store=store, clock=lambda: datetime(2026, 11, 13, 9, tzinfo=UTC), tz="Europe/Istanbul",
                       app_home=tmp_path)


def test_requires_token_and_local_host(ctx):
    c = _client(ctx)
    assert c.get("/tools").status_code == 401
    assert c.get("/tools", headers={"Authorization": "Bearer yanlis"}).status_code == 401
    assert c.get("/tools", headers=_h()).status_code == 200
    evil = TestClient(build_app(ctx, TOKEN), base_url="http://evil.example:8123")
    assert evil.get("/tools", headers=_h()).status_code == 403


def test_tools_list_excludes_submit(ctx):
    names = _client(ctx).get("/tools", headers=_h()).json()["tools"]
    assert "get_week" in names and "set_grade_score" in names and "submit_assignment" not in names


def test_tool_result_shape_matches_mcp(ctx):
    body = _client(ctx).post("/tools/get_week", json={"arguments": {}}, headers=_h()).json()
    assert set(body) == {"content", "structuredContent", "isError"}
    assert body["content"][0]["type"] == "text" and body["isError"] is False


def test_forbidden_tool(ctx):
    body = _client(ctx).post("/tools/submit_assignment", json={}, headers=_h()).json()
    assert body["structuredContent"]["error"]["code"] == "forbidden_level"


def test_write_needs_matching_confirmation(ctx):
    applied = []
    summary = {"text": "CTIS365 Quiz 1 = 80 kaydedilsin mi?"}

    def prepare(c, args):
        return PendingWrite(summary=summary["text"], preview={"score": 80},
                            apply=lambda: applied.append(1) or {"saved": True})

    from pydantic import BaseModel

    class Args(BaseModel):
        x: int = 0

    write = WriteTool(name="fake_write", description="d", params=Args, prepare=prepare)
    c = _client(ctx, writes=(write,))
    first = c.post("/tools/fake_write", json={"arguments": {}}, headers=_h()).json()
    state = first["confirmation"]["state"]
    assert first["confirmation"]["summary"] == summary["text"] and applied == []
    # Onay ile özet arasında değişiklik: eski onay geçmez.
    summary["text"] = "değişti"
    again = c.post("/tools/fake_write", json={"arguments": {}, "confirm": state}, headers=_h()).json()
    assert "confirmation" in again and applied == []
    ok = c.post("/tools/fake_write", json={"arguments": {}, "confirm": again["confirmation"]["state"]},
                headers=_h()).json()
    assert ok["structuredContent"]["outcome"] == "saved" and applied == [1]


def test_sync_and_setup(ctx):
    async def syncer(source):
        return {"source": source, "ok": True, "runs": []}

    calls = []
    setup = Setup(moodle=lambda u, p: calls.append(("moodle", u)) or (True, "Bağlandı"),
                  mail=lambda a, p: (False, "mail şifresi kabul edilmedi"),
                  stars=lambda: (True, "ok"), status=lambda: {"moodle": False})
    c = _client(ctx, syncer=syncer, setup=setup)
    assert c.post("/sync", json={"source": "moodle"}, headers=_h()).json()["ok"] is True
    assert c.post("/sync", json={"source": "x"}, headers=_h()).status_code == 400
    assert c.get("/setup/status", headers=_h()).json() == {"moodle": False}
    r = c.post("/setup/moodle", json={"username": " ali ", "password": "p"}, headers=_h()).json()
    assert r == {"ok": True, "message": "Bağlandı"} and calls == [("moodle", "ali")]
    assert c.post("/setup/mail", json={"username": "a", "password": "p"}, headers=_h()).json()["ok"] is False


def test_cors_preflight_for_tauri(ctx):
    r = _client(ctx).options("/tools", headers={"Origin": "tauri://localhost",
                                                "Access-Control-Request-Method": "POST",
                                                "Access-Control-Request-Headers": "authorization"})
    assert r.headers.get("access-control-allow-origin") == "tauri://localhost"


def test_sync_stream_emits_step_events(ctx):
    import json

    seen = []

    def step(args):
        seen.append(args)
        return {"command": "odtu " + " ".join(args), "ok": args[0] == "sync", "output": "satır 1\nson satır"}

    c = _client(ctx, sync_step=step)
    r = c.post("/sync/stream", json={"source": "all"}, headers=_h())
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/x-ndjson")
    events = [json.loads(line) for line in r.text.splitlines() if line]
    assert [e["phase"] for e in events] == ["start", "done", "start", "error", "end"]
    assert events[0] == {"phase": "start", "step": 0, "steps": 2, "label": "ODTÜClass ve mail"}
    assert events[1]["message"] == "son satır" and events[3]["label"] == "SAIS"
    assert events[-1]["ok"] is False and len(events[-1]["runs"]) == 2
    assert seen == [["sync", "--stars-next"], ["sais", "sync"]]


def test_sync_stream_needs_token_and_valid_source(ctx):
    c = _client(ctx, sync_step=lambda args: {"ok": True, "output": ""})
    assert c.post("/sync/stream", json={"source": "all"}).status_code == 401
    assert c.post("/sync/stream", json={"source": "x"}, headers=_h()).status_code == 400


def test_setup_install_endpoints(ctx):
    calls = []
    setup = Setup(moodle=lambda u, p: (True, ""), mail=lambda a, p: (True, ""), stars=lambda: (True, ""),
                  status=lambda: {}, mcp_install=lambda client: calls.append(client) or (True, "eklendi"),
                  schedule_install=lambda: (False, "desteklenmiyor"))
    c = _client(ctx, setup=setup)
    assert c.post("/setup/mcp-install", json={"client": "claude-code"}, headers=_h()).json() == {
        "ok": True, "message": "eklendi"}
    assert c.post("/setup/mcp-install", json={"client": "antigravity"}, headers=_h()).json() == {
        "ok": True, "message": "eklendi"}
    assert c.post("/setup/mcp-install", json={"client": "kötü"}, headers=_h()).status_code == 400
    assert calls == ["claude-code", "antigravity"]
    assert c.post("/setup/schedule-install", headers=_h()).json()["ok"] is False


def test_install_endpoints_absent_without_handlers(ctx):
    setup = Setup(moodle=None, mail=None, stars=None, status=lambda: {})
    c = _client(ctx, setup=setup)
    assert c.post("/setup/mcp-install", json={}, headers=_h()).status_code == 404


def test_real_setup_antigravity_mcp_install_and_status(tmp_path, monkeypatch):
    from odtu_asistan.config import load_settings
    from odtu_asistan.interfaces.api import real_setup
    from odtu_asistan.services import mcp_clients

    claude_cfg = tmp_path / "Claude" / "claude_desktop_config.json"
    agy_cfg = tmp_path / ".gemini" / "config" / "mcp_config.json"
    monkeypatch.setattr(mcp_clients, "claude_desktop_config_path", lambda platform=None: claude_cfg)
    monkeypatch.setattr(mcp_clients, "antigravity_config_path", lambda: agy_cfg)
    monkeypatch.setattr(mcp_clients, "odtu_executable", lambda: "/opt/venv/bin/odtu")

    setup = real_setup(load_settings())
    st0 = setup.status()
    assert st0["mcp_installed"] is False
    assert st0["claude_desktop_installed"] is False
    assert st0["antigravity_installed"] is False

    ok, msg = setup.mcp_install("antigravity")
    assert ok is True and "Antigravity" in msg
    st1 = setup.status()
    assert st1["mcp_installed"] is True
    assert st1["claude_desktop_installed"] is False
    assert st1["antigravity_installed"] is True
