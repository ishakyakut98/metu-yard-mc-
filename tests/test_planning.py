"""Planlama: FZ kuralı, devam sınırı, sınav çakışması, not hesabı (`odtu grade`), takvim (.ics)."""

from datetime import UTC, datetime, timedelta

import pytest
from typer.testing import CliRunner

from odtu_asistan.interfaces import cli
from odtu_asistan.services import planning as P
from odtu_asistan.services.brief import brief_headline, build_brief
from odtu_asistan.store import read
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.timeutil import to_iso

NOW = datetime(2026, 11, 11, 9, 0, tzinfo=UTC)   # Çarşamba, İstanbul 12:00
TZ = "Europe/Istanbul"
runner = CliRunner()


def iso(days: float = 0, hours: float = 0) -> str:
    return to_iso(NOW + timedelta(days=days, hours=hours))


def seed(store: Store) -> dict[str, int]:
    c = store.conn
    ids = {}
    for code, name in (("CTIS 365", "Applied Data Analysis"), ("COMD 358", "Professional Communication"),
                       ("HCIV 102", "History of Civilization II")):
        ids[code] = c.execute("INSERT INTO courses(code, name) VALUES (?, ?)", (code, name)).lastrowid
    rules = {
        "CTIS 365": "A student is required to collect 20 points (out of 70 points) till the final exam.",
        "COMD 358": "FZ = Attendance below 70% -OR- a grade average below 30 before the final paper is due.",
        "HCIV 102": "At least 75% attendance AND 20% grades accumulated during the semester",
    }
    for code, rule in rules.items():
        c.execute("INSERT INTO syllabi(course_id, source, final_requirement, fetched_at) VALUES (?, 'stars', ?, ?)",
                  (ids[code], rule, iso()))
    weights = [("Homework1", "Homework1", 1, 10), ("Homework2", "Homework2", 1, 10), ("Quiz", "Quizzes", 2, 20),
               ("Midterm:Essay/written", "Midterm", 1, 30), ("Final:Essay/written", "Final", 1, 30)]
    for i, (typ, label, count, w) in enumerate(weights):
        c.execute("INSERT INTO assessment_weights(course_id, ord, type, label, count, weight) VALUES (?, ?, ?, ?, ?, ?)",
                  (ids["CTIS 365"], i, typ, label, count, w))
    for title, raw, rng, pct in (("HW1 (Upload)", 8, "0–10", "80.00 %"), ("Quiz 1", 15, "0–20", None),
                                 ("Ders toplamı", 50, "0–100", "50.00 %")):
        c.execute("""INSERT INTO grades(source, external_id, course_id, title, item_type, grade_raw, range_text,
                     percentage_text, content_hash, first_seen, last_seen) VALUES ('moodle', ?, ?, ?, ?, ?, ?, ?,
                     'h', ?, ?)""", (title, ids["CTIS 365"], title, "course" if title == "Ders toplamı" else "mod",
                                     raw, rng, pct, iso(), iso()))
    # Devam: COMD 3 saat/hafta, 17 saatin 6'sı kaçırılmış (oran %64.71, sınır %70).
    for code, ratio, hours, attended, weekly in (("COMD 358", 64.71, 17, 11, 3), ("HCIV 102", 81.82, 11, 9, 2)):
        c.execute("INSERT INTO attendance_summary(course_id, source, ratio_text, ratio, fetched_at)"
                  " VALUES (?, 'stars', ?, ?, ?)", (ids[code], f"{ratio}%", ratio, iso()))
        c.execute("""INSERT INTO attendance(source, external_id, course_id, title, date, attended, hours, content_hash,
                     first_seen, last_seen) VALUES ('stars', ?, ?, 'W', '2026-10-01', ?, ?, 'h', ?, ?)""",
                  (code, ids[code], attended, hours, iso(), iso()))
        for h in range(weekly):
            c.execute("INSERT INTO schedule(source, course_id, weekday, start, \"end\", room, kind, spare)"
                      " VALUES ('stars', ?, 2, ?, ?, 'B-101', 'Lecture', 0)",
                      (ids[code], f"{8 + h:02d}:30", f"{9 + h:02d}:20"))
    return ids


def item(store, ids, ext, kind, course, title, due, *, ends=None, status=None, location=None):
    store.conn.execute(
        """INSERT INTO items(source, external_id, kind, course_id, title, due_at, ends_at, status, location,
           content_hash, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'h', ?, ?)""",
        ("stars" if kind == "exam" else "moodle", ext, kind, ids[course], title, due, ends, status, location,
         iso(), iso()))


@pytest.fixture
def store():
    s = Store(connect(":memory:"))
    s.ids = seed(s)
    return s


# -- FZ ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("text", "att", "points"), [
    ("FZ = Attendance below 70% -OR- a grade average below 30", 70.0, None),
    ("[Do not miss more than 50% of all the lectures] AND [collect min. 25/100 points ...]", 50.0, None),
    ("Attendance in 75% of classes AND at least 20% from other assessments", 75.0, None),
    ("At least 75% attendance AND 20% grades accumulated during the semester", 75.0, None),
    ("A student is required to collect 20 points (out of 70 points) till the final exam", None, (20.0, 70.0)),
    ("Full-time study is required during the internship.", None, None),
    (None, None, None),
])
def test_parse_fz(text, att, points):
    rule = P.parse_fz(text)
    assert rule.min_attendance == att
    assert (rule.points_needed, rule.points_out_of) == (points or (None, None))


# -- devam ---------------------------------------------------------------------------------------------

def test_attendance_limits(store):
    by = {a["course"]: a for a in P.attendance_limits(store)}
    comd = by["COMD 358"]
    # 3 saat × 14 hafta = 42; %30'u 12.6 saat; 6 kaçırıldı → 6.6 saat kaldı (limits[] ile aynı, tek ondalık).
    assert comd["can_still_miss"] == 6.6 and comd["below_now"] and comd["warn"]
    assert comd["can_still_miss"] == comd["limits"][0]["can_still_miss"]
    assert P.attendance_warning_text(comd) == ("COMD 358: oran 64.71% · FZ sınırı %70 · en fazla 6.6 saat daha "
                                               "kaçırabilirsin · şu an sınırın altında")
    hciv = by["HCIV 102"]
    assert hciv["can_still_miss"] == 5 and not hciv["warn"]  # 2×14×0.25 = 7 − 2
    assert "CTIS 365" not in by  # devam kuralı yok


def test_unrecorded_sessions_are_not_missed(store):
    # SAIS'te "/ 2": hoca yoklamayı işlemedi. Kaçırılmış sayılmaz, oran yalnızca işlenmişlerden.
    c = store.conn
    for ext, attended, hours in (("h-blank1", None, 2), ("h-blank2", None, 1)):
        c.execute("""INSERT INTO attendance(source, external_id, course_id, title, date, attended, hours,
                     content_hash, first_seen, last_seen) VALUES ('stars', ?, ?, 'W', '2026-10-08', ?, ?, 'h', ?, ?)""",
                  (ext, store.ids["HCIV 102"], attended, hours, iso(), iso()))
    hciv = next(a for a in P.attendance_limits(store) if a["course"] == "HCIV 102")
    lim = hciv["limits"][0]
    assert lim["missed_hours"] == 2 and lim["unrecorded_sessions"] == 2 and lim["unrecorded_hours"] == 3
    assert hciv["can_still_miss"] == 5 and not hciv["warn"]


def test_attendance_warning_when_budget_below_a_week(store):
    store.conn.execute("UPDATE attendance SET attended = 3 WHERE course_id = ?", (store.ids["HCIV 102"],))
    hciv = next(a for a in P.attendance_limits(store) if a["course"] == "HCIV 102")
    assert hciv["can_still_miss"] == 0 and hciv["over_budget"] and hciv["warn"]
    assert "dönem payı aşıldı" in P.attendance_warning_text(hciv)


# -- sınav çakışması -------------------------------------------------------------------------------------

def test_exam_conflicts(store):
    ids = store.ids
    item(store, ids, "e1", "exam", "CTIS 365", "Midterm", iso(3))
    item(store, ids, "e2", "exam", "COMD 358", "Midterm", iso(3, 3))
    item(store, ids, "e2m", "exam", "COMD 358", "Midterm (Moodle)", iso(3, 3))  # aynı ders: çakışma sayılmaz
    item(store, ids, "e3", "exam", "HCIV 102", "Midterm", iso(8))
    item(store, ids, "a1", "assignment", "CTIS 365", "HW2", iso(7))             # HCIV sınavından bir gün önce
    item(store, ids, "a2", "assignment", "CTIS 365", "HW3", iso(7), status="submitted")
    item(store, ids, "e4", "exam", "HCIV 102", "Quiz", iso(12))                  # tek başına: listelenmez
    got = P.exam_conflicts(store, NOW, TZ)
    assert [c["date"] for c in got] == ["2026-11-14", "2026-11-19"]
    assert got[0]["same_day_exams"] and got[0]["exam_courses"] == ["COMD 358", "CTIS 365"]
    assert not got[1]["same_day_exams"] and [d["untrusted_title"] for d in got[1]["deadlines"]] == ["HW2"]
    assert P.conflict_text(got[0]) == "14.11 Cumartesi: aynı gün 2 sınav (COMD 358, CTIS 365)"
    assert P.conflict_text(got[1]) == "19.11 Perşembe: HCIV 102 sınavı · sınav günü/öncesi 1 teslim (CTIS 365)"


def test_brief_carries_warnings(store):
    item(store, store.ids, "e1", "exam", "CTIS 365", "Midterm", iso(3))
    item(store, store.ids, "e2", "exam", "COMD 358", "Midterm", iso(3, 3))
    data = build_brief(store, NOW, TZ)
    assert data["attendance_warnings"][0].startswith("COMD 358: oran 64.71%")
    assert data["exam_conflicts"] == ["14.11 Cumartesi: aynı gün 2 sınav (COMD 358, CTIS 365)"]
    head = brief_headline(data)
    assert "devam sınırı: COMD 358" in head and "1 sınav çakışması" in head


# -- not hesabı ----------------------------------------------------------------------------------------------

def test_grade_plan_matches_grades_and_computes_targets(store):
    ref = read.resolve_course(store.conn, "ctis365")
    g = P.build_grade_plan(store, ref, (50, 70))
    comps = {c["untrusted_name"]: c for c in g["components"]}
    assert comps["Homework1"]["score"] == 80 and comps["Homework1"]["points"] == 8
    assert comps["Homework2"]["score"] is None
    assert comps["Quizzes"]["score"] == 75 and comps["Quizzes"]["done_fraction"] == 0.5  # 1 / 2 quiz
    assert g["earned"] == 15.5 and g["graded_weight"] == 20 and g["average_so_far"] == 77.5
    assert g["remaining_weight"] == 80 and g["final_weight"] == 30
    p50, p70 = g["plans"]
    assert p50["needed_avg_rest"] == round(100 * 34.5 / 80, 1)
    # Diğer kalanlar (50) %77.5 ile gelirse: 15.5 + 38.75 = 54.25 → 70 için finalden 15.75/30.
    assert p70["needed_final_if_rest_at_avg"] == 52.5
    assert g["fz"]["points_needed"] == 20 and g["fz"]["points_ok"] is False  # 15.5 < 20


def test_manual_score_overrides_and_ignores_stale_label(store):
    ref = read.resolve_course(store.conn, "ctis365")
    store.conn.execute("INSERT INTO manual_scores(course_id, component_ord, label, score, set_at)"
                       " VALUES (?, 0, 'Homework1', 100, ?)", (ref.id, iso()))
    store.conn.execute("INSERT INTO manual_scores(course_id, component_ord, label, score, set_at)"
                       " VALUES (?, 3, 'Eski Etiket', 90, ?)", (ref.id, iso()))
    comps = P.build_grade_plan(store, ref)["components"]
    assert comps[0]["score"] == 100 and comps[0]["untrusted_source"] == "elle"
    assert comps[3]["score"] is None  # syllabus değişmiş: etiket tutmuyor


def test_grade_command_set_and_clear(store, isolated_home, monkeypatch):
    file_store = Store(connect(isolated_home / "data.db"))
    seed(file_store)
    monkeypatch.setattr(cli, "utc_now", lambda: NOW)
    out = runner.invoke(cli.app, ["grade", "ctis365", "--set", "4=60", "-t", "70"])
    assert out.exit_code == 0, out.output
    assert "[4] Midterm" in out.output and "%60 → 18 puan  (elle)" in out.output
    assert "70: kalanlardan ortalama" in out.output
    assert "✗" not in out.output
    assert "✓ finalden önce 20/70: şu an 33.5, kalan en çok 20 [toplanan puan, stars]" in out.output
    cleared = runner.invoke(cli.app, ["grade", "ctis365", "--clear", "4"]).output
    assert "[4] Midterm" in cleared and "(elle)" not in cleared
    bad = runner.invoke(cli.app, ["grade", "ctis365", "--set", "9=50"])
    assert bad.exit_code == 1 and "[9] yok" in bad.output


def test_grade_without_syllabus(isolated_home):
    s = Store(connect(isolated_home / "data.db"))
    s.conn.execute("INSERT INTO courses(code, name) VALUES ('GE 250', 'Activities')")
    out = runner.invoke(cli.app, ["grade", "ge250"])
    assert out.exit_code == 1 and "ağırlık yok: `odtu grade DERS --from-moodle`" in out.output


# -- takvim ----------------------------------------------------------------------------------------------------

def test_ics_contents(store):
    ids = store.ids
    item(store, ids, "e1", "exam", "CTIS 365", "Midterm, part 1; essay", iso(3), ends=iso(3, 2), location="B-Z01")
    item(store, ids, "a1", "assignment", "COMD 358", "HW2 - CV & Cover Letter", iso(2))
    item(store, ids, "a2", "assignment", "COMD 358", "Done", iso(2), status="submitted")
    ics = P.build_ics(store, NOW, TZ)
    assert ics.startswith("BEGIN:VCALENDAR\r\n") and ics.endswith("END:VCALENDAR\r\n")
    assert all(len(line.encode()) <= 75 for line in ics.split("\r\n"))
    flat = ics.replace("\r\n ", "")
    assert "SUMMARY:Sınav: CTIS 365 · Midterm\\, part 1\\; essay" in flat
    assert "LOCATION:B-Z01" in flat and "TRIGGER:-P1D" in flat
    assert "SUMMARY:Teslim: COMD 358 · HW2 - CV & Cover Letter" in flat and "Done" not in flat
    # Ders bloğu: haftanın pazartesisinden başlayan, son sınava kadar haftalık tekrar.
    assert "DTSTART;TZID=Europe/Istanbul:20261111T083000" in flat
    assert "RRULE:FREQ=WEEKLY;BYDAY=WE;UNTIL=20261114T235959Z" in flat
    assert flat.count("BEGIN:VEVENT") == 4  # 2 ders bloğu + 1 sınav + 1 teslim
    assert P.build_ics(store, NOW + timedelta(hours=1), TZ).count("UID:") == 4
    uids = [line for line in flat.split("\r\n") if line.startswith("UID:")]
    assert uids == [line for line in P.build_ics(store, NOW, TZ).replace("\r\n ", "").split("\r\n")
                    if line.startswith("UID:")]


def test_calendar_command_and_refresh(isolated_home, monkeypatch):
    s = Store(connect(isolated_home / "data.db"))
    seed(s)
    monkeypatch.setattr(cli, "utc_now", lambda: NOW)
    settings = cli.load_settings()
    cli._refresh_calendar(settings)
    assert not (isolated_home / "odtu.ics").exists()  # oluşturulmadıysa sync dokunmaz
    out = runner.invoke(cli.app, ["calendar"])
    assert out.exit_code == 0, out.output
    assert "2 etkinlik yazıldı" in out.output and "file://" in out.output
    path = isolated_home / "odtu.ics"
    item(s, {"CTIS 365": s.conn.execute("SELECT id FROM courses WHERE code='CTIS 365'").fetchone()[0]},
         "e9", "exam", "CTIS 365", "Final", iso(30))
    cli._refresh_calendar(settings)
    assert "Sınav: CTIS 365 · Final" in path.read_text()
