"""`odtu grades` / list_grades: Moodle esas; SAIS notu yalnızca Moodle'da karşılığı yoksa."""

import json
from datetime import UTC, datetime

from typer.testing import CliRunner

from odtu_asistan.harness.tools import ToolContext
from odtu_asistan.interfaces import cli
from odtu_asistan.services import planning as P
from odtu_asistan.services.grades import build_grades
from odtu_asistan.store import read
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.tools.read import build_registry

NOW = datetime(2026, 11, 12, 9, 0, tzinfo=UTC)
runner = CliRunner()


def seed(store):
    c = store.conn
    ids = {code: c.execute("INSERT INTO courses(code, name) VALUES (?, ?)", (code, code)).lastrowid
           for code in ("CTIS 359", "COMD 358", "HCIV 101")}

    def g(src, course, title, typ, raw, rng, pct=None):
        c.execute("""INSERT INTO grades(source, external_id, course_id, title, item_type, grade_raw, grade_text,
                     range_text, percentage_text, content_hash, first_seen, last_seen)
                     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'h', 'x', 'x')""",
                  (src, f"{src}-{course}-{title}", ids[course], title, typ, raw,
                   None if raw is None else str(raw), rng, pct))

    g("moodle", "CTIS 359", "Quiz 1", "mod", 30, "0–100", "30.00 %")   # Moodle'da da var → SAIS gizlenir
    g("stars", "CTIS 359", "Quiz", "QME", 30, "0–100")       # aynı değer, tek quiz → aynı not
    g("stars", "CTIS 359", "Midterm", "MDT", 70, "0–100")               # Moodle'da yok → kalır
    g("moodle", "COMD 358", "HW1 - Elevator Pitch", "mod", 4.5, "0–5", "90.00 %")
    g("moodle", "COMD 358", "HW2 - CV", "mod", None, "0–100")
    g("moodle", "COMD 358", "Ders toplamı", "course", 4.5, "0–5", "90.00 %")
    g("moodle", "HCIV 101", "Ders toplamı", "course", None, "0–0")       # boş ders listelenmez
    return ids


def store_():
    s = Store(connect(":memory:"))
    s.ids = seed(s)
    return s


def test_moodle_wins_and_empty_courses_hidden():
    s = store_()
    d = build_grades(s, NOW, "Europe/Istanbul")
    by = {c["course"]: c for c in d["courses"]}
    assert set(by) == {"CTIS 359", "COMD 358"}
    ctis = by["CTIS 359"]
    assert [(i["untrusted_title"], i["source"]) for i in ctis["items"]] == [("Quiz 1", "moodle"), ("Midterm", "stars")]
    assert ctis["stars_shadowed"] == ["Quiz"]
    comd = by["COMD 358"]
    assert (comd["count"], comd["graded"]) == (2, 1) and comd["course_total"]["percentage"] == "90.00 %"
    only = build_grades(s, NOW, "Europe/Istanbul", graded_only=True)
    assert [i["untrusted_title"] for c in only["courses"] for i in c["items"]] == ["HW1 - Elevator Pitch",
                                                                                  "Quiz 1", "Midterm"]


def test_list_grades_tool_uses_same_rule():
    s = store_()
    r = build_registry().call("list_grades", json.dumps({"course": "CTIS 359"}),
                              ToolContext(store=s, clock=lambda: NOW))
    assert [i["source"] for i in r["items"]] == ["moodle", "stars"] and r["stars_shadowed"] == ["Quiz"]
    assert "Moodle esastır" in r["note"]


def test_grade_plan_prefers_moodle_score():
    s = store_()
    cid = s.ids["CTIS 359"]
    s.conn.execute("INSERT INTO assessment_weights(course_id, ord, type, label, count, weight) "
                   "VALUES (?, 0, 'Quiz', 'Quiz', 1, 100)", (cid,))
    plan = P.build_grade_plan(s, read.CourseRef(cid, "CTIS 359", "CTIS 359"))
    assert plan["components"][0]["score"] == 30.0


def test_cli_grades(isolated_home):
    seed(Store(connect(isolated_home / "data.db")))
    out = runner.invoke(cli.app, ["grades"])
    assert out.exit_code == 0, out.output
    assert "Quiz 1" in out.output and "Midterm" in out.output and "[SAIS]" in out.output
    assert "HCIV 101" not in out.output and "Moodle toplamı 4.5" in out.output
    one = runner.invoke(cli.app, ["grades", "comd358", "-g"])
    assert "HW1" in one.output and "HW2" not in one.output
