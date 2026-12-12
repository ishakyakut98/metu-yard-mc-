"""Adım 3 sync: notlar, ders kadrosu, rol sayıları, gruplar ve gizlilik kuralı."""

import logging
from datetime import timedelta

import pytest

from odtu_asistan.connectors.moodle_people import STAFF_ROLES, summarize_people
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store

from .moodle_world import DAY, T0, grade_item, person, standard_world
from .test_moodle_sync import NOW, run

STUDENT_NAMES = ("SINIF ARKADASI BIR", "SINIF ARKADASI IKI", "SINIF ARKADASI UC", "GIZEMLI ROL")


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("odtu_asistan.connectors.moodle_sync.time.sleep", lambda s: None)


@pytest.fixture
def store():
    return Store(connect(":memory:"))


def grades(store):
    return {r["external_id"]: r for r in store.conn.execute("SELECT * FROM grades")}


def course_id(store, code):
    return store.conn.execute("SELECT id FROM courses WHERE code = ?", (code,)).fetchone()["id"]


def dump_text(store) -> str:
    """Veritabanındaki tüm tabloların tüm metin değerleri."""
    out = []
    tables = [r["name"] for r in store.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    for t in tables:
        for row in store.conn.execute(f"SELECT * FROM {t}"):
            out.extend(str(v) for v in tuple(row) if v is not None)
    return "\n".join(out)


# -- notlar --------------------------------------------------------------------

def test_grades_applied_with_course_total_and_plain_feedback(store):
    result, _ = run(standard_world(), store)
    assert result.ok
    g = grades(store)
    assert set(g) == {"gradeitem:801", "gradeitem:802", "gradeitem:809", "gradeitem:810"}
    hw0 = g["gradeitem:801"]
    assert hw0["title"] == "HW0" and hw0["grade_raw"] == 85.0 and hw0["grade_text"] == "85.00"
    assert hw0["feedback"] == "İyi iş"           # HTML düz metne çevrildi
    assert hw0["weight_text"] == "20,00 %" and hw0["range_text"] == "0–100"
    assert g["gradeitem:809"]["title"] == "Ders toplamı" and g["gradeitem:809"]["item_type"] == "course"
    assert g["gradeitem:802"]["grade_text"] == "-" and g["gradeitem:802"]["grade_seen_at"] is None
    # Baseline: not görünme zamanı Moodle'ın notlama zamanı.
    assert hw0["grade_seen_at"] == "2025-12-12T00:00:00Z" and hw0["baseline"] == 1


def test_grade_posted_and_changed_after_baseline(store):
    world = standard_world()
    run(world, store)
    later = NOW + timedelta(hours=2)
    world.grades[101][1] = grade_item(802, "HW1", raw=70.0, graded=T0 + 3600, cmid=5055)
    result, _ = run(world, store, later)
    assert result.counts["grades_posted"] == 1
    hw1 = grades(store)["gradeitem:802"]
    assert hw1["grade_seen_at"] == "2026-01-01T02:00:00Z"   # sync anı, notlama zamanı değil

    # Not değişirse görünme zamanı da yenilenir.
    world.grades[101][1] = grade_item(802, "HW1", raw=75.0, graded=T0 + 3600, cmid=5055)
    result, _ = run(world, store, later + timedelta(hours=2))
    assert result.counts["grades_updated"] == 1
    assert grades(store)["gradeitem:802"]["grade_seen_at"] == "2026-01-01T04:00:00Z"

    # Not gizlenirse (yeniden '-') görünme zamanı boşalır.
    world.grades[101][1] = grade_item(802, "HW1", cmid=5055)
    run(world, store, later + timedelta(hours=4))
    assert grades(store)["gradeitem:802"]["grade_seen_at"] is None


def test_new_grade_item_with_grade_after_baseline_is_posted(store):
    world = standard_world()
    run(world, store)
    world.grades[102].append(grade_item(811, "Quiz 1", module="quiz", raw=9.0, graded=T0 - 90 * DAY))
    result, _ = run(world, store, NOW + timedelta(hours=2))
    assert result.counts["grades_posted"] == 1
    assert grades(store)["gradeitem:811"]["grade_seen_at"] == "2026-01-01T02:00:00Z"


def test_first_grades_of_existing_course_are_baseline(store):
    """Adım 3'ten önceki depolarda ilk not sync'i eski notları 'yeni girildi' saymaz."""
    world = standard_world()
    saved = world.grades
    world.grades = {}
    run(world, store)
    world.grades = saved
    result, _ = run(world, store, NOW + timedelta(hours=2))
    assert result.counts.get("grades_posted", 0) == 0
    assert grades(store)["gradeitem:801"]["grade_seen_at"] == "2025-12-12T00:00:00Z"


def test_removed_grade_item_and_failed_course_untouched(store):
    world = standard_world()
    run(world, store)
    world.grades[101] = [g for g in world.grades[101] if g["id"] != 802]
    world.failing["gradereport_user_get_grade_items:102"] = "nopermissiontoviewgrades"
    world.grades[102] = []
    result, _ = run(world, store, NOW + timedelta(hours=2))
    assert not result.ok
    assert "gradereport_user_get_grade_items[102]:nopermissiontoviewgrades" in result.errors
    g = grades(store)
    assert g["gradeitem:802"]["removed_at"] is not None
    assert g["gradeitem:810"]["removed_at"] is None       # başarısız dersin kaydına dokunulmadı


def test_dropped_course_grades_removed(store):
    world = standard_world()
    run(world, store)
    world.courses = world.courses[:1]
    run(world, store, NOW + timedelta(hours=2))
    assert grades(store)["gradeitem:810"]["removed_at"] is not None


# -- kadro, sayılar, gruplar ------------------------------------------------------

def test_staff_counts_groups_and_instructor(store):
    run(standard_world(), store)
    cid = course_id(store, "CTIS 365")
    staff = [(r["fullname"], r["role"]) for r in store.conn.execute(
        "SELECT fullname, role FROM course_staff WHERE course_id = ? ORDER BY id", (cid,))]
    assert staff == [("Prof. Ayşe Hoca", "editingteacher"), ("Ali Asistan", "ta_editing"),
                     ("Can Okutman", "teacher")]
    counts = dict(store.conn.execute(
        "SELECT role, count FROM course_role_counts WHERE course_id = ?", (cid,)).fetchall())
    assert counts == {"editingteacher": 1, "ta_editing": 1, "teacher": 1, "student": 3, "auditor": 1}
    assert store.conn.execute("SELECT instructor FROM courses WHERE id = ?", (cid,)).fetchone()[0] \
        == "Prof. Ayşe Hoca"
    groups = [r["name"] for r in store.conn.execute(
        "SELECT name FROM course_groups WHERE course_id = ?", (cid,))]
    assert groups == ["Section 2"]
    hciv = course_id(store, "HCIV 101")
    assert store.conn.execute("SELECT COUNT(*) FROM course_groups WHERE course_id = ?", (hciv,)).fetchone()[0] == 0


def test_roster_stored_but_never_logged(store, caplog):
    # Adım 4 (Kemal'in kararı, 2026-11-10): öğrenciler de depoda; loglara yine girmez.
    caplog.set_level(logging.DEBUG)
    run(standard_world(), store)
    text = dump_text(store)
    for name in STUDENT_NAMES:
        assert name in text, name
        assert name not in caplog.text, name
    # Kadro tablosu yine yalnızca öğretim rollerini alır.
    staff = {r["fullname"] for r in store.conn.execute("SELECT fullname FROM course_staff")}
    assert not staff & set(STUDENT_NAMES)


def test_failed_people_call_keeps_old_staff_and_retries(store):
    world = standard_world()
    run(world, store)
    cid = course_id(store, "CTIS 365")
    world.people[101] = []
    world.failing["core_enrol_get_enrolled_users:101"] = "nopermissions"
    later = NOW + timedelta(hours=25)
    result, _ = run(world, store, later)
    assert "core_enrol_get_enrolled_users[101]:nopermissions" in result.errors
    assert store.conn.execute("SELECT COUNT(*) FROM course_staff WHERE course_id = ?", (cid,)).fetchone()[0] == 3
    # Başarısız dersin tazelik zamanı ilerlemedi: bir sonraki sync yeniden dener.
    del world.failing["core_enrol_get_enrolled_users:101"]
    _, fake = run(world, store, later + timedelta(hours=2))
    assert [f["courseid"] for f in fake.calls("core_enrol_get_enrolled_users")] == ["101"]


def test_failed_groups_call_keeps_old_groups(store):
    world = standard_world()
    run(world, store)
    world.groups = []
    world.failing["core_group_get_course_user_groups"] = "accessexception"
    run(world, store, NOW + timedelta(hours=25))
    assert store.conn.execute("SELECT COUNT(*) FROM course_groups").fetchone()[0] == 1


def test_summarize_people_allowlist():
    s = summarize_people([person(1, "A", "editingteacher", "student"), person(2, "B", "weird"),
                          {"id": 3, "fullname": "C"}, "bozuk"])
    assert [(m.fullname, m.role) for m in s.staff] == [("A", "editingteacher")]
    assert s.role_counts == {"(rolsüz)": 1, "editingteacher": 1, "student": 1, "weird": 1}
    assert "weird" not in STAFF_ROLES and s.instructors == ["A"]
