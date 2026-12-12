"""Madde 10: syllabus'taki harf tablosu okunur; hedefler harf olarak verilebilir, varsayılan hedefler harf sınırları."""

import json

import pytest

from odtu_asistan.harness.tools import ToolContext
from odtu_asistan.services import planning as P
from odtu_asistan.services import syllabus_rules as R
from odtu_asistan.store import read
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.tools.read import build_registry

from .test_grade_rules import FIX, _grade, _moodle

# CTIS 359 syllabus'ındaki tablo (ders metni)
SCALE = ("Passing grades range from A to D; F or FX is a fail. <45 F/FX 45-50 D 50-54 D+ 54-58 C- 58-62 C 62-66 C+ "
         "66-70 B- 70-74 B 74-78 B+ 78-82 A- >82 A Minimum Requirements to Qualify for the Final Exam")


def test_parse_ctis359_table():
    scale, rule = R.parse_letter_scale(SCALE)
    assert len(scale) == 11 and rule == "unknown"
    assert scale[0] == {"letter": "F/FX", "min": 0, "max": 45} and scale[-1] == {"letter": "A", "min": 82, "max": 100}
    assert R.letter_for(74, scale) == "B+" and R.letter_for(73.9, scale) == "B"


@pytest.mark.parametrize("text", ["A: 90-100, A-: 85-89.99, B+: 80-84.99, B: 75-79.99, B-: 70-74.99, C: 60-69.99, "
                                  "F: 0-59.99"])
def test_letter_first_explicit_boundaries(text):
    scale, rule = R.parse_letter_scale(text)
    assert len(scale) == 7 and rule == "explicit" and scale[-1]["letter"] == "A"


def test_no_table_no_scale():
    assert R.parse_letter_scale((FIX / "comd358.txt").read_text(encoding="utf-8")) == ([], None)


@pytest.fixture
def store():
    s = Store(connect(":memory:"))
    c359 = s.conn.execute("INSERT INTO courses(code, name) VALUES ('CTIS 359', 'x')").lastrowid
    text = (FIX / "ctis359.txt").read_text(encoding="utf-8") + "\n" + SCALE
    s.conn.execute(
        """INSERT INTO moodle_syllabus(course_id, file_name, fingerprint, text_hash, status, method, rules, parsed_at)
           VALUES (?, 's.pdf', 'f', ?, 'ok', 'kural', ?, '2026-11-15T00:00:00Z')""",
        (c359, R.text_hash(text), R.parse_rules(text).to_json()))
    _grade(s, c359, "Quiz 1", 34.5, "0–100")
    comd = s.conn.execute("INSERT INTO courses(code, name) VALUES ('COMD 358', 'x')").lastrowid
    _moodle(s, comd, "comd358")
    return s


def call(store, name, **args):
    return build_registry().call(name, json.dumps(args), ToolContext(store=store, clock=lambda: P.from_iso(
        "2026-11-28T09:00:00Z")))


def test_get_syllabus_returns_scale(store):
    r = call(store, "get_syllabus", course="CTIS 359")
    assert len(r["letter_scale"]) == 11 and r["boundary_rule"] == "unknown" and r["letter_scale_note"]


def test_letter_targets(store):
    r = call(store, "calc_needed_grade", course="CTIS 359", targets=["B", "A-"])
    plans = r["grade"]["plans"]
    assert [(p["target"], p["letter"]) for p in plans] == [(70, "B"), (78, "A-")]
    bad = call(store, "calc_needed_grade", course="CTIS 359", targets=["Z"])
    assert bad["error"]["code"] == "invalid_arguments"
    unknown = call(store, "calc_needed_grade", course="CTIS 359", targets=["A+"])
    assert unknown["error"]["code"] == "unknown_letter"


def test_default_targets_are_letter_minimums(store):
    plan = P.build_grade_plan(store, read.resolve_course(store.conn, "CTIS 359"))
    assert plan["targets_source"] == "letter_scale"
    assert [p["letter"] for p in plan["plans"]][:2] == ["D", "D+"] and plan["plans"][-1]["target"] == 82
    assert all("letter" in p for p in plan["plans"])


def test_course_without_table_unchanged(store):
    plan = P.build_grade_plan(store, read.resolve_course(store.conn, "COMD 358"))
    assert [p["target"] for p in plan["plans"]] == [50, 60, 70, 80, 90]
    assert all("letter" not in p for p in plan["plans"]) and plan["letter_scale"] is None
    r = call(store, "calc_needed_grade", course="COMD 358", targets=["B"])
    assert r["error"]["code"] == "no_letter_scale"
