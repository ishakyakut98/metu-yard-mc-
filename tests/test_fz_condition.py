"""Madde 4: syllabus'taki VE/VEYA koşulları kaybolmaz; FZ hata cinsinden bir mantık ağacıdır.

Üç ham metin 28 Kasım gerçek syllabus'larının FZ cümleleridir (ders metni, kişisel veri değil).
"""

import json

import pytest

from odtu_asistan.services import syllabus_rules as R

CTIS365 = ("Students are expected to attend at least 70% of all the lectures i.e., if a student will miss more "
           "than 12 hours of lectures, he/she can get FZ. A student who will fail to collect a total of 25/100 "
           "points from the weighted average of the midterm exam, homework, lab quiz, lab exam AND attend less "
           "than 70% of all the lectures will get FZ* grade i.e., he/she will not be permitted to take the final.")
CTIS359 = ("[Do not miss more than 50% of all the lectures] AND [collect min. 25/100 points from the weighted "
           "average of the midterm and quizzes before the FZ* grade date].")
COMD358 = "FZ = Attendance below 70% -OR- a grade average below 30 before the final paper is due."


def rules(text):
    return R.parse_rules(text)


def ops(node):
    return R._ops(node)


def test_ctis365_points_and_attendance_joined_by_and():
    rs = rules(CTIS365)
    assert ops(rs.fz_condition) == "or(and(points, attendance), attendance)"
    inner = rs.fz_condition["terms"][0]
    assert inner["terms"] == [{"ref": "points:1"}, {"ref": "attendance:lecture:min_percent"}]
    assert rs.points_rules[0].measure == "both" and not rs.warnings


def test_ctis359_requirement_and_becomes_failure_or():
    rs = rules(CTIS359)
    assert rs.fz_condition == {"op": "or", "terms": [{"ref": "attendance:lecture"}, {"ref": "points:1"}]}


def test_comd358_or():
    rs = rules(COMD358)
    assert rs.fz_condition == {"op": "or", "terms": [{"ref": "attendance:all"}, {"ref": "points:1"}]}
    assert rs.points_rules[0].kind == "min_average" and rs.points_rules[0].measure == "average_of_graded"


def test_unclear_connector_is_unknown_with_warning():
    rs = rules("Students who miss more than 10 hours and fail to collect 20/100 points from the midterm and "
               "quizzes will get FZ.")
    assert rs.fz_condition["op"] == "unknown" and rs.warnings


@pytest.mark.parametrize(("tree", "terms", "status"), [
    ({"op": "and", "terms": [{"ref": "p"}, {"ref": "a"}]}, {"p": "at_risk", "a": "ok"}, "ok"),
    ({"op": "or", "terms": [{"ref": "p"}, {"ref": "a"}]}, {"p": "at_risk", "a": "ok"}, "at_risk"),
    ({"op": "or", "terms": [{"ref": "p"}, {"ref": "a"}]}, {"p": "failed", "a": "unknown"}, "failed"),
    ({"op": "or", "terms": [{"ref": "p"}, {"ref": "a"}]}, {"p": "ok", "a": "unknown"}, "unknown"),
    ({"op": "and", "terms": [{"ref": "p"}, {"ref": "a"}]}, {"p": "ok", "a": "unknown"}, "ok"),
    ({"op": "unknown", "terms": [{"ref": "p"}, {"ref": "a"}]}, {"p": "ok", "a": "ok"}, "ok"),
    ({"op": "unknown", "terms": [{"ref": "p"}, {"ref": "a"}]}, {"p": "failed", "a": "ok"}, "unknown"),
])
def test_eval_condition_kleene(tree, terms, status):
    assert R.eval_condition(tree, terms) == status


def test_model_condition_validated_and_fallback():
    class Fake:
        def __init__(self, cond):
            self.cond = cond

        def complete(self, messages, tools):
            body = {"attendance_rules": [{"scope": "lecture", "kind": "min_percent", "value": 50,
                                          "consequence": "FZ"}],
                    "points_rules": [{"kind": "points", "threshold": 25, "out_of": 100}]}
            if self.cond is not None:
                body["fz_condition"] = self.cond
            return type("R", (), {"content": json.dumps(body)})()

    ok = R.model_rules(Fake({"op": "or", "terms": [{"ref": "attendance:lecture"}, {"ref": "points:1"}]}), CTIS359)
    assert ok.fz_condition["op"] == "or" and not ok.warnings
    bad = R.model_rules(Fake({"op": "xor", "terms": []}), CTIS359)
    assert bad.warnings and bad.fz_condition["op"] == "or"   # geçersiz model ağacı: uyarı + kurallı yedek
    missing = R.model_rules(Fake(None), CTIS359)   # model vermedi: kurallı ayrıştırıcı metinden çıkarır
    assert missing.fz_condition == {"op": "or", "terms": [{"ref": "attendance:lecture"}, {"ref": "points:1"}]}
    assert "fz_condition" in R.MODEL_SYSTEM
    empty = R.model_rules(Fake({"op": "unknown", "terms": []}), CTIS359)   # model belirleyemedi: kurallı yedek
    assert empty.fz_condition == {"op": "or", "terms": [{"ref": "attendance:lecture"}, {"ref": "points:1"}]}


def test_roundtrip_keeps_condition():
    rs = rules(CTIS365)
    back = R.RuleSet.from_json(rs.to_json())
    assert back.fz_condition == rs.fz_condition and back.points_rules[0].measure == "both"


# -- calc_needed_grade: koşul değerlendirmesi ---------------------------------------------------------

def _plan_store(ratio):
    from odtu_asistan.store.db import connect
    from odtu_asistan.store.repo import Store

    from .test_attendance_rules import CTIS365_RECORDS, _course, _moodle, _records, _schedule

    s = Store(connect(":memory:"))
    c = _course(s, "CTIS 365")
    _moodle(s, c, "ctis365")
    _schedule(s, c, "Face-to-face Lecture", 3)
    _schedule(s, c, "Face-to-face Lab/Studio", 2, weekday=3)
    _records(s, c, CTIS365_RECORDS, ratio)
    # düşük bir ara sınav notu: puan terimi tek başına "risk altında"
    s.conn.execute("""INSERT INTO grades(source, external_id, course_id, title, item_type, grade_raw, grade_text,
                      range_text, percentage_text, content_hash, first_seen, last_seen)
                      VALUES ('moodle', 'm1', ?, 'Midterm', 'mod', 10, '10.00', '0–100', '10.00 %', 'h', 'x', 'x')""",
                   (c,))
    return s, c


def test_ctis365_points_low_alone_is_not_at_risk():
    from odtu_asistan.services.planning import build_grade_plan
    from odtu_asistan.store import read

    s, c = _plan_store(80.0)    # devam iyi: VE'li koşulda puan tek başına FZ getirmez
    fz = build_grade_plan(s, read.CourseRef(c, "CTIS 365", "x"))["fz"]
    assert fz["condition"]["op"] == "or" and fz["condition_source"] == "moodle"
    assert fz["terms"]["points:1"]["status"] == "at_risk"
    assert fz["terms"]["attendance:lecture:min_percent"]["status"] == "ok"
    assert fz["status"] == "ok"
    assert fz["untrusted_condition_text"]
    s2, c2 = _plan_store(60.0)  # devam da sınırın altında → koşul risk altında
    fz2 = build_grade_plan(s2, read.CourseRef(c2, "CTIS 365", "x"))["fz"]
    assert fz2["status"] == "at_risk"


def test_stored_rules_reparsed_when_parser_version_old():
    """Dosya değişmese de ayrıştırıcı sürümü eskiyse kurallar bir sonraki sync'te yeniden çıkarılır."""
    from odtu_asistan.store.db import connect
    from odtu_asistan.store.repo import Store

    from .test_syllabus_rules import _sync, text

    s = Store(connect(":memory:"))
    body = text("ctis365").encode()
    _sync(s, body)
    old = R.RuleSet.from_json(s.conn.execute("SELECT rules FROM moodle_syllabus").fetchone()["rules"])
    old.fz_condition = None
    s.conn.execute("UPDATE moodle_syllabus SET rules = ?, rules_version = 0", (old.to_json(),))
    again = _sync(s, body)
    assert again.counts["syllabi_parsed"] >= 1
    assert _sync(s, body).counts.get("syllabi_parsed", 0) == 0     # güncel sürüm: tekrar ayrıştırılmaz
    row = s.conn.execute("SELECT m.rules, m.rules_version FROM moodle_syllabus m JOIN courses c ON c.id = m.course_id "
                         "WHERE c.code = 'CTIS 365'").fetchone()
    assert row["rules_version"] == R.RULES_VERSION
    assert R.RuleSet.from_json(row["rules"]).fz_condition is not None
    assert not s.conn.execute("SELECT 1 FROM changes WHERE kind = 'syllabus_changed'").fetchone()


def test_condition_text_skips_schedule_mentions():
    schedule = ("Weekly Syllabus: Week # Topics 1 Sep. 16 Course Preview 2 Sep. 21 Terminology Deadline for "
                "Adding/Dropping 3 Sep. 28 Processes " + "lorem ipsum " * 40 + " FZ grade list announced 14 Dec. "
                + "lorem ipsum " * 40)
    rs = rules(schedule + " " + CTIS359)
    assert "[Do not miss" in rs.fz_condition_text and "Weekly" not in rs.fz_condition_text
    assert "announced" not in rs.fz_condition_text


def test_model_single_measure_widened_to_both():
    class Fake:
        def complete(self, messages, tools):
            body = {"points_rules": [{"kind": "points", "threshold": 25, "out_of": 100, "measure": "average_of_graded",
                                      "raw_text": "fail to collect a total of 25/100 points from the weighted "
                                                  "average of the midterm"}]}
            return type("R", (), {"content": json.dumps(body)})()

    assert R.model_rules(Fake(), CTIS365).points_rules[0].measure == "both"
