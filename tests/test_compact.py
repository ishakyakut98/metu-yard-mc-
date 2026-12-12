"""Madde 14: [mcp] verbosity = compact (varsayılan) yanıtları küçültür; karar alanları hiç kesilmez."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from mcp import Client

from odtu_asistan.harness.tools import ToolContext
from odtu_asistan.interfaces.compact import compact
from odtu_asistan.interfaces.mcp_server import build_server
from odtu_asistan.services.stars import ATTENDANCE_STATUS_NOTE

from .test_planning import seed

NOW = datetime(2026, 11, 12, 9, 0, tzinfo=UTC)


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_rules():
    body = {"now_local": "x", "courses": [{"course": "A", "status": "unknown", "limit": {"x": 1},
                                           "limits": [], "reason": None, "untrusted_title": None}],
            "status_note": ATTENDANCE_STATUS_NOTE, "note": "dinamik not",
            "freshness": {"moodle": {"stale": False, "last_sync_local": "t"}}}
    out = compact("get_attendance", body)
    c = out["courses"][0]
    assert "limit" not in c and "reason" not in c                 # deprecated ve null alanlar çıkar
    assert c["status"] == "unknown" and "untrusted_title" in c    # karar/dış içerik alanları kalır
    assert "status_note" not in out and out["note"] == "dinamik not"
    assert out["fresh"] is True and "freshness" not in out
    stale = compact("get_attendance", {**body, "freshness": {"stars": {"stale": True}}})
    assert stale["freshness"] == {"stars": {"stale": True}} and "fresh" not in stale
    assert compact("sync_status", body)["freshness"] == body["freshness"]
    err = {"error": {"code": "x"}, "freshness": {}}
    assert compact("get_week", err) == err


def test_get_week_constant_notes_move_to_description():
    from odtu_asistan.i18n import t
    from odtu_asistan.interfaces.compact import description

    fixed = [t("week.note.course_sources"), t("week.note.from_mail")]
    out = compact("get_week", {"notes": ["9 kaydın zamanı bilinmiyor", *fixed]})
    assert out["notes"] == ["9 kaydın zamanı bilinmiyor"]          # dinamik not kalır
    assert "notes" not in compact("get_week", {"notes": fixed})
    assert all(n in description("get_week", "x") for n in fixed)
    assert t("week.note.from_mail", lang="en") in description("get_week", "x", "en")


def test_list_changes_drops_repeated_course_and_urls():
    body = {"groups": [{"course": "COMD 358", "items": [
        {"id": 1, "course": "COMD 358", "entity": "item", "item_kind": "assignment", "important": False,
         "url": "https://moodle/x", "due_local": "2026-11-30T23:59+03:00", "seen": None}]}]}
    item = compact("list_changes", body)["groups"][0]["items"][0]
    assert item == {"id": 1, "item_kind": "assignment", "important": False, "due_local": "2026-11-30T23:59+03:00"}
    assert compact("get_item", {"item": {"url": "u"}})["item"]["url"] == "u"


def size(r):
    return len(r.content[0].text.encode())


@pytest.mark.anyio
async def test_compact_is_smaller_and_default(store_world, tmp_path):
    ctx = ToolContext(store=store_world, clock=lambda: NOW, tz="Europe/Istanbul", app_home=tmp_path)
    calls = [("get_week", {}), ("list_changes", {"days": 14}), ("get_attendance", {}),
             ("calc_needed_grade", {"course": "CTIS 365"})]
    sizes = {}
    for mode in ("full", "compact"):
        async with Client(build_server(ctx, verbosity=mode), raise_exceptions=True) as c:
            for name, args in calls:
                sizes[(mode, name)] = size(await c.call_tool(name, args))
    for name, _ in calls:
        assert sizes[("compact", name)] < sizes[("full", name)], name
    async with Client(build_server(ctx), raise_exceptions=True) as c:   # varsayılan compact
        r = await c.call_tool("get_attendance", {})
        assert "status_note" not in json.loads(r.content[0].text)
        tools = {t.name: t for t in (await c.list_tools()).tools}
        assert "Sabit notlar" in tools["get_attendance"].description


@pytest.fixture
def store_world():
    from odtu_asistan.store.db import connect
    from odtu_asistan.store.repo import Store

    s = Store(connect(":memory:"))
    seed(s)
    return s


def test_config_verbosity(tmp_path):
    from odtu_asistan.config import load_settings

    (tmp_path / "config.toml").write_text('[mcp]\nverbosity = "full"\n', encoding="utf-8")
    assert load_settings(tmp_path).mcp.verbosity == "full"
    (tmp_path / "config.toml").write_text('[mcp]\nverbosity = "loud"\n', encoding="utf-8")
    assert load_settings(tmp_path).mcp.verbosity == "compact"
