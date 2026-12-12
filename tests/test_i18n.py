"""Madde 16: kullanıcıya görünen metinler tek katalogda; `language = en` ile İngilizce, Türkçe çıktı aynen
(snapshot). MCP tool açıklamalarının dili ayrı ayarlanır ([mcp] description_language)."""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from odtu_asistan.interfaces import cli
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.timeutil import to_iso

from .harness_world import ASK_AT, SYNC_AT, no_sleep, sync  # noqa: F401
from .moodle_world import standard_world

SNAP = Path(__file__).parent / "snapshots"
runner = CliRunner()


@pytest.fixture
def synced(isolated_home, monkeypatch):
    monkeypatch.setattr(cli, "utc_now", lambda: ASK_AT)
    store = Store(connect(isolated_home / "data.db"))
    sync(standard_world(), store, at=SYNC_AT)
    c = store.conn
    cid = c.execute("SELECT id FROM courses WHERE code = 'CTIS 365'").fetchone()[0]
    c.execute("INSERT INTO schedule(source, course_id, weekday, start, \"end\", room, kind, spare) "
              "VALUES ('stars', ?, 1, '08:30', '09:20', 'B-201', 'Face-to-face Lecture', 0)", (cid,))
    for i, (kind, text) in enumerate([("task", "Bring your laptop to the next class."),
                                      ("cancellation", "No lab this week.")]):
        mid = c.execute("""INSERT INTO mails(uidvalidity, uid, from_addr, subject, date, body_text, course_id,
                           first_seen, last_seen) VALUES (1, ?, 'h@bilkent.edu.tr', 's', ?, 'b', ?, ?, ?)""",
                        (i + 1, to_iso(ASK_AT), cid, to_iso(ASK_AT), to_iso(ASK_AT))).lastrowid
        day = (ASK_AT + timedelta(days=2)).date().isoformat()
        c.execute("""INSERT INTO mail_tasks(mail_id, course_id, kind, scope, date_from, date_to, text, created_at)
                     VALUES (?, ?, ?, ?, ?, ?, ?, 'x')""", (mid, cid, kind, "lab" if i else "all", day, day, text))
    return isolated_home


def _check(name: str, text: str) -> None:
    path = SNAP / name
    if os.environ.get("UPDATE_SNAPSHOTS") or not path.exists():
        path.write_text(text, encoding="utf-8")
    assert text == path.read_text(encoding="utf-8")


def test_turkish_week_output_unchanged(synced):
    out = runner.invoke(cli.app, ["week"])
    assert out.exit_code == 0, out.output
    _check("week_tr.txt", out.output)


def test_turkish_tool_values_unchanged(synced):
    from odtu_asistan.harness.tools import ToolContext
    from odtu_asistan.services.common import humanize
    from odtu_asistan.tools.read import build_registry

    store = Store(connect(synced / "data.db"))
    r = build_registry().call("get_schedule", "{}", ToolContext(store=store, clock=lambda: ASK_AT))
    _check("schedule_tr.json", json.dumps([(b["day"], b["start"]) for b in r["blocks"]], ensure_ascii=False))
    assert humanize(timedelta(days=1, hours=9)) == "1 gün 9 saat"


@pytest.fixture
def english(isolated_home):
    from odtu_asistan import i18n

    (isolated_home / "config.toml").write_text('language = "en"\n', encoding="utf-8")
    yield isolated_home
    i18n.set_language("tr")


def test_english_week(synced, english):
    out = runner.invoke(cli.app, ["week"])
    assert out.exit_code == 0, out.output
    text = out.output
    assert text.startswith("This week (7 days) — now Thu 01.01 04:00")
    assert "Upcoming deadlines, quizzes and exams (2)" in text
    assert "Sat 03.01 03:00  HCIV 101 · quiz · Quiz 1 — 1 day 23 hours left" in text
    assert "draft (not submitted)" in text and "CANCELLED (lab)" in text
    assert "Moodle data: last sync 01.01 03:00 (1.0 hours ago)" in text
    for turkish in ("Bu hafta", "kaldı", "gün", "Yeni notlar", "taslak"):
        assert turkish not in text, turkish


def test_english_mcp_descriptions_and_days(synced, english):
    import anyio
    from mcp import Client

    from odtu_asistan.config import load_settings
    from odtu_asistan.harness.tools import ToolContext
    from odtu_asistan.interfaces.mcp_server import build_server

    load_settings()   # dili ayarlar
    store = Store(connect(synced / "data.db"))
    ctx = ToolContext(store=store, clock=lambda: ASK_AT, app_home=synced)

    async def run():
        async with Client(build_server(ctx), raise_exceptions=True) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            sched = json.loads((await c.call_tool("get_schedule", {})).content[0].text)
            up = json.loads((await c.call_tool("list_upcoming", {"days": 7})).content[0].text)
            return tools, sched, up

    tools, sched, up = anyio.run(run)
    assert tools["get_week"].description.startswith("Weekly summary")
    assert tools["list_upcoming"].input_schema["properties"]["days"]["description"] == "How many days ahead from now."
    assert tools["sync"].description.startswith("Refreshes local data")
    assert [b["day"] for b in sched["blocks"]] == ["Tuesday"]
    assert any(i.get("remaining", "").endswith("hours") for i in up["items"])


def test_description_language_separate(isolated_home):
    from odtu_asistan import i18n
    from odtu_asistan.config import load_settings

    isolated_home.mkdir(parents=True, exist_ok=True)
    (isolated_home / "config.toml").write_text('[mcp]\ndescription_language = "en"\n', encoding="utf-8")
    try:
        s = load_settings()
        assert s.language == "tr" and i18n.language() == "tr" and i18n.description_language() == "en"
    finally:
        i18n.set_language("tr")


def test_every_tool_has_english_description():
    from odtu_asistan.harness.tools import Level
    from odtu_asistan.i18n_tools import PARAM_EN, TOOL_EN
    from odtu_asistan.tools.grades import WRITE_TOOLS
    from odtu_asistan.tools.read import build_registry

    schemas = [t.schema()["function"] for t in build_registry(Level.WRITE).visible()]
    schemas += [w.schema()["function"] for w in WRITE_TOOLS]
    missing = [s["name"] for s in schemas if s["name"] not in TOOL_EN]
    assert missing == []

    def descs(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k == "description" and isinstance(v, str):
                    yield v
                else:
                    yield from descs(v)
        elif isinstance(node, list):
            for v in node:
                yield from descs(v)

    untranslated = {d for s in schemas for d in descs(s["parameters"]) if d not in PARAM_EN}
    assert untranslated == set()
