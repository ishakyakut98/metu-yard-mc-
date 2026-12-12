"""Madde 18: bölüm başlıkları "yeni eklendi" sayılmaz; bir modül türü ilk kez senkronize edildiğinde 'new' olayı
üretilmez."""

from __future__ import annotations

import json

from odtu_asistan.services.course import build_course
from odtu_asistan.services.week import build_week
from odtu_asistan.store import read
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import ItemRecord, Store

from .harness_world import ASK_AT, SYNC_AT, no_sleep, sync  # noqa: F401
from .moodle_world import DAY, module, standard_world

TZ = "Europe/Istanbul"


def test_sections_not_listed_as_added():
    s = Store(connect(":memory:"))
    sync(standard_world(), s, at=SYNC_AT)
    cid = read.resolve_course(s.conn, "HCIV 101").id
    notes_before = build_week(s, ASK_AT, TZ).get("notes", [])
    later = (ASK_AT).isoformat().replace("+00:00", "Z")
    for i in range(8):   # 28 Kasım: baseline'sız yazılmış 8 bölüm başlığı
        s.upsert_item(ItemRecord(source="moodle", external_id=f"section:{i}", kind="resource", module="section",
                                 course_id=cid, title=f"{14 + i} September - {20 + i} September"), later,
                      baseline=False)
    ov = build_course(s, read.CourseRef(cid, "HCIV 101", "x"), ASK_AT, TZ)
    assert not any(i.get("module") == "section" for i in ov["recently_added"]["items"])
    wk = build_week(s, ASK_AT, TZ)
    assert not any(i.get("module") == "section" for g in wk["added"] for i in g["items"])
    assert wk.get("notes", []) == notes_before   # "N kaydın eklenme zamanı bilinmiyor" sayısına bölümler girmez


def test_first_sync_of_a_new_module_type_makes_no_new_events():
    s = Store(connect(":memory:"))
    w = standard_world()
    sync(w, s, at=SYNC_AT)                                     # ilk sync: her şey baseline
    s.conn.execute("DELETE FROM meta WHERE key = 'moodle_synced_modules'")
    known = {r[0] for r in s.conn.execute("SELECT DISTINCT module FROM items WHERE module IS NOT NULL")}
    assert "lesson" not in known
    w.contents[101].append(module(40, "lesson", "Interactive lesson"))      # yeni sürüm yeni türü okumaya başladı
    w.contents[101].append(module(41, "resource", "Week 2 Slides", []))     # bilinen türde gerçekten yeni içerik
    sync(w, s, at=SYNC_AT + __import__("datetime").timedelta(days=1))
    kinds = {r["title"]: r["kind"] for r in read.changes(s.conn, "2000")}
    assert "Interactive lesson" not in kinds
    assert kinds.get("Week 2 Slides") == "new"
    assert "lesson" in json.loads(s.get_meta("moodle_synced_modules"))


def test_migration_marks_existing_sections_baseline(tmp_path):
    from odtu_asistan.store.db import rollback

    conn = connect(tmp_path / "d.db")
    rollback(conn, 24)
    conn.execute("INSERT INTO courses(code, name) VALUES ('HCIV 101', 'x')")
    conn.execute("""INSERT INTO items(source, external_id, kind, module, course_id, title, content_hash, first_seen,
                    last_seen, baseline) VALUES ('moodle', 's1', 'resource', 'section', 1, 'Week', 'h', 'x', 'x', 0)""")
    from odtu_asistan.store.db import migrate

    migrate(conn)
    assert conn.execute("SELECT baseline FROM items WHERE external_id = 's1'").fetchone()[0] == 1
    rollback(conn, 24)
    assert conn.execute("SELECT baseline FROM items WHERE external_id = 's1'").fetchone()[0] == 0
