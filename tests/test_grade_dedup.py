"""Madde 1: SAIS'te genel adla ("Homework (1)", tür QME) duran not Moodle'daki aynı notla eşleşir.

Yapı 28 Kasım gerçek verisinden (COMD 358); başlıklar, açıklamalar ve not değerleri değiştirildi.
"""

import json
from datetime import UTC, datetime, timedelta

from odtu_asistan.connectors.stars import _Applier
from odtu_asistan.connectors.stars_parse import GradeRow, GradesPage, StarsCourse
from odtu_asistan.grade_match import match_rows, score_pair
from odtu_asistan.harness.tools import ToolContext
from odtu_asistan.services import changes as CH
from odtu_asistan.services.grades import reconcile_grade_events
from odtu_asistan.services.grades import course_grades
from odtu_asistan.services.week import build_week
from odtu_asistan.store import read
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import GradeRecord, Store
from odtu_asistan.timeutil import to_iso
from odtu_asistan.tools.read import build_registry

TZ = "Europe/Istanbul"
NOW = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)
MOODLE_AT = to_iso(NOW - timedelta(days=30))
STARS_AT = to_iso(NOW - timedelta(days=2))


def moodle(store, cid, title, raw, rng, pct=None, ext=None):
    rec = GradeRecord(source="moodle", external_id=ext or f"m:{title}", course_id=cid, title=title,
                      item_type="mod", module="assign", grade_raw=raw, grade_text=f"{raw:.2f}",
                      range_text=rng, percentage_text=pct)
    store.upsert_grade(rec, MOODLE_AT, baseline=False)


def stars_page(*rows):
    return GradesPage(courses=[StarsCourse("COMD 358", "Professional Communication")], rows=list(rows))


def row(title, text, raw, max_text, comment, date="2026-11-26"):
    return GradeRow(code="COMD 358", category="QME", title=title, type="QME", date=date, grade_text=text,
                    grade_raw=raw, max_text=max_text, comment=comment)


PAGE = stars_page(row("Homework (1)", "3,5", 3.5, "5", "Product Pitch"),
                  row("Homework (2)", "8", 8.0, "10", "Resume & Motivation Letter"),
                  row("Midterm", "21,5", 21.5, "30", None))


def world(*, moodle_first=True):
    s = Store(connect(":memory:"))
    cid = s.conn.execute("INSERT INTO courses(code, name) VALUES ('COMD 358', 'Prof Comm')").lastrowid
    s.conn.execute("INSERT INTO course_aliases(source, external_id, external_name, course_id) "
                   "VALUES ('stars', 'COMD 358', 'COMD 358', ?)", (cid,))

    def add_moodle():
        moodle(s, cid, "HW1 - Product Pitch", 3.5, "0–5", "70.00 %")
        moodle(s, cid, "HW2 - Resume & Motivation Letter", 8.0, "0–10", "80.00 %")
        moodle(s, cid, "Ders toplamı", 11.5, "0–15", "76.67 %", ext="m:total")
        s.conn.execute("UPDATE grades SET item_type='course' WHERE external_id='m:total'")

    def add_stars():
        # ilk SAIS sync değil: önceki bir başarılı run var, ders de SAIS'te notlu → baseline değil
        s.conn.execute("""INSERT INTO grades(source, external_id, course_id, title, item_type, grade_raw,
                          grade_text, content_hash, first_seen, last_seen)
                          VALUES ('stars', 'old', ?, 'Old', 'QME', NULL, '-', 'h', 'x', 'x')""", (cid,))
        ap = _Applier(s, STARS_AT, False, TZ, "https://stars.example")
        ap.course_ids = {"COMD 358": cid}
        ap._grades(PAGE)

    if moodle_first:
        add_moodle()
        add_stars()
    else:
        add_stars()
        add_moodle()
    return s, cid


def test_score_pair_uses_number_feedback_range_value():
    st = {"id": 1, "source": "stars", "title": "Homework (1)", "item_type": "QME", "grade_raw": 3.5,
          "grade_text": "3,5", "range_text": "0–5", "feedback": "Product Pitch"}
    mo = {"id": 2, "source": "moodle", "title": "HW1 - Product Pitch", "item_type": "mod", "grade_raw": 3.5,
          "grade_text": "3.50", "range_text": "0–5", "feedback": None}
    score, why = score_pair(st, mo)
    assert score >= 0.95 and any("numara" in w for w in why)
    other = dict(mo, title="HW2 - Resume", range_text="0–10", grade_raw=8.0)
    assert score_pair(st, other)[0] == 0   # numara farklı


def test_list_grades_shadows_stars_copies():
    s, cid = world()
    d = course_grades(s, read.CourseRef(cid, "COMD 358", "x"), TZ, graded_only=True)
    titles = [(i["untrusted_title"], i["source"]) for i in d["items"]]
    assert ("HW1 - Product Pitch", "moodle") in titles and ("Midterm", "stars") in titles
    assert not any(t.startswith("Homework") for t, _ in titles)
    assert sorted(d["stars_shadowed"]) == ["Homework (1)", "Homework (2)"]
    moodle_ids = {i["untrusted_title"]: i["id"] for i in d["items"]}
    by = {x["untrusted_title"]: x for x in d["stars_shadowed_items"]}
    assert by["Homework (1)"]["shadowed_by"] == moodle_ids["HW1 - Product Pitch"]
    assert by["Homework (2)"]["shadowed_by"] == moodle_ids["HW2 - Resume & Motivation Letter"]


def test_shadowed_copies_make_no_events_and_are_not_recent():
    s, cid = world()
    kinds = [(r["kind"], r["title"]) for r in read.changes(s.conn, "2000")]
    assert ("grade_posted", "Midterm") in kinds
    assert not any(t.startswith("Homework") for _, t in kinds)
    recent = read.recent_grades(s.conn, to_iso(NOW - timedelta(days=30)), to_iso(NOW))
    assert [r["title"] for r in recent].count("Midterm") == 1
    assert not any(r["title"].startswith("Homework") for r in recent)
    week = build_week(s, NOW, TZ)
    assert not any(g["untrusted_title"].startswith("Homework") for g in week["new_grades"])
    r = build_registry().call("list_recent_grades", json.dumps({"days": 30}),
                              ToolContext(store=s, clock=lambda: NOW, tz=TZ))
    assert not any(g["untrusted_title"].startswith("Homework") for g in r["items"])


def test_earlier_events_marked_duplicate_when_moodle_arrives_later():
    s, cid = world(moodle_first=False)
    reconcile_grade_events(s)
    rows = {r["title"]: r for r in read.changes(s.conn, "2000") if r["entity"] == "grade"
            and r["source"] == "stars"}
    assert rows["Homework (1)"]["duplicate_of"] is not None
    assert rows["Midterm"]["duplicate_of"] is None
    assert CH.is_important(rows["Midterm"], NOW)
    assert not CH.is_important(rows["Homework (1)"], NOW)
    view = CH.change_view(rows["Homework (1)"], NOW, TZ)
    assert view["important"] is False and view["duplicate_of"] == rows["Homework (1)"]["duplicate_of"]


def test_borderline_match_is_a_suggestion_not_a_shadow():
    rows = [{"id": 1, "source": "stars", "title": "Quiz", "item_type": "QME", "grade_raw": 34.5,
             "grade_text": "34,5", "range_text": "0–100", "feedback": None},
            {"id": 2, "source": "moodle", "title": "Quiz 1", "item_type": "mod", "grade_raw": 30.0,
             "grade_text": "30.00", "range_text": "0–100", "feedback": None}]
    m = match_rows(rows)[1]
    assert not m.shadow and m.moodle_id == 2


def test_numeric_fields_next_to_raw_values():
    """Madde 11d: ham değer kalır, yanında grade_value / range_min / range_max (Moodle ve SAIS)."""
    s, cid = world()
    d = course_grades(s, read.CourseRef(cid, "COMD 358", "x"), TZ, graded_only=True)
    by = {i["untrusted_title"]: i for i in d["items"]}
    mid = by["Midterm"]
    assert (mid["grade"], mid["grade_value"], mid["range"], mid["range_min"], mid["range_max"]) == \
        ("21,5", 21.5, "0–30", 0.0, 30.0)
    hw = by["HW1 - Product Pitch"]
    assert hw["grade"] == "3.50" and hw["grade_value"] == 3.5 and hw["range_max"] == 5.0
    r = build_registry().call("list_recent_grades", json.dumps({"days": 30}),
                              ToolContext(store=s, clock=lambda: NOW, tz=TZ))
    assert all("grade_value" in g and "range_max" in g for g in r["items"])
