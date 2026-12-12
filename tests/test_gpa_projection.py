"""GPA senaryosu (ODTÜ harfleri): SAIS toplamları + bu dönemin harfleri; tekrar alınan derste eski not çıkar."""

import json
from datetime import UTC, datetime

import pytest

from odtu_asistan.harness.tools import ToolContext
from odtu_asistan.services.gpa import GpaError, project_gpa
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.tools.read import build_registry

NOW = datetime(2026, 11, 12, 9, 0, tzinfo=UTC)


@pytest.fixture
def store():
    s = Store(connect(":memory:"))
    c = s.conn
    c.execute("""INSERT INTO semester_records(source, semester, ord, cumgpa, total_credits, total_points,
                 first_seen, last_seen) VALUES ('stars', '2025-2026 Spring', 1, 3.0, 20, 60, 'x', 'x')""")
    c.execute("INSERT INTO semester_records(source, semester, ord, credits, first_seen, last_seen) "
              "VALUES ('stars', '2026-2027 Fall', 0, 10, 'x', 'x')")

    def lg(sem, code, letter, credits, points=None, repeating=None):
        c.execute("""INSERT INTO letter_grades(source, external_id, semester, code, name, letter, credits, points,
                     repeating, first_seen, last_seen) VALUES ('stars', ?, ?, ?, ?, ?, ?, ?, ?, 'x', 'x')""",
                  (f"{sem}:{code}", sem, code, code, letter, credits, points, repeating))

    lg("2024-2025 Spring", "TURK 102", "CC", 2, 4.0)
    lg("2025-2026 Fall", "TURK 102", "W", 2, 0.0, "2024-2025 Spring TURK 102")   # sayılmaz; zincirde geri git
    lg("2026-2027 Fall", "TURK 102", None, 2, None, "2025-2026 Fall TURK 102")
    lg("2026-2027 Fall", "CTIS 365", None, 4)
    lg("2026-2027 Fall", "CTIS 359", None, 4)
    lg("2026-2027 Fall", "CTIS 290", None, 0)                                   # kredisiz: hesaba girmez
    return s


def test_all_a_with_repeat_replacing_old_counted_attempt(store):
    p = project_gpa(store, {}, "aa")
    assert [r["course"] for r in p["courses"]] == ["TURK 102", "CTIS 365", "CTIS 359"]
    assert p["courses"][0]["replaces"] == "2024-2025 Spring CC"
    # (60 - 4 + 40) / (20 - 2 + 10)
    assert p["semester_gpa"] == 4.0 and p["cgpa"] == round(96 / 28, 2) and p["total_credits"] == 28
    assert p["base"]["cgpa"] == 3.0


def test_per_course_letters_and_errors(store):
    p = project_gpa(store, {"ctis-365": "CC", "CTIS 359": "CB", "TURK 102": "BA"})
    assert p["semester_gpa"] == round((8 + 10 + 7) / 10, 2)
    assert p["standing_by_semester_gpa"] is None
    assert project_gpa(store, {}, "BB")["standing_by_semester_gpa"] == "Onur"
    assert project_gpa(store, {}, "BA")["standing_by_semester_gpa"] == "Yüksek Onur"
    with pytest.raises(GpaError) as e:
        project_gpa(store, {"CTIS 365": "AA"})
    assert e.value.code == "letters_needed" and e.value.extra["missing"] == ["TURK 102", "CTIS 359"]
    with pytest.raises(GpaError) as e:
        project_gpa(store, {}, "Q")
    assert e.value.code == "bad_letter"
    with pytest.raises(GpaError) as e:
        project_gpa(store, {"MATH 101": "AA"}, "AA")
    assert e.value.code == "unknown_course"


def test_tool(store):
    r = build_registry().call("project_gpa", json.dumps({"default_letter": "AA"}), ToolContext(store=store, clock=lambda: NOW))
    assert r["projection"]["cgpa"] == round(96 / 28, 2)
    err = build_registry().call("project_gpa", "{}", ToolContext(store=store, clock=lambda: NOW))
    assert err["error"]["code"] == "letters_needed" and "CTIS 365" in err["error"]["courses"]


def test_no_transcript():
    with pytest.raises(GpaError) as e:
        project_gpa(Store(connect(":memory:")), {}, "AA")
    assert e.value.code == "no_transcript"


def test_include_remaining_curriculum(store):
    c = store.conn
    for i, (code, name, status, cr) in enumerate([
            ("CTIS 411", "Senior Project I", "Not taken", None), (None, "Information Systems Elective", "Not taken", None),
            ("CTIS 310", "Semester Internship", "Not taken", None), ("TURK 304", "Turkish II", "Not taken", None),
            ("CTIS 151", "Intro", "Successful", 4.0), ("CTIS 456", "Senior Project II", "Not taken", 4.0)]):
        c.execute("INSERT INTO curriculum_items(source, ord, year, term, code, name, status, credits) "
                  "VALUES ('stars', ?, 4, 'Fall Semester', ?, ?, ?, ?)", (i, code, name, status, cr))
    p = project_gpa(store, {}, "AA", include_remaining=True, remaining_letter="BB", course_credits={"ctis 411": 5})
    rem = p["remaining"]
    assert [(r["course"], r["credits"], r["credits_assumed"]) for r in rem["courses"]] == [
        ("CTIS 411", 5.0, False), ("Information Systems Elective", 3.0, True), ("CTIS 456", 4.0, False)]
    assert rem["excluded_no_gpa"] == ["CTIS 310", "TURK 304"] and rem["letter"] == "BB"
    assert p["cgpa_after_semester"] == round(96 / 28, 2)
    assert p["cgpa"] == round((96 + 3 * 12) / (28 + 12), 2)

    # SAIS sync'in okuduğu krediler (course_credits) varsayımın yerine geçer; seçmeli yuva set koduyla eşlenir.
    c.execute("INSERT INTO elective_sets(source, name, required, set_code) "
              "VALUES ('stars', 'Information Systems Elective', 4, 'CTIS_F_RE')")
    for key, cr, uniform in (("CTIS 411", 3.0, 1), ("CTIS_F_RE", 4.0, 0)):
        c.execute("INSERT INTO course_credits(source, key, credits, uniform, origin, fetched_at) "
                  "VALUES ('stars', ?, ?, ?, 'test', '2026-11-12T00:00:00Z')", (key, cr, uniform))
    rem = project_gpa(store, {}, "AA", include_remaining=True, remaining_letter="BB")["remaining"]
    assert [(r["course"], r["credits"], r["credits_assumed"], r.get("credits_typical", False))
            for r in rem["courses"]] == [("CTIS 411", 3.0, False, False),
                                         ("Information Systems Elective", 4.0, False, True),
                                         ("CTIS 456", 4.0, False, False)]
    assert rem["assumed_credit_count"] == 0


def test_cli_gpa_remaining(store, isolated_home, monkeypatch):
    from typer.testing import CliRunner

    from odtu_asistan.interfaces import cli
    monkeypatch.setattr(cli, "_open_store", lambda settings: store)
    store.conn.execute("INSERT INTO curriculum_items(source, ord, year, term, code, name, status) "
                       "VALUES ('stars', 0, 4, 'Fall Semester', 'CTIS 411', 'Senior Project I', 'Not taken')")
    out = CliRunner().invoke(cli.app, ["gpa", "--if", "AA", "-r"])
    assert out.exit_code == 0, out.output
    assert "mezuniyette CGPA" in out.output and "CTIS 411" in out.output and "varsayıldı" in out.output


@pytest.mark.parametrize("key", ["CTIS365", "ctis-365", "CTIS_365", "'CTIS 365'", "CTIS 365"])
def test_course_code_spellings(store, key):
    p = project_gpa(store, {key: "'CC'"}, "AA")
    assert next(r for r in p["courses"] if r["course"] == "CTIS 365")["letter"] == "CC"


def test_prompt_points_to_calculation_tools():
    from datetime import datetime as dt

    from odtu_asistan.harness.prompts import system_prompt
    text = system_prompt(dt(2026, 11, 12, tzinfo=UTC), "Europe/Istanbul")
    assert "henüz yok" not in text and "hesaplama yapma" not in text
    for name in ("calc_needed_grade", "project_gpa", "include_remaining", "search_mail", "create_draft",
                 "get_syllabus_text", "list_grades"):
        assert name in text, name


def test_credit_summary_counts_repeats_withdrawals_and_failures(store):
    from odtu_asistan.services.gpa import credit_summary
    c = store.conn

    def lg(sem, code, letter, credits, points=None, repeating=None):
        c.execute("""INSERT INTO letter_grades(source, external_id, semester, code, name, letter, credits, points,
                     repeating, first_seen, last_seen) VALUES ('stars', ?, ?, ?, ?, ?, ?, ?, ?, 'x', 'x')""",
                  (f"{sem}:{code}", sem, code, code, letter, credits, points, repeating))

    lg("2024-2025 Spring", "CTIS 166", "FF", 3, 0.0)
    lg("2025-2026 Spring", "CTIS 166", "CC", 3, 6.0, "2024-2025 Spring CTIS 166")
    lg("2025-2026 Spring", "MATH 101", "FD", 4, 2.0)
    lg("2025-2026 Spring", "HIST 2201", "U", 0, 0.0)
    s = credit_summary(c)
    # TURK 102 CC (2) + CTIS 166 CC (3) + MATH 101 FD (4); FF tekrarla çıktı, W ve U sayılmaz.
    assert s["cgpa_credits"] == 9 and s["passed_credits"] == 5 and s["passed_courses"] == 2
    assert s["failed_not_repeated"] == ["MATH 101 FD (2025-2026 Spring, 4 kr)"]
    assert s["replaced_by_repeat"] == ["CTIS 166 FF (2024-2025 Spring, 3 kr)"]
    assert s["withdrawn"] == ["TURK 102 W (2025-2026 Fall, 2 kr)"]
    assert s["in_progress_credits"] == 10 and s["in_progress_courses"] == ["TURK 102", "CTIS 365", "CTIS 359"]


def test_curriculum_uses_same_credit_source_as_projection(store):
    """Madde 11b: get_curriculum(status='Not taken') krediyi project_gpa ile aynı kaynaktan gösterir."""
    import json as _json
    from datetime import UTC, datetime

    from odtu_asistan.harness.tools import ToolContext
    from odtu_asistan.tools.read import build_registry

    c = store.conn
    c.execute("INSERT INTO curriculum_items(source, ord, year, term, code, name, status) "
              "VALUES ('stars', 90, 4, 'Fall', 'CTIS 487', 'Capstone', 'Not taken')")
    c.execute("INSERT INTO curriculum_items(source, ord, year, term, code, name, status) "
              "VALUES ('stars', 91, 4, 'Fall', NULL, 'Technical Elective', 'Not taken')")
    c.execute("INSERT INTO elective_sets(source, name, required, set_code) VALUES ('stars', 'Technical Elective', 1, "
              "'CTIS_TE')")
    for key, cr, uni in (("CTIS 487", 4, 1), ("CTIS_TE", 3, 0)):
        c.execute("INSERT INTO course_credits(source, key, credits, uniform, origin, fetched_at) "
                  "VALUES ('stars', ?, ?, ?, 'x', 'x')", (key, cr, uni))
    r = build_registry().call("get_curriculum", _json.dumps({"status": "Not taken"}),
                              ToolContext(store=store, clock=lambda: datetime(2026, 11, 28, tzinfo=UTC)))
    by = {(i["code"] or i["untrusted_name"]): i for i in r["items"]}
    assert by["CTIS 487"]["credits"] == 4 and by["CTIS 487"]["credits_source"] == "course_credits"
    assert by["Technical Elective"]["credits"] == 3 and by["Technical Elective"]["credits_typical"] is True
    from odtu_asistan.services.gpa import remaining_items

    proj = {x["course"]: x["credits"] for x in remaining_items(store.conn)}
    assert proj["CTIS 487"] == 4 and proj["Technical Elective"] == 3
