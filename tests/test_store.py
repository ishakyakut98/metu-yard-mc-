import sys
import sqlite3

import pytest

from odtu_asistan.store.db import LATEST_VERSION, connect, migrate
from odtu_asistan.store.repo import ItemRecord, Store, extract_course_code


@pytest.fixture
def store():
    return Store(connect(":memory:"))


def test_migration_from_scratch_and_idempotent(tmp_path):
    path = tmp_path / "data.db"
    conn = connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION
    assert sys.platform == "win32" or (path.stat().st_mode & 0o077) == 0
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"courses", "course_aliases", "items", "sync_runs", "traces", "meta"} <= tables
    assert migrate(conn) == LATEST_VERSION  # ikinci kez: değişiklik yok
    conn.close()
    conn2 = connect(path)  # yeniden açınca bozulmuyor
    assert conn2.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION
    assert conn2.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_items_kind_is_constrained(store):
    with pytest.raises(sqlite3.IntegrityError):
        store.conn.execute(
            "INSERT INTO items(source, external_id, kind, title, content_hash, first_seen, last_seen)"
            " VALUES ('moodle', 'x', 'nonsense', 't', 'h', 'n', 'n')")


@pytest.mark.parametrize("names, code", [
    (("CTIS 365", "CTIS 365 (All Sections)"), "CTIS 365"),
    (("", "HCIV 101 (T. Örnek)"), "HCIV 101"),
    (("CTIS365",), "CTIS 365"),
    (("Bilkent Orientation",), None),
])
def test_extract_course_code(names, code):
    assert extract_course_code(*names) == code


def test_course_alias_reuses_course_by_code(store):
    a = store.upsert_course_alias("moodle", "1", "CTIS 365 (All Sections)", "CTIS 365", "CTIS 365 (All Sections)")
    b = store.upsert_course_alias("stars", "x", "CTIS 365-1", "CTIS 365", "CTIS 365")
    c = store.upsert_course_alias("moodle", "1", "CTIS 365 (renamed)", "CTIS 365", "x")
    assert a == b == c
    assert store.conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0] == 1


def rec(**kw):
    base = {"source": "moodle", "external_id": "assign:1", "kind": "assignment", "title": "HW"}
    return ItemRecord(**(base | kw))


def test_upsert_outcomes_and_status_preserved(store):
    assert store.upsert_item(rec(status="draft"), "2026-01-01T00:00:00Z", baseline=True) == "new"
    assert store.upsert_item(rec(), "2026-01-02T00:00:00Z", baseline=False) == "unchanged"
    row = store.conn.execute("SELECT status, first_seen, last_seen, baseline FROM items").fetchone()
    assert row["status"] == "draft"  # status=None 'bilinmiyor' demek, eskisi korunur
    assert row["first_seen"] == "2026-01-01T00:00:00Z" and row["last_seen"] == "2026-01-02T00:00:00Z"
    assert row["baseline"] == 1
    assert store.upsert_item(rec(due_at="2026-02-01T00:00:00Z"), "2026-01-03T00:00:00Z",
                             baseline=False) == "updated"


def test_mark_removed_scoped_and_restore(store):
    store.upsert_item(rec(external_id="forum:1:discussion:5", kind="announcement"), "n", baseline=False)
    store.upsert_item(rec(external_id="forum:2:discussion:6", kind="announcement"), "n", baseline=False)
    n = store.mark_removed("moodle", "later", kind="announcement", external_prefix="forum:1:", seen=())
    assert n == 1
    active = [r[0] for r in store.conn.execute("SELECT external_id FROM items WHERE removed_at IS NULL")]
    assert active == ["forum:2:discussion:6"]
    assert store.upsert_item(rec(external_id="forum:1:discussion:5", kind="announcement"),
                             "again", baseline=False) == "restored"


def test_upgrade_from_0001_keeps_items(tmp_path):
    """Adım 2 deposu (user_version 1) veri kaybetmeden 0002'ye geçer."""
    from odtu_asistan.store import db

    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    first = db._migrations()[0][1]
    raw.executescript(f"BEGIN;\n{first}\nPRAGMA user_version = 1;\nCOMMIT;")
    raw.execute("INSERT INTO courses(code, name) VALUES ('CTIS 365', 'CTIS 365')")
    raw.execute("INSERT INTO items(source, external_id, kind, title, content_hash, first_seen, last_seen)"
                " VALUES ('moodle', 'cm:1', 'resource', 'w1', 'h', 'n', 'n')")
    raw.commit()
    raw.close()

    conn = connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == LATEST_VERSION
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"grades", "course_staff", "course_role_counts", "course_groups", "course_people_meta"} <= tables


def test_reversible_migrations_round_trip(tmp_path):
    """0017+ migration'ları geri alınıp yeniden uygulanabiliyor; mevcut veri kalıyor."""
    from odtu_asistan.store.db import FIRST_REVERSIBLE, rollback

    conn = connect(tmp_path / "data.db")
    conn.execute("INSERT INTO courses(code, name) VALUES ('CTIS 1', 'x')")
    assert rollback(conn, FIRST_REVERSIBLE - 1) == FIRST_REVERSIBLE - 1
    assert migrate(conn) == LATEST_VERSION
    assert conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0] == 1
    with pytest.raises(ValueError):
        rollback(conn, FIRST_REVERSIBLE - 2)
