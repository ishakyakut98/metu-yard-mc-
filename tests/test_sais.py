"""SAIS (student.metu.edu.tr) ayrıştırma ve depoya yazma: sentetik sayfa (tests/fixtures/sais)."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from odtu_asistan.config import imap_login_name, odtuclass_url
from odtu_asistan.connectors.sais import MINOR_SOURCE, apply_sais
from odtu_asistan.connectors.sais_parse import parse_sais
from odtu_asistan.connectors.stars_parse import StarsParseError
from odtu_asistan.services.gpa import minor_summary, project_gpa
from odtu_asistan.store import read
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store

FIXTURE = Path(__file__).parent / "fixtures" / "sais" / "content.html"
NOW = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)


@pytest.fixture
def html() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def test_parse_status_and_programs(html):
    page = parse_sais(html)
    assert page.errors == ()
    assert page.status.cgpa == 3.39 and page.status.standing == "Honor" and page.status.class_year == "2"
    major, minor = page.major, page.minors[0]
    assert (major.program, minor.kind, minor.program) == ("EE", "MINOR", "AEE")
    assert (major.rank, major.rank_of) == (12, 200)
    assert [s.semester for s in major.semesters] == ["2026-2027 Fall", "2025-2026 Spring", "2025-2026 Fall"]
    current, spring, fall = major.semesters
    assert all(c.letter is None for c in current.courses)
    assert [(c.code, c.letter) for c in fall.courses] == [("MATH 119", "CB"), ("PHYS 105", "FF"), ("IS 100", "S")]
    eng = next(c for c in spring.courses if c.code == "ENG 219")
    assert eng.letter == "AA" and eng.points == 12.0  # "(NTE)" işareti harften ayrılır


def test_repeat_replaces_old_attempt_in_cumulative_totals(html):
    _, spring, fall = parse_sais(html).major.semesters
    phys = next(c for c in spring.courses if c.code == "PHYS 105")
    assert phys.repeating == "2025-2026 Fall PHYS 105"
    assert (fall.total_credits, fall.total_points) == (9.0, 12.5)
    # FF olan PHYS 105 toplamdan çıkar: (12.5 + 16 + 7 + 12) / (5 + 4 + 2 + 3) = SAIS'in CumGPA'sı
    assert (spring.total_credits, spring.total_points) == (14.0, 47.5)
    assert round(spring.total_points / spring.total_credits, 2) == spring.cumgpa == 3.39


def test_schedule_maps_numeric_codes(html):
    rows = parse_sais(html).schedule
    assert [(r.code, r.weekday, r.start, r.end, r.room) for r in rows] == [
        ("EE 201", 0, "08:40", "09:30", "EA101"), ("EE 201", 0, "09:40", "10:30", "EA101"),
        ("AEE 172", 2, "09:40", "10:30", None)]


def test_exams_both_sessions(html):
    exams = parse_sais(html).exams
    assert [(e.code, e.session, e.date, e.start) for e in exams] == [
        ("EE 201", 1, "2027-01-05", "09:30"), ("AEE 172", 1, "2027-01-07", "13:30"),
        ("AEE 172", 2, "2027-01-14", "13:30")]


def test_curriculum_groups_alternatives_not_electives(html):
    items = parse_sais(html).curriculum.items
    by_name = {i.name: i for i in items}
    assert by_name["EE 201"].status == "Not graded"
    assert by_name["TURK 105 / TURK 303"].status == "Not taken"  # seçenekli zorunlu: tek kalem
    electives = [i for i in items if i.name == "TECHNICAL ELECTIVE"]
    assert len(electives) == 2 and all(i.code is None for i in electives)  # yuvalar ayrı sayılır
    nte = by_name["NONTECHNICAL ELECTIVE"]
    assert nte.status == "Successful" and nte.taken_instead == "ENG 219"


def test_not_sais_page_raises():
    with pytest.raises(StarsParseError):
        parse_sais("<html><body>Metu Sais portal kabuğu</body></html>")


def test_apply_and_gpa(html):
    store = Store(connect(":memory:"))
    first = apply_sais(store, html, "Europe/Istanbul", lambda: NOW)
    assert first.ok and first.baseline and first.counts["exams_new"] == 3
    again = apply_sais(store, html, "Europe/Istanbul", lambda: NOW)
    assert again.counts["letters_unchanged"] == 8 and "exams_new" not in again.counts
    assert read.academic_status(store.conn)["cgpa"] == 3.39
    # Ana GPA'ya yandal notu karışmaz; yandal ayrı.
    p = project_gpa(store, {}, "AA")
    assert [c["course"] for c in p["courses"]] == ["EE 201"]
    assert p["base"]["cgpa"] == 3.39 and p["cgpa"] == round((47.5 + 16) / 18, 2)
    m = minor_summary(store.conn)["programs"][0]
    assert m["program"] == "AEE" and m["gpa"] == 3.0
    assert store.conn.execute("SELECT COUNT(*) FROM letter_grades WHERE source = ?", (MINOR_SOURCE,)).fetchone()[0] == 2


def test_cli_import_and_status(html, isolated_home, tmp_path):
    from odtu_asistan.interfaces import cli

    saved = tmp_path / "Metu Sais_files"
    saved.mkdir()
    (saved / "content.html").write_text(html, encoding="utf-8")
    (tmp_path / "Metu Sais.html").write_text("<html>portal kabuğu</html>", encoding="utf-8")
    r = CliRunner().invoke(cli.app, ["sais", "import", str(tmp_path / "Metu Sais.html")])
    assert r.exit_code == 0, r.output
    assert "SAIS işlendi" in r.output and "3 sınav" in r.output
    r = CliRunner().invoke(cli.app, ["sais", "status"])
    assert r.exit_code == 0 and "Son işlendi" in r.output
    r = CliRunner().invoke(cli.app, ["gpa"])
    assert r.exit_code == 0, r.output
    r = CliRunner().invoke(cli.app, ["exams", "--all"])
    assert r.exit_code == 0 and "EE 201" in r.output, r.output


def test_sync_applies_new_capture_once(html, isolated_home):
    from odtu_asistan.config import load_settings
    from odtu_asistan.connectors.sais import save_capture
    from odtu_asistan.services.sync import run_sync

    settings = load_settings()
    save_capture(settings, html)
    kw = dict(secrets=None, http_factory=None, moodle=False, mail=False)
    out = run_sync(settings, **kw)
    assert "stars" in out.results, (out.skipped, out.problems)
    assert out.results["stars"].ok
    out = run_sync(settings, **kw)
    assert out.skipped["stars"] == "fresh"


def test_odtuclass_url_and_imap_login():
    from datetime import date

    assert odtuclass_url(date(2026, 12, 12)) == "https://odtuclass2026f.metu.edu.tr"
    assert odtuclass_url(date(2027, 1, 20)) == "https://odtuclass2026f.metu.edu.tr"
    assert odtuclass_url(date(2027, 3, 1)) == "https://odtuclass2026s.metu.edu.tr"
    assert imap_login_name("e123456@metu.edu.tr") == "e123456"
    assert imap_login_name("someone@ceng.metu.edu.tr") == "someone@ceng.metu.edu.tr"
