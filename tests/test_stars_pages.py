"""Sayfa haritasındaki SAIS sayfalarının ayrıştırıcıları (temizlenmiş gerçek sayfalarla)."""

from pathlib import Path

import pytest

from odtu_asistan.connectors.stars_parse import (
    StarsParseError,
    parse_curriculum,
    parse_daily_schedule,
    parse_info_card,
    parse_moodle_courses,
    parse_semester_courses,
    parse_syllabus,
    parse_taken_courses,
    parse_withdraw_info,
    semester_code,
    semester_name,
)

FIX = Path(__file__).parent / "fixtures" / "stars"


def fixture(name: str) -> str:
    return (FIX / f"{name}.html").read_text(encoding="utf-8")


def test_semester_codes_round_trip():
    assert semester_code("2026-2027 Fall") == "20261"
    assert semester_code("2025-2026\xa0Summer") == "20253"
    assert semester_name("20252") == "2025-2026 Spring"
    assert semester_code("English Preparatory School") is None and semester_name("20254") is None


def test_current_semester_courses():
    page = parse_semester_courses(fixture("courses"))
    assert (page.semester, page.semester_code, len(page.courses)) == ("2026-2027 Fall", "20261", 7)
    first = page.courses[0]
    assert (first.code, first.section, first.name, first.credits, first.ects) == (
        "CTIS 365", 1, "Applied Data Analysis", 4.0, 6.5)
    assert first.course_type == "Mandatory" and not first.withdrawn
    assert first.syllabus_path == "/syllabus/view/CTIS/365/20261?section=1"
    ge = next(c for c in page.courses if c.code == "GE 250")
    assert ge.instructors == () and ge.credits == 0.0


def test_prior_semester_marks_withdrawn_course():
    page = parse_semester_courses(fixture("semester_info"), "semester_info")
    assert page.semester_code == "20253"
    assert [(c.code, c.course_type, c.withdrawn) for c in page.courses] == [
        ("MATH 102", "General Elective", False), ("HCIV 101", "Mandatory", True)]


def test_curriculum_items_electives_and_attempts():
    cur = parse_curriculum(fixture("curriculum"))
    assert cur.program == "Information Systems and Technologies"
    assert (cur.nominal_credit_load, cur.min_course_load, cur.max_course_load) == (17, 5, 6)
    assert len(cur.items) == cur.counts["Total number of courses in the curriculum"] == 43
    assert {i.status for i in cur.items} == {"Successful", "Not graded", "Not taken"}

    first = cur.items[0]
    assert (first.year, first.term, first.code, first.grade) == (1, "Fall Semester", "CTIS 151", "A")
    # Devam satırı (kodsuz, adsız) yeni ders değil, önceki dersin eski denemesi.
    retaken = next(i for i in cur.items if i.code == "CTIS 166")
    assert retaken.grade == "C" and retaken.earlier_attempts[0].grade == "FZ"
    elective = next(i for i in cur.items if i.name == "Mathematics Elective")
    assert elective.is_elective and elective.taken_instead == "MATH 101 Calculus I"
    open_slot = next(i for i in cur.items if i.is_elective and i.status == "Not taken")
    assert open_slot.grade is None and open_slot.semester is None

    assert cur.counts["Number of not satisfied curriculum requirements"] == 19
    sets = {s.set_code: s for s in cur.elective_sets}
    assert sets["CTIS_F_MATH"].name == "Mathematics Elective" and sets["CTIS_F_MATH"].required == 1
    assert sets["CTIS_F_RE"].required == 4


def test_taken_courses_and_semester_summary():
    page = parse_taken_courses(fixture("taken_courses"))
    prep = [s for s in page.semesters if s.preparatory]
    assert [s.semester for s in prep] == ["2023-2024 Fall", "2023-2024 Spring"]
    fall = next(s for s in page.semesters if s.semester == "2024-2025 Fall")
    assert (fall.standing, fall.credits, fall.total_credits, fall.gpa) == ("HONOUR", 16.0, 16.0, None)
    assert len(page.courses) == 37
    current = next(c for c in page.courses if c.code == "COMD 358")
    assert current.semester == "2026-2027 Fall" and current.grade is None
    assert next(c for c in page.courses if c.code == "CHEM 111").grade == "A-"


def test_daily_schedule():
    day = parse_daily_schedule(fixture("schedule_daily"))
    assert day.date == "2026-11-11" and len(day.slots) == 4
    first = day.slots[0]
    assert (first.code, first.section, first.weekday, first.start, first.end) == ("COMD 358", "006", 2, "08:30", "09:20")
    assert (first.room, first.kind, first.spare) == ("FF-114", "Face-to-face Lecture", True)
    assert not day.slots[1].spare


def test_withdraw_info():
    w = parse_withdraw_info(fixture("withdraw_info"))
    assert (w.limit, w.used, w.remaining) == (4, 2, 2)
    assert (w.period_start, w.deadline) == ("2026-10-23T00:00", "2026-11-06T17:30")


def test_moodle_links():
    links = parse_moodle_courses(fixture("moodle_courses"))
    by_code = {link.code: link for link in links}
    assert by_code["COMD 358"].section == 6 and by_code["COMD 358"].srs_moodle_id == 393
    assert by_code["CTIS 290"].srs_moodle_id is None  # "Moodle course is not available"


def test_info_card_reads_only_academic_fields():
    card = parse_info_card(fixture("info_card"))
    assert (card.standing, card.gpa, card.cgpa, card.class_year) == ("SATISFACTORY", 2.85, 2.98, 3)
    assert (card.course_load_min, card.course_load_max, card.nominal_credit_load) == (5, 6, 17)
    assert (card.cohort, card.agpa, card.rank, card.rank_of) == ("2024", 2.9, 34, 120)
    assert card.advisor_email == "advisor@example.test"
    # Kimlik/aile/iletişim alanları modelde hiç yok.
    assert not {"identity", "phone", "address", "mother", "father"} & {f.lower() for f in card.__dataclass_fields__}


def test_syllabus_assessments_and_final_rule():
    s = parse_syllabus(fixture("syllabus"))
    assert (s.code, s.name, s.semester, s.section) == ("CTIS 365", "Applied Data Analysis", "2026-2027 Fall", 1)
    assert (s.credits, s.ects, s.prerequisites) == (4.0, 6.5, "CTIS 152")
    assert s.coordinator == "Derya Şahin" and s.instructors == ("Derya Şahin",)
    assert len(s.assessments) == 11 and sum(a.weight or 0 for a in s.assessments) == 100
    assert s.assessments[-1].type == "Final:Essay/written" and s.assessments[-1].weight == 30
    assert "FZ" in (s.final_requirement or "")
    assert len(s.weekly) == 14 and s.weekly[1].startswith("Chapter 1")


def test_syllabus_without_instructor_or_schedule():
    s = parse_syllabus(fixture("syllabus_ge"))
    assert s.code == "GE 250" and s.instructors == () and s.prerequisites is None  # sayfada "None"
    assert s.final_requirement is None  # sayfada "N/A"
    assert [(a.label, a.weight) for a in s.assessments] == [("Participation", 100.0)]


@pytest.mark.parametrize("parser,page", [
    (parse_semester_courses, "courses"), (parse_curriculum, "curriculum"),
    (parse_taken_courses, "taken_courses"), (parse_daily_schedule, "schedule_daily"),
    (parse_withdraw_info, "withdraw_info"), (parse_moodle_courses, "moodle_courses"),
    (parse_info_card, "info_card"), (parse_syllabus, "syllabus"),
])
def test_unexpected_page_raises_instead_of_returning_empty(parser, page):
    # Oturum düşmüş ya da sayfa değişmiş: boş sonuç "her şey silindi" sanılmasın.
    with pytest.raises(StarsParseError):
        parser("<html><body>You are logged out from SRS.</body></html>")


def test_merged_block_keeps_which_slot_is_spare():
    """Madde 17: birleşen blokta hangi saatin SAIS'te '(Spare Hour)' olduğu `slots`ta görünür."""
    from odtu_asistan.services.stars import merged_blocks

    def row(start, end, spare):
        return {"weekday": 1, "course_code": "CTIS 359", "room": "C-216", "kind": "Face-to-face Lecture",
                "start": start, "end_": end, "spare": spare, "section": "001"}

    [b] = merged_blocks([row("08:30", "09:20", 1), row("09:30", "10:20", 0)])
    assert (b["start"], b["end"], b["hours"], b["spare_hours"]) == ("08:30", "10:20", 2, 1)
    assert b["slots"] == [{"start": "08:30", "end": "09:20", "spare": True},
                          {"start": "09:30", "end": "10:20", "spare": False}]
