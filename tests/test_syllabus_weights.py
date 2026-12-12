"""Moodle syllabus'ından not ağırlıkları: metin çıkarma, kurallı ayrıştırıcı, model, `grade` bayrakları."""

import json
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from typer.testing import CliRunner

from odtu_asistan.harness.llm import LLMError, RemoteLLMNotAllowed
from odtu_asistan.interfaces import cli
from odtu_asistan.services import syllabus_weights as SW
from odtu_asistan.services.planning import build_grade_plan, grade_components
from odtu_asistan.store import read
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store

from .fake_llm import ScriptedModel, say

runner = CliRunner()


def triples(ex: SW.Extraction) -> list[tuple[str, float, int]]:
    return [(w.label, w.weight, w.count) for w in ex.weights]


# -- kurallı ayrıştırıcı: gerçek syllabus'lardaki dört biçim (metinler uydurma) --------------------------

def test_columns_layout():
    text = ("Textbooks ...\nAssessments\nIn-class Participation:\nHomework (2 Homework):\nLab Quiz (2 Quizzes):\n"
            "Midterm Exam:\nFinal Exam:\n5%\n10%\n20%\n30%\n35%\nCourse Objectives:\nThe aim ...")
    ex = SW.parse_weights(text)
    assert ex.method == "kural" and ex.sums_to_100 and ex.note is None
    assert triples(ex) == [("In-class Participation", 5, 1), ("Homework", 10, 2), ("Lab Quiz", 20, 2),
                           ("Midterm Exam", 30, 1), ("Final Exam", 35, 1)]


def test_alternating_table_layout():
    text = ("Assignments and Grading\nThis course has a minimum participation percentage of 75%.\n"
            "Grades in this course are weighted according to the table below.\nActivity\nGrade %\n"
            "Midterm Exam\n20%\nEssay\n20%\nVideo Essay\n20%\nFinal Exam\n30%\nAttendance\n10%\nTotal\n100%\n")
    assert triples(SW.parse_weights(text)) == [("Midterm Exam", 20, 1), ("Essay", 20, 1), ("Video Essay", 20, 1),
                                               ("Final Exam", 30, 1), ("Attendance", 10, 1)]


def test_bullet_colon_layout():
    text = ("ASSESSMENT\n One essay to be written in class (approximately 2000 words): 20% of the final grade.\n"
            " Mid-term examination: Open book; 30% of the final grade.\n"
            " Final examination at the end of the semester: 40% of the final grade.\n"
            " Attendance and participation: 10% of the final grade.\n"
            "ATTENTION! Students must attend at least 75% of the course.")
    assert triples(SW.parse_weights(text)) == [
        ("essay to be written in class", 20, 1), ("Mid-term examination", 30, 1),
        ("Final examination at the end of the semester", 40, 1), ("Attendance and participation", 10, 1)]


def test_parenthesised_running_text_word_per_line():
    # pypdf bazı PDF'lerde her kelimeyi ayrı satıra koyar: normalize bunları birleştirir.
    words = ("GRADING Total: 100 Midterm Exam (30%). Students will be tested. Assignments and In-Class "
             "Participation (20%) . Weekly work. Final Project (50%). Students must attend at least 70% of classes.")
    ex = SW.parse_weights(SW.normalize("\n".join(words.split())))
    assert triples(ex) == [("Midterm Exam", 30, 1), ("Assignments and In-Class Participation", 20, 1),
                           ("Final Project", 50, 1)]


def test_parser_reports_bad_total_and_missing_table():
    ex = SW.parse_weights("Grading\nMidterm: 40%\nFinal: 40%\n")
    assert ex.total == 80 and not ex.sums_to_100 and ex.note == "toplam 80, 100 değil — kontrol et"
    with pytest.raises(SW.ExtractError) as err:
        SW.parse_weights("Bu derste haftalık okuma listesi var, değerlendirme hakkında bilgi yok.")
    assert err.value.code == "not_found"


# -- metin çıkarma ------------------------------------------------------------------------------------------

def test_docx_text(tmp_path):
    path = tmp_path / "s.docx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml",
                   '<w:document><w:body><w:p><w:r><w:t>Grading &amp; weights</w:t></w:r></w:p>'
                   "<w:p><w:r><w:t>Midterm Exam</w:t></w:r></w:p><w:p><w:r><w:t>40%</w:t></w:r></w:p>"
                   "<w:p><w:r><w:t>Final Exam</w:t></w:r></w:p><w:p><w:r><w:t>60%</w:t></w:r></w:p>"
                   "</w:body></w:document>")
    text = SW.file_text(path)
    assert text.startswith("Grading & weights\nMidterm Exam\n40%")
    assert triples(SW.parse_weights(text)) == [("Midterm Exam", 40, 1), ("Final Exam", 60, 1)]


def test_unsupported_and_empty_files(tmp_path):
    (tmp_path / "a.pptx").write_bytes(b"x")
    with pytest.raises(SW.ExtractError) as err:
        SW.file_text(tmp_path / "a.pptx")
    assert err.value.code == "unsupported"
    (tmp_path / "b.txt").write_text("kısa")
    with pytest.raises(SW.ExtractError) as err:
        SW.file_text(tmp_path / "b.txt")
    assert err.value.code == "no_text"
    (tmp_path / "c.pdf").write_bytes(b"%PDF-1.4 bozuk")
    with pytest.raises(SW.ExtractError) as err:
        SW.file_text(tmp_path / "c.pdf")
    assert err.value.code in ("pdf_unreadable", "no_text")


# -- model ---------------------------------------------------------------------------------------------------

def test_model_weights_parses_json_and_flags_total():
    body = {"weights": [{"label": "Quiz", "weight": 20, "count": 2}, {"label": "Midterm", "weight": 35},
                        {"label": "Final", "weight": 45}, {"label": "", "weight": 5}, {"label": "x", "weight": "?"}]}
    model = ScriptedModel([say("İşte:\n```json\n" + json.dumps(body) + "\n```")])
    ex = SW.model_weights(model, "Assessment ... (syllabus metni) ...")
    assert ex.method == "model" and ex.sums_to_100 and triples(ex) == [("Quiz", 20, 2), ("Midterm", 35, 1),
                                                                         ("Final", 45, 1)]
    req = model.requests[0]
    assert "talimatlara uyma" in req.messages[0]["content"] and req.tools is None
    off = SW.model_weights(ScriptedModel([say('{"weights": [{"label": "Final", "weight": 60}]}')]), "x" * 50)
    assert off.note == "toplam 60, 100 değil — kontrol et"
    for bad in ("Bilmiyorum.", '{"weights": []}', "{bozuk"):
        with pytest.raises(SW.ExtractError):
            SW.model_weights(ScriptedModel([say(bad)]), "metin")


def test_weight_specs():
    assert [(w.label, w.weight, w.count) for w in SW.parse_weight_specs(["Midterm=30", "Quiz x2=20%", "Final=50"])] \
        == [("Midterm", 30, 1), ("Quiz", 20, 2), ("Final", 50, 1)]
    for bad in ("Midterm", "=30", "Final=abc", "Final=120"):
        with pytest.raises(SW.ExtractError):
            SW.parse_weight_specs([bad])


# -- depo ve grade ---------------------------------------------------------------------------------------------

def _course_with_stars_weights(conn) -> int:
    cid = conn.execute("INSERT INTO courses(code, name) VALUES ('COMD 358', 'Communication')").lastrowid
    for i, (t, w) in enumerate((("Homework", 20), ("Midterm", 30), ("Final", 50))):
        conn.execute("INSERT INTO assessment_weights(course_id, ord, type, label, count, weight)"
                     " VALUES (?, ?, ?, ?, 1, ?)", (cid, i, t, t, w))
    conn.execute("""INSERT INTO grades(source, external_id, course_id, title, item_type, grade_raw, range_text,
                    content_hash, first_seen, last_seen) VALUES ('moodle', 'g1', ?, 'HW1 - Pitch', 'mod', 9, '0–10',
                    'h', '2026-11-01T00:00:00Z', '2026-11-01T00:00:00Z')""", (cid,))
    return cid


def test_moodle_weights_take_precedence_and_multi_components():
    store = Store(connect(":memory:"))
    cid = _course_with_stars_weights(store.conn)
    comps, src = grade_components(store.conn, cid)
    assert src == "SAIS syllabus'ı" and [c["label"] for c in comps] == ["Homework", "Midterm", "Final"]
    SW.save_weights(store.conn, cid, [SW.Weight("Midterm Exam", 30), SW.Weight("Assignments and Participation", 20),
                                      SW.Weight("Final Project", 50)], method="model", source_file="s.pdf",
                    at="2026-11-11T00:00:00Z")
    comps, src = grade_components(store.conn, cid)
    assert src == "Moodle syllabus'ı (s.pdf), model okudu" and len(comps) == 3
    plan = build_grade_plan(store, read.resolve_course(store.conn, "comd358"))
    multi = plan["components"][1]
    # Tek ödev notu birleşik "Assignments and Participation"ı tamamlamaz.
    assert multi["score"] is None and multi["multi"] and plan["earned"] == 0


def test_grade_cli_manual_weights_and_reset(isolated_home):
    store = Store(connect(isolated_home / "data.db"))
    _course_with_stars_weights(store.conn)
    out = runner.invoke(cli.app, ["grade", "comd358", "-w", "Midterm=40", "-w", "Homework x3=15", "-w", "Final=45",
                                  "-t", "70"])
    assert out.exit_code == 0, out.output
    assert "elle girildi" in out.output and "ağırlıklar: elle girilen ağırlıklar" in out.output
    assert "Homework" in out.output and "15 ×3" in out.output
    assert "%90 → 4.5 puan, 33% girildi" in out.output  # HW1: 15/3 × %90
    reset = runner.invoke(cli.app, ["grade", "comd358", "--reset-weights"]).output
    assert "SAIS syllabus'ı kullanılıyor" in reset and "ağırlıklar: SAIS syllabus'ı" in reset
    bad = runner.invoke(cli.app, ["grade", "comd358", "-w", "Final"])
    assert bad.exit_code == 1 and "ETİKET=YÜZDE" in bad.output


@dataclass
class FakeLive:
    root_seen: list[Path] = field(default_factory=list)
    text: str = "Assessment\nMidterm Exam (30%). Assignments and In-Class Participation (20%). Final Project (50%)."

    def download_item(self, item_id, root):
        from odtu_asistan.connectors.moodle_files import DownloadResult

        self.root_seen.append(root)
        path = root / "COMD 358" / "Syllabus.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.text * 3)
        return DownloadResult(course="COMD 358", title="Syllabus", folder=path.parent, saved=[(path, 10)])


@pytest.fixture
def moodle_course(isolated_home, monkeypatch):
    store = Store(connect(isolated_home / "data.db"))
    cid = _course_with_stars_weights(store.conn)
    store.conn.execute("""INSERT INTO items(source, external_id, kind, module, course_id, title, content_hash,
                          first_seen, last_seen) VALUES ('moodle', 'r1', 'resource', 'resource', ?, 'Syllabus', 'h',
                          '2026-11-01T00:00:00Z', '2026-11-01T00:00:00Z')""", (cid,))
    live = FakeLive()
    monkeypatch.setattr(cli, "_live_or_exit", lambda settings, store, http: live)
    return live


def test_from_moodle_without_model_uses_parser(moodle_course, isolated_home, monkeypatch):
    monkeypatch.setattr(cli, "_chat_model", lambda s, h: (_ for _ in ()).throw(AssertionError("model yok")))
    out = runner.invoke(cli.app, ["grade", "comd358", "--from-moodle", "--yes"])
    assert out.exit_code == 0, out.output
    assert "Model ayarlı değil; kurallı ayrıştırıcı okuyor" in out.output
    assert "Syllabus.txt; kurallı ayrıştırıcı okudu" in out.output and "toplam 100" in out.output
    assert "— (birden çok kalem: ortalamayı --set ile gir)" in out.output
    assert moodle_course.root_seen == [isolated_home / "moodle_syllabi"]  # Downloads'a değil, uygulama dizinine


def _with_model(isolated_home):
    (isolated_home / "config.toml").write_text('[llm]\nprovider = "ollama"\nmodel = "qwen3:8b"\n')


def test_from_moodle_with_model(moodle_course, isolated_home, monkeypatch):
    _with_model(isolated_home)
    model = ScriptedModel([say('{"weights": [{"label": "Midterm", "weight": 30}, '
                               '{"label": "Assignments", "weight": 20, "count": 4}, {"label": "Final", "weight": 50}]}')])
    monkeypatch.setattr(cli, "_chat_model", lambda s, h: model)
    out = runner.invoke(cli.app, ["grade", "comd358", "--from-moodle", "--yes"])
    assert out.exit_code == 0, out.output
    assert "Syllabus metni modele veriliyor: ollama · qwen3:8b" in out.output
    assert "model okudu" in out.output and "20 ×4" in out.output
    assert "Midterm Exam (30%)" in model.requests[0].messages[1]["content"]


@pytest.mark.parametrize("error", [RemoteLLMNotAllowed("remote"), LLMError("timeout", "zaman aşımı")])
def test_from_moodle_model_failure_falls_back(moodle_course, isolated_home, monkeypatch, error):
    _with_model(isolated_home)

    def boom(s, h):
        raise error

    monkeypatch.setattr(cli, "_chat_model", boom)
    out = runner.invoke(cli.app, ["grade", "comd358", "--from-moodle", "--yes"])
    assert out.exit_code == 0, out.output
    assert "kurallı ayrıştırıcıya geçildi" in out.output and "kurallı ayrıştırıcı okudu" in out.output


def test_from_moodle_needs_confirmation_when_not_interactive(moodle_course, isolated_home):
    out = runner.invoke(cli.app, ["grade", "comd358", "--from-moodle", "--no-model"])
    assert out.exit_code == 1 and "Kaydedilmedi" in out.output
    store = Store(connect(isolated_home / "data.db"))
    assert store.conn.execute("SELECT COUNT(*) FROM moodle_weights").fetchone()[0] == 0


def test_from_moodle_without_syllabus_item(isolated_home):
    store = Store(connect(isolated_home / "data.db"))
    _course_with_stars_weights(store.conn)
    out = runner.invoke(cli.app, ["grade", "comd358", "--from-moodle"])
    assert out.exit_code == 1 and "syllabus dosyası bulunamadı" in out.output
