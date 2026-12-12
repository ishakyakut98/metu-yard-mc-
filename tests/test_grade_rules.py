"""Not hesabı: ağırlıklar birleşik syllabus'tan, Moodle toplamıyla doğrulama, FZ puan kuralı."""

from __future__ import annotations

from pathlib import Path

import pytest

from odtu_asistan.services import planning as P
from odtu_asistan.services.grades import course_grades
from odtu_asistan.services.syllabus_rules import parse_rules, text_hash
from odtu_asistan.store import read
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store

FIX = Path(__file__).parent / "fixtures" / "syllabi"
AT = "2026-11-15T00:00:00Z"


def _course(store, code):
    return store.conn.execute("INSERT INTO courses(code, name) VALUES (?, ?)", (code, code)).lastrowid


def _moodle(store, cid, fixture):
    text = (FIX / f"{fixture}.txt").read_text(encoding="utf-8")
    store.conn.execute(
        """INSERT INTO moodle_syllabus(course_id, file_name, fingerprint, text_hash, status, method, rules, parsed_at)
           VALUES (?, ?, 'f', ?, 'ok', 'kural', ?, ?)""", (cid, f"{fixture}.pdf", text_hash(text),
                                                         parse_rules(text).to_json(), AT))


def _stars(store, cid, weights, rule=None):
    store.conn.execute("INSERT INTO syllabi(course_id, source, final_requirement, fetched_at) VALUES (?, 'stars', ?, ?)",
                       (cid, rule, AT))
    for i, (typ, label, count, w) in enumerate(weights):
        store.conn.execute("INSERT INTO assessment_weights(course_id, ord, type, label, count, weight)"
                           " VALUES (?, ?, ?, ?, ?, ?)", (cid, i, typ, label, count, w))


def _grade(store, cid, title, raw, rng, pct=None, weight=None, item_type="mod", source="moodle"):
    store.conn.execute(
        """INSERT INTO grades(source, external_id, course_id, title, item_type, grade_raw, range_text, percentage_text,
           weight_text, content_hash, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'h', ?, ?)""",
        (source, f"{cid}:{title}", cid, title, item_type, raw, rng, pct, weight, AT, AT))


def _ref(store, code):
    return read.resolve_course(store.conn, code)


@pytest.fixture
def store():
    s = Store(connect(":memory:"))
    comd = _course(s, "COMD 358")
    _moodle(s, comd, "comd358")
    _stars(s, comd, [("Homework", "Homeworks", 3, 20), ("Midterm", "Midterm Exam", 1, 30),
                     ("Project", "Professional Communication Project Pre-Work - Concept Paper", 1, 10),
                     ("Project", "Professional Communication Project - Pitch Presentation", 1, 10),
                     ("Final", "Professional Communication Project Presentation", 1, 10),
                     ("Final", "Final Project Report", 1, 15), ("In-class participation", "In-Class Participation", 1, 5)],
           "FZ = Attendance below 70% -OR- a grade average below 30 before the final paper is due.")
    # COMD 358'in gerçek Moodle notları.
    _grade(s, comd, "HW1 - Elevator Pitch", 4.5, "0–5", "90.00 %", "33.33 %")
    _grade(s, comd, "HW2 - CV & Cover Letter", 10, "0–10", "100.00 %", "66.67 %")
    _grade(s, comd, "Ders toplamı", 14.5, "0–15", "96.67 %", item_type="course")
    c359 = _course(s, "CTIS 359")
    _moodle(s, c359, "ctis359")
    _grade(s, c359, "Quiz", 34.5, "0–100", source="stars", item_type="QME")
    c365 = _course(s, "CTIS 365")
    _moodle(s, c365, "ctis365")
    _grade(s, c365, "HW1 (Upload)", None, "0–100")
    return s


def test_comd358_points_from_moodle_weights(store):
    plan = P.build_grade_plan(store, _ref(store, "COMD 358"))
    assert plan["rule_source"] == "moodle" and "Moodle syllabus'ı" in plan["weights_source"]
    assert plan["earned"] == 14.5 and plan["graded_weight"] == 15
    assert plan["course_total_check"]["matches"] is True and plan["warnings"] == []
    by = {r["untrusted_name"]: r for r in plan["components"]}
    assert by["Elevator Pitch"]["points"] == 4.5 and by["Resume + Cover letter"]["points"] == 10
    [pts] = [p for p in plan["fz"]["points_rules"] if p["kind"] == "points"]
    assert (pts["threshold"], pts["current_points"], pts["before"], pts["rule_source"]) == (30, 14.5,
                                                                                            "final_assignment", "moodle")
    assert pts["status"] == "pending" and pts["remaining_before_deadline"] == 70   # 100 − 15 − Final Report 15
    assert plan["fz"]["points_needed"] == 30 and plan["fz"]["points_ok"] is False


def test_comd358_stars_grouping_would_be_wrong(store):
    """SAIS'in "Homeworks ×3 = 20" gruplaması 12.67 (düz ortalama) verir; Moodle seti esas alınır."""
    sets = P.weight_sets(store.conn, _ref(store, "COMD 358").id)
    assert [s.key for s in sets] == ["moodle", "stars"]
    grades = store.conn.execute("SELECT * FROM grades WHERE item_type = 'mod' AND course_id = ?",
                                (_ref(store, "COMD 358").id,)).fetchall()
    stars_ev = P._evaluate(sets[1].components, grades, {})
    # Moodle kalem ağırlıklarıyla grup ortalaması (düz ortalamayla 12.67); yine de Moodle toplamı 14.5/15 tutmaz.
    assert round(stars_ev["earned"], 2) == 12.89
    total = store.conn.execute("SELECT * FROM grades WHERE item_type = 'course'").fetchone()
    assert P._course_total_check(total, stars_ev)[0] is False


def test_validation_switches_to_matching_set(store):
    cid = _ref(store, "COMD 358").id
    # Yanlış elle kaydedilmiş Moodle ağırlıkları (model) Moodle toplamıyla tutmaz → tutan set seçilir.
    from odtu_asistan.services import syllabus_weights as SW

    SW.save_weights(store.conn, cid, [SW.Weight("Homework", 50, 2), SW.Weight("Final", 50)], method="model",
                    source_file="eski.pdf", at=AT)
    plan = P.build_grade_plan(store, _ref(store, "COMD 358"))
    assert plan["rule_source"] == "moodle" and plan["earned"] == 14.5
    assert plan["warnings"] and "tutmuyor" in plan["warnings"][0]


def test_min_average_rule_not_mixed_with_points(store):
    cid = _ref(store, "COMD 358").id
    store.conn.execute("DELETE FROM moodle_syllabus WHERE course_id = ?", (cid,))
    plan = P.build_grade_plan(store, _ref(store, "COMD 358"))
    [avg] = plan["fz"]["points_rules"]
    assert avg["kind"] == "min_average" and avg["threshold"] == 30 and avg["rule_source"] == "stars"
    assert "points_needed" not in plan["fz"]


def test_ctis359_weighted_average_of_midterm_and_quizzes(store):
    plan = P.build_grade_plan(store, _ref(store, "CTIS 359"))
    [pts] = plan["fz"]["points_rules"]
    assert pts["components"] == ["midterm", "quizzes"]
    # "collect … 25/100 points from the weighted average": iki okuma da hesaplanır, etiket hesabı anlatır (madde 4)
    assert pts["measure"] == "both"
    assert pts["basis_label"] == "birikmiş puan, 100'e ölçekli + notlanmışların ortalaması"
    assert "100'e ölçekli" in pts["basis"] and "ortalaması" in pts["basis"]
    assert pts["current_average"] == 34.5
    # Quiz 1 = 34.5 (10 puanlık) → 3.45 puan; midterm+quiz toplam ağırlığı 55 → 100 üzerinden 6.27.
    assert pts["current_points"] == round(100 * 3.45 / 55, 2)
    assert set(pts["counted"]) == {"Quiz 1", "Quiz 2", "Midterm"}
    assert pts["status"] == "pending"


def test_needed_values_clamped_with_flags(store):
    plan = P.build_grade_plan(store, _ref(store, "COMD 358"), (10, 99))
    low, high = plan["plans"]
    assert low["already_secured"] and low["needed_avg_rest"] == 0
    assert not high["unreachable"] and high["final_above_100"]
    cid = _ref(store, "CTIS 359").id
    _grade(store, cid, "Midterm", 0, "0–100")
    plan = P.build_grade_plan(store, _ref(store, "CTIS 359"), (95,))
    assert plan["plans"][0]["unreachable"] and plan["plans"][0]["needed_avg_rest"] == 100


def test_final_components_listed_separately(store):
    store.conn.execute("DELETE FROM moodle_syllabus WHERE course_id = ?", (_ref(store, "COMD 358").id,))
    plan = P.build_grade_plan(store, _ref(store, "COMD 358"))
    names = [f["untrusted_name"] for f in plan["final_components"]]
    assert names == ["Professional Communication Project Presentation", "Final Project Report"]
    assert plan["final_weight"] == 25


def test_ungraded_syllabus_items_listed(store):
    g = course_grades(store, _ref(store, "CTIS 365"), "Europe/Istanbul")
    pending = [i for i in g["items"] if i.get("graded") is False and i["source"] == "syllabus"]
    titles = [i["untrusted_title"] for i in pending]
    assert "Lab Quiz 1" in titles and "Lab Quiz 2" in titles and "Midterm Exam" in titles
    assert all(i["weight"] for i in pending)


# -- madde 6: ders toplamı yalnızca Moodle kaynaklı bileşenlerle karşılaştırılır -----------------------------

def test_stars_only_grade_does_not_break_total_check(store):
    cid = _ref(store, "COMD 358").id
    _grade(store, cid, "Midterm", 21.5, "0–30", source="stars", item_type="QME")   # Moodle'da yok
    plan = P.build_grade_plan(store, _ref(store, "COMD 358"))
    assert plan["earned"] == 36.0                     # SAIS ara sınavı hesapta
    chk = plan["course_total_check"]
    assert chk["matches"] is True and chk["weighting_differs"] is False and plan["warnings"] == []
    assert "%96.67" in chk["detail"]


def test_real_mismatch_still_warns(store):
    store.conn.execute("UPDATE grades SET grade_raw = 10, percentage_text = '66.67 %' WHERE item_type = 'course'")
    plan = P.build_grade_plan(store, _ref(store, "COMD 358"))
    assert plan["course_total_check"]["matches"] is False
    assert any("tutmuyor" in w for w in plan["warnings"])


def test_total_check_null_with_reason_when_not_comparable(store):
    h = _course(store, "HCIV 101")
    _moodle(store, h, "hciv101")
    _grade(store, h, "Ders toplamı", None, "0–0", item_type="course")
    plan = P.build_grade_plan(store, _ref(store, "HCIV 101"))
    assert plan["course_total_check"] is None and "0–0" in plan["course_total_check_reason"]
    c365 = _ref(store, "CTIS 365")
    _grade(store, c365.id, "Ders toplamı", None, "0–200", item_type="course")
    plan = P.build_grade_plan(store, c365)
    assert plan["course_total_check"] is None and plan["course_total_check_reason"]
    assert not any("tutmuyor" in w for w in plan["warnings"])
