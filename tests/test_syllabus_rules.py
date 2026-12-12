"""Syllabus kuralları: Moodle dosyasından ayrıştırma, SAIS ile birleştirme, sync'te saklama.

Fixture'lar gerçek Moodle syllabus'larından alıntıdır (tests/fixtures/syllabi): PDF metin kırıkları
("2 5/100", "a t least", "ﬁ") ve tek satıra yayılmış tablolar (COMD 358) olduğu gibi durur.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from odtu_asistan.connectors.base import SyncContext
from odtu_asistan.connectors.moodle import MoodleConnector
from odtu_asistan.secrets import MOODLE_TOKEN, MemorySecretStore
from odtu_asistan.services import syllabus_rules as R
from odtu_asistan.services.changes import describe_change
from odtu_asistan.services.moodle_syllabus import refresh_syllabi
from odtu_asistan.services.stars import build_syllabus
from odtu_asistan.store import read
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store

from .conftest import FAKE_TOKEN, FakeMoodle
from .moodle_world import BASE, T0, file_entry, module, standard_world

FIX = Path(__file__).parent / "fixtures" / "syllabi"
NOW = datetime.fromtimestamp(T0, UTC)
TZ = "Europe/Istanbul"


def text(name: str) -> str:
    return (FIX / f"{name}.txt").read_text(encoding="utf-8")


def att(rs: R.RuleSet) -> set[tuple]:
    return {(r.scope, r.kind, r.value, r.consequence, r.affected_components) for r in rs.attendance_rules}


# -- kabul: gerçek syllabus'lar --------------------------------------------------------------------

def test_ctis365_lecture_and_lab_hour_limits():
    rs = R.parse_rules(text("ctis365"))
    assert ("lecture", "max_missed_hours", 12.0, "FZ", ()) in att(rs)
    assert ("lab", "max_missed_hours", 7.0, "component_zero", ("In-lab Participation", "Lab Exam")) in att(rs)
    assert ("lecture", "min_percent", 70.0, "FZ", ()) in att(rs)
    [p] = rs.points_rules
    assert (p.kind, p.threshold, p.out_of, p.before) == ("points", 25.0, 100.0, "final")   # "2 5/100" onarıldı
    assert p.components == ("midterm exam", "homework", "lab quiz", "lab exam")
    assert sum(a.weight for a in rs.assessments) == 100


def test_ctis365_conflicts_with_stars_points_rule():
    moodle = R.parse_rules(text("ctis365"))
    stars = R.RuleSet(points_rules=R.parse_points(
        "A student is required to collect 20 points (out of 70 points) till the final exam, otherwise he/she "
        "will get FZ grade and cannot enter the course final exam."))
    u = R.merge(moodle, stars).view()
    assert [p["threshold"] for p in u["points_rules"]] == [25] and u["points_rules"][0]["source"] == "moodle"
    [c] = [c for c in u["conflicts"] if c["field"] == "points_rules"]
    assert "25/100" in c["moodle"] and "20/70" in c["stars"]


def test_hciv101_percent_and_hours():
    rs = R.parse_rules(text("hciv101"))
    rules = att(rs)
    assert ("all", "min_percent", 75.0, "FZ", ()) in rules
    assert ("all", "max_missed_hours", 10.0, "no_final", ()) in rules   # "more than 10-class hours"
    assert rs.weeks == 15
    assert [a.weight for a in rs.assessments] == [20, 20, 20, 30, 10]


def test_comd358_detailed_weights_and_points_before_final_assignment():
    rs = R.parse_rules(text("comd358"))
    got = {a.label: a.weight for a in rs.assessments}
    assert got == {
        "Elevator Pitch": 5, "Concept Paper + PITCH for the Idea": 20, "Resume + Cover letter": 10,
        "In-Class Presentation": 10, "Midterm": 30, "Professional Communication Final Report": 15,
        "Team Mission, Central Idea, SMART Goals": 5,
        "Individual Class Participation + Team Project Performance": 5,
    }
    concept = next(a for a in rs.assessments if a.label.startswith("Concept"))
    assert concept.parts == (("Concept Paper", 10.0), ("PITCH for the Idea", 10.0))
    [p] = rs.points_rules
    assert (p.kind, p.threshold, p.out_of, p.before, p.components) == ("points", 30.0, 100.0, "final_assignment", ())
    assert ("all", "min_percent", 70.0, "FZ", ()) in att(rs)


def test_ctis359_weighted_average_components():
    rs = R.parse_rules(text("ctis359"))
    [p] = rs.points_rules
    assert (p.threshold, p.out_of, p.components) == (25.0, 100.0, ("midterm", "quizzes"))
    assert ("lecture", "min_percent", 50.0, "FZ", ()) in att(rs)


# -- kalıplar -------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("sentence", "expected"), [
    ("If you miss more than 12 hours of lectures you can get FZ.", ("lecture", "max_missed_hours", 12.0, "FZ")),
    ("Students absent more than 10-class hours cannot sit for the final exam.",
     ("all", "max_missed_hours", 10.0, "no_final")),
    ("Devamsızlık 10 saatten fazla olursa FZ verilir.", ("all", "max_missed_hours", 10.0, "FZ")),
    ("Missing more than 6 hours of lab sessions results in loss of points.",
     ("lab", "max_missed_hours", 6.0, "points_loss")),
])
def test_attendance_patterns(sentence, expected):
    [r] = R.parse_attendance(sentence)
    assert (r.scope, r.kind, r.value, r.consequence) == expected


def test_average_below_is_not_points_rule():
    [avg] = R.parse_points("FZ = Attendance below 70% -OR- a grade average below 30 before the final paper is due.")
    assert (avg.kind, avg.threshold, avg.before) == ("min_average", 30.0, "final_assignment")
    [pts] = R.parse_points("students must accumulate a minimum of 30 points from coursework completed prior to "
                           "the final assignment.")
    assert pts.kind == "points"


def test_affected_components_only_for_component_zero():
    rs = R.RuleSet(attendance_rules=[R.AttendanceRule("all", "min_percent", 70, "FZ", ("Lab Exam",))]).validate()
    assert rs.attendance_rules[0].affected_components == ()


def test_model_rules_same_schema_and_validated():
    class Fake:
        def complete(self, messages, tools):
            body = {"assessments": [{"label": "Midterm", "weight": 40}, {"label": "Bad", "weight": 400}],
                    "attendance_rules": [{"scope": "lab", "kind": "max_missed_hours", "value": 7,
                                          "consequence": "component_zero", "affected_components": ["Lab Exam"]},
                                         {"scope": "x", "kind": "min_percent", "value": 70, "consequence": "FZ"}],
                    "points_rules": [{"kind": "points", "threshold": 25, "out_of": 100}], "weeks": 14}
            return type("R", (), {"content": "```json\n" + json.dumps(body) + "\n```"})()

    rs = R.model_rules(Fake(), "metin")
    assert rs.method == "model" and [a.label for a in rs.assessments] == ["Midterm"]
    assert [(r.scope, r.affected_components) for r in rs.attendance_rules] == [("lab", ("Lab Exam",))]
    assert rs.weeks == 14 and rs.points_rules[0].threshold == 25


def test_roundtrip_json():
    rs = R.parse_rules(text("comd358"))
    assert R.RuleSet.from_json(rs.to_json()).to_json() == rs.to_json()


# -- sync ---------------------------------------------------------------------------------------------------

@pytest.fixture
def store():
    return Store(connect(":memory:"))


def _world(syllabus: bytes):
    w = standard_world()
    w.contents[101].append(module(9, "resource", "CTIS 365 Syllabus", [file_entry("ctis365_syllabus.txt")]))
    w.contents[101][-1]["contents"][0]["filesize"] = len(syllabus)
    w.contents[101][-1]["contents"][0]["mimetype"] = "text/plain"
    return w


def _sync(store, syllabus: bytes, when: int = T0):
    w = _world(syllabus)
    w.contents[101][-1]["contents"][0]["timemodified"] = when
    fake = FakeMoodle(routes=w.routes())
    fake.files["1/x/ctis365_syllabus.txt"] = (syllabus, "text/plain")
    for name in ("w1.pdf", "lab1.pdf"):
        fake.files[f"1/x/{name}"] = (b"%PDF-broken", "application/pdf")
    with fake.client() as http:
        conn = MoodleConnector(BASE, MemorySecretStore({MOODLE_TOKEN: FAKE_TOKEN}), http)
        hook = lambda s, now, baseline: refresh_syllabi(s, now, baseline=baseline)
        return conn.sync(SyncContext(store=store, clock=lambda: NOW, after_index=hook))


def _ctis(store):
    return read.resolve_course(store.conn, "CTIS 365")


def test_sync_parses_and_stores_moodle_syllabus(store):
    result = _sync(store, text("ctis365").encode())
    assert result.counts["syllabi_parsed"] >= 1
    row = store.conn.execute("SELECT * FROM moodle_syllabus WHERE course_id = ?", (_ctis(store).id,)).fetchone()
    assert row["status"] == "ok" and row["method"] == "kural" and row["file_name"] == "CTIS 365 Syllabus"
    view = build_syllabus(store, _ctis(store), NOW, TZ)
    lab = next(r for r in view["attendance_rules"] if r["scope"] == "lab")
    assert lab["value"] == 7 and lab["source"] == "moodle" and lab["affected_components"] == ["In-lab Participation",
                                                                                              "Lab Exam"]
    assert view["sources"]["moodle"]["file"] == "CTIS 365 Syllabus"
    assert view["weights_total"] == 100 and "Moodle syllabus'ı esas" in view["note"]
    # İlk okuma baseline: değişiklik yazılmaz.
    assert not store.conn.execute("SELECT 1 FROM changes WHERE kind = 'syllabus_changed'").fetchone()


def test_unchanged_file_not_reparsed_changed_file_records_change(store):
    body = text("ctis365").encode()
    _sync(store, body)
    again = _sync(store, body)
    assert again.counts.get("syllabi_parsed", 0) == 0
    changed = body.replace(b"more than 7 hours", b"more than 9 hours")
    third = _sync(store, changed, when=T0 + 3600)
    assert third.counts["syllabi_changed"] == 1
    from odtu_asistan.services.changes import build_changes

    data = build_changes(store, NOW, TZ, days=30)
    [v] = [i for g in data["groups"] for i in g["items"] if i["change"] == "syllabus_changed"]
    assert v["important"] and v["course"] == "CTIS 365"
    assert "syllabus değişti" in describe_change(v)
    lab = next(r for r in build_syllabus(store, _ctis(store), NOW, TZ)["attendance_rules"] if r["scope"] == "lab")
    assert lab["value"] == 9


def test_stars_fallback_when_no_moodle_syllabus(store):
    cid = store.conn.execute("INSERT INTO courses(code, name) VALUES ('COMD 358', 'x')").lastrowid
    store.conn.execute("INSERT INTO syllabi(course_id, source, final_requirement, fetched_at) VALUES (?, 'stars', ?, ?)",
                       (cid, "FZ = Attendance below 70% -OR- a grade average below 30 before the final paper is due.",
                        "2026-09-01T00:00:00Z"))
    v = build_syllabus(store, read.resolve_course(store.conn, "COMD 358"), NOW, TZ)
    assert [(r["kind"], r["value"], r["source"]) for r in v["attendance_rules"]] == [("min_percent", 70, "stars")]
    assert v["points_rules"][0]["kind"] == "min_average" and v["conflicts"] == []


def test_grade_table_row_is_not_attendance_rule():
    """Gerçek HCIV 102: tablodaki "Final Exam 30% Attendance 10%" devam kuralı değil; asıl kural %75."""
    txt = ("This course has a minimum participation percentage of 75%. Students below this will get FZ.\n"
           "Activity or Major Assignment Points or Grade % Midterm Exam 20% Essay 20% Video Essay 20% "
           "Final Exam 30% Attendance 10% Total 100%")
    assert [(r.kind, r.value) for r in R.parse_attendance(txt)] == [("min_percent", 75.0)]


def test_percent_pairs_table_on_one_line():
    txt = ("Activity or Major Assignment Points or Grade % Midterm Exam 20% Essay 20% Video Essay 20% "
           "Final Exam 30% Attendance 10% Total 100%")
    got = [(a.label, a.weight) for a in R.parse_rules(txt).assessments]
    assert got == [("Midterm Exam", 20), ("Essay", 20), ("Video Essay", 20), ("Final Exam", 30), ("Attendance", 10)]
