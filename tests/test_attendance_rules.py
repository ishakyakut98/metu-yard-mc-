"""Devam: sınırlar birleşik syllabus'tan, ders/lab ayrı, kaydı olmayan ve eski kayıtlı dersler."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from odtu_asistan.interfaces.render import render_attendance
from odtu_asistan.services import planning as P
from odtu_asistan.services.stars import build_attendance
from odtu_asistan.services.syllabus_rules import parse_rules, text_hash
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store

FIX = Path(__file__).parent / "fixtures" / "syllabi"
NOW = datetime(2026, 11, 16, 9, 0, tzinfo=UTC)
TZ = "Europe/Istanbul"

# CTIS 365'in gerçek SAIS kayıtları (yalnızca ders; lab SAIS'te yok): 6 saat kaçırılmış.
CTIS365_RECORDS = [("Week3-1", "2026-09-29", 1, 2), ("Week3-2", "2026-10-02", 0, 1), ("Week4-1", "2026-10-06", 2, 2),
                   ("Week4-2", "2026-10-09", 0, 1), ("Week5-1", "2026-10-13", 0, 2), ("Week5-2", "2026-10-16", 1, 1),
                   ("Week6-1", "2026-10-20", 2, 2), ("Week8-1", "2026-11-03", 2, 2), ("Week8-2", "2026-11-06", 1, 1),
                   ("Week9-1", "2026-11-10", 2, 2), ("Week9-2", "2026-11-13", 0, 1)]
HCIV102_RECORDS = [("Week I", "2026-09-30", 2, 2), ("Week V, F.day", "2026-10-23", 0, 1)]


def _course(store, code):
    return store.conn.execute("INSERT INTO courses(code, name) VALUES (?, ?)", (code, code)).lastrowid


def _moodle(store, cid, fixture):
    text = (FIX / f"{fixture}.txt").read_text(encoding="utf-8")
    store.conn.execute(
        """INSERT INTO moodle_syllabus(course_id, file_name, fingerprint, text_hash, status, method, rules, parsed_at)
           VALUES (?, ?, 'f', ?, 'ok', 'kural', ?, '2026-11-01T00:00:00Z')""",
        (cid, f"{fixture}.pdf", text_hash(text), parse_rules(text).to_json()))


def _schedule(store, cid, kind, hours, weekday=1):
    for h in range(hours):
        store.conn.execute("INSERT INTO schedule(source, course_id, weekday, start, \"end\", room, kind, spare)"
                           " VALUES ('stars', ?, ?, ?, ?, 'B', ?, 0)",
                           (cid, weekday, f"{8 + h:02d}:30", f"{9 + h:02d}:20", kind))


def _records(store, cid, rows, ratio):
    store.conn.execute("INSERT INTO attendance_summary(course_id, source, ratio_text, ratio, fetched_at)"
                       " VALUES (?, 'stars', ?, ?, '2026-11-15T00:00:00Z')",
                       (cid, None if ratio is None else f"{ratio}%", ratio))
    for title, date, att, hours in rows:
        store.conn.execute("""INSERT INTO attendance(source, external_id, course_id, title, date, attended, hours,
                              content_hash, first_seen, last_seen) VALUES ('stars', ?, ?, ?, ?, ?, ?, 'h', ?, ?)""",
                           (f"{cid}:{date}:{title}", cid, title, date, att, hours, date, date))


@pytest.fixture
def store():
    s = Store(connect(":memory:"))
    ids = {}
    ids["CTIS 365"] = c = _course(s, "CTIS 365")
    _moodle(s, c, "ctis365")
    _schedule(s, c, "Face-to-face Lecture", 3)
    _schedule(s, c, "Face-to-face Lab/Studio", 2, weekday=3)
    _records(s, c, CTIS365_RECORDS, 64.71)
    ids["HCIV 101"] = h = _course(s, "HCIV 101")
    _moodle(s, h, "hciv101")
    _schedule(s, h, "Face-to-face Lecture", 3)
    _records(s, h, [], None)
    ids["HCIV 102"] = h2 = _course(s, "HCIV 102")
    s.conn.execute("INSERT INTO syllabi(course_id, source, final_requirement, fetched_at) VALUES (?, 'stars', ?, ?)",
                   (h2, "At least 75% attendance AND 20% grades accumulated during the semester", "2026-09-01"))
    _schedule(s, h2, "Face-to-face Lecture", 3, weekday=2)
    _records(s, h2, HCIV102_RECORDS, 81.82)
    s.ids = ids
    return s


def by_course(store):
    return {c["course"]: c for c in build_attendance(store, NOW, TZ)["courses"]}


def test_ctis365_lecture_hours_limit_from_moodle(store):
    c = by_course(store)["CTIS 365"]
    lec = next(e for e in c["limits"] if e["scope"] == "lecture" and e["rule_kind"] == "max_missed_hours")
    assert (lec["value"], lec["missed_hours"], lec["can_still_miss"]) == (12, 6, 6)
    assert lec["rule_source"] == "moodle" and lec["consequence"] == "FZ" and "weeks" not in lec
    assert lec["status"] == "ok"        # 6 saat pay = tam 2 haftalık ders: henüz uyarı değil
    assert c["status"] == "warning"     # ama SAIS oranı (%64.71) şu an %70 sınırının altında
    primary = c["limit"]
    assert primary["rule_kind"] == "max_missed_hours" and primary["can_still_miss"] == 6


def test_ctis365_lab_not_recorded_is_explicit(store):
    c = by_course(store)["CTIS 365"]
    lab = next(e for e in c["limits"] if e["scope"] == "lab")
    assert lab["records"] == 0 and lab["missed_hours"] is None and lab["weekly_hours"] == 2
    assert lab["note"] == "lab devamı SAIS'te kayıtlı değil; sınır: en çok 7 saat kaçırma"
    assert lab["affected_components"] == ["In-lab Participation", "Lab Exam"]


def test_percent_rule_uses_weeks_from_syllabus(store):
    c = by_course(store)["CTIS 365"]
    pct = next(e for e in c["limits"] if e["rule_kind"] == "min_percent")
    assert pct["weeks_source"] == "moodle" and pct["weeks"] >= 12
    assert pct["allowed_hours"] == round(3 * pct["weeks"] * 0.3, 2)


def test_course_without_records_listed_with_rule(store):
    c = by_course(store)["HCIV 101"]
    assert c["record_count"] == 0 and c["note"] == "SAIS'te yoklama girilmemiş"
    kinds = {(e["rule_kind"], e["value"], e["consequence"]) for e in c["limits"]}
    assert {("min_percent", 75, "FZ"), ("max_missed_hours", 10, "no_final")} <= kinds
    assert all(e["status"] == "unknown" for e in c["limits"])   # veri yokken "ok" değil (madde 3)


def test_stale_records_flagged(store):
    c = by_course(store)["HCIV 102"]
    assert c["stale_records"] is True and c["last_record_date"] == "2026-10-23"
    assert "son kayıt 2026-10-23" in c["note"]
    assert by_course(store)["CTIS 365"]["stale_records"] is False


@pytest.mark.parametrize(("left", "wk", "below", "status"), [
    (-1, 3, False, "exceeded"), (2, 3, False, "critical"), (5, 3, False, "warning"), (9, 3, True, "warning"),
    (9, 3, False, "ok"), (None, None, False, "ok"),
])
def test_status_levels(left, wk, below, status):
    assert P._status(left, wk, below) == status


def test_render_shows_scopes_and_notes(store):
    text = "\n".join(render_attendance(build_attendance(store, NOW, TZ)))
    assert "lab: en çok 7 saat kaçırma → component_zero: In-lab Participation, Lab Exam" in text
    assert "HCIV 101: SAIS'te yoklama girilmemiş" in text
    assert "haftadır yeni yoklama yok" in text


# -- madde 3: veri yokken durum "unknown" ----------------------------------------------------------

def test_no_records_is_unknown_not_ok(store):
    c = by_course(store)["HCIV 101"]
    assert c["status"] == "unknown" and c["has_unknown_scopes"] is False
    assert all(e["missed_hours"] is None and e["can_still_miss"] is None for e in c["limits"])


def test_mixed_known_and_unknown_scopes(store):
    c = by_course(store)["CTIS 365"]
    lab = next(e for e in c["limits"] if e["scope"] == "lab")
    lec = next(e for e in c["limits"] if e["scope"] == "lecture" and e["rule_kind"] == "max_missed_hours")
    assert lab["status"] == "unknown" and lec["status"] == "ok"
    assert c["status"] == "warning"          # bilinen satırların en kötüsü (yüzde kuralı şu an altında)
    assert c["has_unknown_scopes"] is True


def test_course_without_rule_or_records_is_unknown(store):
    g = _course(store, "GE 250")
    _schedule(store, g, "Face-to-face Lecture", 1, weekday=4)
    c = by_course(store)["GE 250"]
    assert c["status"] == "unknown" and c["limits"] == [] and c["reason"]


def test_shared_rollup_for_fz_and_brief(store):
    from odtu_asistan.services.brief import build_brief

    by = {a["course"]: a for a in P.attendance_limits(store)}
    assert by["HCIV 101"]["status"] == "unknown" and by["HCIV 101"]["warn"] is False
    assert by["CTIS 365"]["has_unknown_scopes"] is True
    brief = build_brief(store, NOW, TZ)
    hciv = next(a for a in brief["attendance"] if a["course"] == "HCIV 101")
    assert hciv["status"] == "unknown" and hciv["note"] == "devam verisi yok"
    from odtu_asistan.interfaces.render import render_brief
    text = "\n".join(render_brief(brief))
    assert "HCIV 101: devam verisi yok" in text


def test_grade_plan_fz_attendance_unknown_text(store):
    from odtu_asistan.store import read

    plan = P.build_grade_plan(store, read.CourseRef(store.ids["HCIV 101"], "HCIV 101", "x"))
    assert plan["fz"]["attendance"]["status"] == "unknown"
    assert "devam verisi yok" in P.attendance_warning_text(plan["fz"]["attendance"])


def test_limit_matches_binding_row_exactly(store):
    """Madde 11a: `limit` (deprecated) bağlayıcı satırdan birebir türetilir, tek ondalık."""
    for c in by_course(store).values():
        if "limit" not in c or c["limit"]["scope"] is None:   # kaydı olmayan ders: bağlayıcı satır yok
            continue
        binding = [e for e in c["limits"] if e["scope"] == c["limit"]["scope"]
                   and e["rule_kind"] == c["limit"]["rule_kind"]]
        assert c["limit"]["can_still_miss"] == binding[0]["can_still_miss"]
        v = c["limit"]["can_still_miss"]
        assert v is None or round(v, 1) == v
