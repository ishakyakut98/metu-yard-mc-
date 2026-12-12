"""Adım 3 tool'ları ve servisleri: notlar, haftalık görünüm, ders özeti, yetenek listesi."""

import json
from datetime import timedelta

import pytest

from odtu_asistan.harness.tools import Level
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.tools.read import build_registry

from .harness_world import ASK_AT, SYNC_AT, ctx_at, no_sleep, sync  # noqa: F401
from .moodle_world import DAY, T0, assignment, discussion, grade_item, standard_world


@pytest.fixture
def world():
    return standard_world()


@pytest.fixture
def store(world):
    s = Store(connect(":memory:"))
    sync(world, s)
    return s


def call(store, name, at=ASK_AT, **args):
    return build_registry().call(name, json.dumps(args), ctx_at(store, at))


# -- list_grades -------------------------------------------------------------------

def test_list_grades_items_total_and_untrusted_fields(store):
    r = call(store, "list_grades", course="ctis365")
    assert r["course"] == "CTIS 365" and r["count"] == 2
    hw0, hw1 = r["items"]
    assert hw0["untrusted_title"] == "HW0" and hw0["graded"] is True and hw0["grade"] == "85.00"
    assert hw0["percentage"] == "85.00 %" and hw0["weight"] == "20,00 %" and hw0["range"] == "0–100"
    assert hw0["untrusted_feedback"] == "İyi iş"
    assert hw0["posted_local"] == "2025-12-12T03:00+03:00"
    assert hw1["graded"] is False and hw1["grade"] is None and "percentage" not in hw1
    assert r["course_total"]["untrusted_title"] == "Ders toplamı"
    assert "moodle" in r["freshness"]


def test_list_grades_requires_course_and_reports_unknown(store):
    r = call(store, "list_grades")
    assert r["error"]["code"] == "invalid_arguments"
    r = call(store, "list_grades", course="MATH 999")
    assert r["error"]["code"] == "course_not_found" and "CTIS 365" in r["error"]["courses"]


def test_list_grades_empty_course_note(store, world):
    r = call(store, "list_grades", course="HCIV 101")
    assert r["count"] == 1 and r["course_total"] is None


# -- list_recent_grades ----------------------------------------------------------------

def test_recent_grades_after_new_posting(store, world):
    world.grades[102][0] = grade_item(810, "Essay", raw=72.5, graded=T0 - 100 * DAY, feedback="<b>Kısa</b>")
    later = SYNC_AT + timedelta(hours=2)
    sync(world, store, later)
    r = call(store, "list_recent_grades", at=later + timedelta(minutes=5))
    assert [i["untrusted_title"] for i in r["items"]] == ["Essay"]
    essay = r["items"][0]
    assert essay["course"] == "HCIV 101" and essay["grade"] == "72.50"
    assert essay["posted_local"] == "2026-01-01T05:00+03:00"
    # Baseline notu (20 gün önce) 7 günlük pencerede değil; ders toplamı hiç listelenmez.
    r = call(store, "list_recent_grades", days=30, at=later)
    assert [i["untrusted_title"] for i in r["items"]] == ["Essay", "HW0"]
    r = call(store, "list_recent_grades", days=30, course="CTIS 365", at=later)
    assert [i["untrusted_title"] for i in r["items"]] == ["HW0"]


# -- get_week -----------------------------------------------------------------------------

def test_week_sections(store, world):
    world.assignments.append(assignment(58, 102, "Reflection", T0 - 2 * DAY))
    world.discussions[903] = [discussion(4001, "Quiz moved", "<p>Tuesday</p>", T0 + 3600)]
    world.grades[101][1] = grade_item(802, "HW1", raw=60.0, cmid=5055)
    later = SYNC_AT + timedelta(hours=2)
    sync(world, store, later)

    w = call(store, "get_week", at=later)
    assert [i["untrusted_title"] for i in w["upcoming"]] == ["Quiz 1", "HW1"]
    overdue = {i["untrusted_title"]: i for i in w["overdue_unsubmitted"]}
    # Essay teslim edildi → yok; Reflection yeni ve teslim edilmedi; HW0 14 günden eski → yok.
    assert set(overdue) == {"Reflection"} and overdue["Reflection"]["status"] == "new"
    assert [g["untrusted_title"] for g in w["new_grades"]] == ["HW1"]
    assert "untrusted_feedback" not in w["new_grades"][0]
    assert [a["untrusted_title"] for a in w["announcements"]] == ["Quiz moved", "Midterm room"]
    added = {g["course"]: g for g in w["added"]}
    assert [i["untrusted_title"] for i in added["HCIV 101"]["items"]] == ["Reflection"]
    assert w["freshness"]["moodle"]["stale"] is False


def test_week_groups_added_items_with_more_count(store, world):
    for i in range(7):
        world.assignments.append(assignment(100 + i, 101, f"Lab {i}", T0 + 30 * DAY))
    later = SYNC_AT + timedelta(hours=2)
    sync(world, store, later)
    w = call(store, "get_week", at=later)
    ctis = next(g for g in w["added"] if g["course"] == "CTIS 365")
    assert ctis["count"] >= 7 and len(ctis["items"]) == 5 and ctis["more"] == ctis["count"] - 5
    assert [i["untrusted_title"] for i in ctis["items"]][:1] == ["Lab 6"]  # en yeni önce


# -- get_course_overview ------------------------------------------------------------------

def test_course_overview_everything(store):
    c = call(store, "get_course_overview", course="CTIS 365")
    assert c["course"]["label"] == "CTIS 365" and c["course"]["instructor"] == "Prof. Ayşe Hoca"
    assert [(s["name"], [r["role"] for r in s["roles"]]) for s in c["staff"]] == [
        ("Prof. Ayşe Hoca", ["editingteacher"]), ("Ali Asistan", ["ta_editing"]), ("Can Okutman", ["teacher"])]
    assert c["people"]["role_counts"]["student"] == 3 and "note" in c["people"]
    assert c["untrusted_my_groups"] == ["Section 2"]
    assert c["course_total"]["grade"] == "85.00"
    assert [g["untrusted_title"] for g in c["grades"]] == ["HW0", "HW1"]
    assert [i["untrusted_title"] for i in c["upcoming"]["items"]] == ["HW1"]
    assert c["item_counts"]["assignment"] == 2
    assert "SINIF ARKADASI" not in json.dumps(c, ensure_ascii=False)


def test_course_overview_partial_name_and_unknown(store):
    assert call(store, "get_course_overview", course="hciv")["course"]["label"] == "HCIV 101"
    r = call(store, "get_course_overview", course="MATH 999")
    assert r["error"]["code"] == "course_not_found"


# -- list_features ---------------------------------------------------------------------------

def test_list_features_matches_registry(store):
    reg = build_registry()
    r = reg.call("list_features", "{}", ctx_at(store))
    names = [t["name"] for t in r["tools"]]
    assert names == [t.name for t in reg.visible()]
    assert "list_features" in names and "get_week" in names
    assert any(c["name"] == "odtu week" for c in r["commands"])
    assert {d["source"] for d in r["data_sources"]} == {"Moodle", "SAIS", "Okul maili"}


def test_all_tools_are_read_level():
    assert all(t.level == Level.READ for t in build_registry().visible())


def test_course_overview_merges_roles_of_same_person(store, world):
    from .moodle_world import person
    world.people[101].append(person(2, "Ali Asistan", "teacher"))
    world.people[101] = [p for p in world.people[101] if p["fullname"] != "Can Okutman"]
    store.conn.execute("DELETE FROM course_people_meta")
    sync(world, store, SYNC_AT + timedelta(hours=2))
    c = call(store, "get_course_overview", course="CTIS 365", at=SYNC_AT + timedelta(hours=2))
    ali = next(s for s in c["staff"] if s["name"] == "Ali Asistan")
    assert [r["role"] for r in ali["roles"]] == ["ta_editing", "teacher"]
    assert len(c["staff"]) == 2


def test_grade_texts_html_entities_unescaped(store, world):
    world.grades[102][0]["rangeformatted"] = "0&ndash;100"
    sync(world, store, SYNC_AT + timedelta(hours=2))
    r = call(store, "list_grades", course="HCIV 101", at=SYNC_AT + timedelta(hours=2))
    assert r["items"][0]["range"] == "0–100"
