"""P2: get_item dosya bilgisi (24), ders kaynakları (26), list_features koddan ve istemciye göre (28)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from mcp import Client

from odtu_asistan.harness.tools import Level, ToolContext
from odtu_asistan.interfaces.mcp_server import EXCLUDED, build_server
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.tools.read import build_registry

NOW = datetime(2026, 11, 16, 9, 0, tzinfo=UTC)
AT = "2026-11-01T00:00:00Z"


def _store():
    s = Store(connect(":memory:"))
    c = s.conn
    s.cid = c.execute("INSERT INTO courses(code, name, credits) VALUES ('CTIS 365', 'x', 4)").lastrowid
    c.execute("INSERT INTO course_aliases(source, external_id, external_name, course_id) VALUES "
              "('moodle', '101', 'CTIS 365', ?), ('stars', 'CTIS365', 'CTIS 365', ?)", (s.cid, s.cid))
    c.execute("INSERT INTO schedule(source, course_id, weekday, start, \"end\", room, kind, spare) "
              "VALUES ('stars', ?, 1, '08:30', '09:20', 'B', 'Lecture', 0)", (s.cid,))
    ge = c.execute("INSERT INTO courses(code, name, credits) VALUES ('GE 250', 'Collegiate Activities', 0)").lastrowid
    c.execute("INSERT INTO syllabi(course_id, source, fetched_at) VALUES (?, 'stars', ?)", (ge, AT))

    def item(ext, module, title, parent=None, body=None):
        return c.execute(
            """INSERT INTO items(source, external_id, kind, module, course_id, parent_id, title, body, content_hash,
               first_seen, last_seen) VALUES ('moodle', ?, 'resource', ?, ?, ?, ?, ?, 'h', ?, ?)""",
            (ext, module, s.cid, parent, title, body, AT, AT)).lastrowid
    s.folder = item("cm:1", "folder", "Lecture Notes", body="Haftalık sunumlar burada.")
    s.file = item("cm:1:file:/w1.pdf", "file", "Week 1 - Intro.pdf", parent=s.folder)
    c.execute("INSERT INTO file_texts(item_id, fingerprint, status, text, folded, extracted_at) VALUES "
              "(?, '943084:1789549541', 'ok', 'Descriptive statistics and data types', 'x', ?)", (s.file, AT))
    return s


def _call(store, name, **args):
    return build_registry().call(name, json.dumps(args), ToolContext(store=store, clock=lambda: NOW))


def test_get_item_file_metadata():
    s = _store()
    f = _call(s, "get_item", id=s.file)["item"]["file"]
    assert f["untrusted_name"] == "Week 1 - Intro.pdf" and f["type"] == "pdf" and f["mimetype"] == "application/pdf"
    assert f["size_bytes"] == 943084 and f["size"] == "921.0 KB"
    assert f["untrusted_folder_path"] == "Lecture Notes"
    assert f["untrusted_description"] == "Haftalık sunumlar burada." and f["text_index"] == "ok"
    assert f["untrusted_text_preview"].startswith("Descriptive")
    assert "file" not in _call(s, "get_item", id=s.folder)["item"]


def test_course_sources_explain_missing_moodle():
    s = _store()
    src = {c["course"]: c for c in _call(s, "sync_status")["course_sources"]}
    assert src["CTIS 365"] == {"course": "CTIS 365", "moodle": True, "stars": True, "schedule": True, "credits": 4,
                               "reason": None}
    ge = src["GE 250"]
    assert ge["moodle"] is False and "Moodle'da ders sayfası yok" in ge["reason"] and "0 kredili" in ge["reason"]
    week = _call(s, "get_week")
    assert [c["course"] for c in week["course_sources"]] == ["GE 250"]


def test_features_from_registry_for_cli():
    s = _store()
    names = {t["name"] for t in _call(s, "list_features")["tools"]}
    assert {"search_mail", "get_syllabus", "list_features"} <= names and "create_draft" not in names  # READ tavanı
    draft = build_registry(Level.DRAFT).call("list_features", "{}", ToolContext(store=s, clock=lambda: NOW))
    assert "create_draft" in {t["name"] for t in draft["tools"]}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_features_over_mcp_match_mcp_tools():
    s = _store()
    async with Client(build_server(ToolContext(store=s, clock=lambda: NOW)), raise_exceptions=True) as c:
        listed = {t.name for t in (await c.list_tools()).tools}
        r = await c.call_tool("list_features", {})
    feats = json.loads(r.content[0].text)
    names = {t["name"] for t in feats["tools"]}
    assert names == listed                       # gösterilen her tool MCP'de var, eksik yok
    assert not names & EXCLUDED and "submit_assignment" not in names
    assert {"create_draft", "sync", "search_mail"} <= names
    assert any("Ödev teslimi bu istemcide yok" in x for x in feats["limits"])
    assert feats["client"] == "mcp"
    assert any("taslak" in d for src in feats["data_sources"] for d in src["data"])
