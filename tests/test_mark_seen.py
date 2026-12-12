"""Madde 13: mark_changes_seen — id listesi ya da `until` ile görüldü işaretler; onay gerekmez (lokal bayrak)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from mcp import Client

from odtu_asistan.harness.tools import Level, ToolContext
from odtu_asistan.interfaces.mcp_server import build_server
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.tools.read import build_registry

NOW = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def store():
    s = Store(connect(":memory:"))
    cid = s.conn.execute("INSERT INTO courses(code, name) VALUES ('CTIS 365', 'x')").lastrowid
    iid = s.conn.execute("""INSERT INTO items(source, external_id, kind, course_id, title, due_at, content_hash,
                            first_seen, last_seen) VALUES ('moodle', 'a', 'assignment', ?, 'HW', '2026-12-01T20:59:00Z',
                            'h', 'x', 'x')""", (cid,)).lastrowid
    for at in ("2026-11-20T10:00:00Z", "2026-11-25T10:00:00Z", "2026-11-27T10:00:00Z"):
        s.record_change(at, source="moodle", entity="item", entity_id=iid, course_id=cid, kind="new")
    return s


def call(store, name, **args):
    return build_registry(Level.DRAFT).call(name, json.dumps(args), ToolContext(store=store, clock=lambda: NOW))


def unseen(store):
    data = call(store, "list_changes", days=30, unseen_only=True)
    return [i["id"] for g in data["groups"] for i in g["items"]]


def test_mark_by_ids_and_until(store):
    ids = unseen(store)
    assert len(ids) == 3
    r = call(store, "mark_changes_seen", ids=ids[:1])
    assert r["marked"] == 1 and r["unseen_left"] == 2
    assert ids[0] not in unseen(store)
    r = call(store, "mark_changes_seen", until="2026-11-26T00:00")   # yerel saat
    assert r["marked"] == 1 and unseen(store) == [ids[2]]


def test_requires_ids_or_until(store):
    assert call(store, "mark_changes_seen")["error"]["code"] == "invalid_arguments"
    assert call(store, "mark_changes_seen", until="dün")["error"]["code"] == "invalid_arguments"


@pytest.mark.anyio
async def test_exposed_over_mcp_without_confirmation(store, tmp_path):
    ctx = ToolContext(store=store, clock=lambda: NOW, app_home=tmp_path)
    async with Client(build_server(ctx), raise_exceptions=True) as c:
        tools = {t.name for t in (await c.list_tools()).tools}
        assert "mark_changes_seen" in tools
        r = await c.call_tool("mark_changes_seen", {"until": "2026-11-28T12:00"})
        assert json.loads(r.content[0].text)["marked"] == 3
    assert unseen(store) == []


def test_level_is_local_write():
    tool = next(t for t in build_registry(Level.WRITE).visible() if t.name == "mark_changes_seen")
    assert tool.level is Level.DRAFT
