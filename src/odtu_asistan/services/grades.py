"""Not listesi (`odtu grades`, `list_grades`): Moodle esastır (Kemal'in kararı, 2026-11-12).

Aynı kalem hem Moodle'da hem SAIS'te notlanmışsa Moodle'ınki gösterilir, SAIS'inki gizlenir
(`stars_shadowed`). SAIS'te olup Moodle'da karşılığı olmayan notlar "yalnızca SAIS" diye kalır.
Eşleşme `grade_match` ile skorlanır: tür + numara, SAIS açıklamasının Moodle başlığıyla örtüşmesi, aynı
aralık ve değer. Eşik altı ama yakın eşleşmeler gizlenmez, `match_suggestions` ile uyarı olarak döner.
Kod not hesaplamaz; değerler kaynakların gösterdiği metinlerdir (yanında sayısal `grade_value` vardır).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from odtu_asistan import grade_match
from odtu_asistan.services.common import envelope, grade_view
from odtu_asistan.services.planning import _number
from odtu_asistan.store import read
from odtu_asistan.store.repo import Store

NOTE = ("Moodle esastır: aynı kalem iki yerde notlandıysa Moodle'ınki geçerli, SAIS'inki gizlendi "
        "(stars_shadowed). source='stars' olanlar Moodle'da karşılığı bulunmayan notlardır. source='syllabus' "
        "olanlar syllabus'ta olup henüz notlanmamış kalemlerdir (graded: false; weight syllabus ağırlığı).")


def _graded(row: sqlite3.Row) -> bool:
    return row["grade_raw"] is not None or (row["grade_text"] or "-").strip() not in ("", "-")


def _key(row: sqlite3.Row) -> tuple[str | None, int | None]:
    return grade_match.norm_kind(row["title"], row["item_type"]), _number(row["title"] or "")


def shadowed_by_moodle(rows: list[sqlite3.Row]) -> set[int]:
    """Moodle'da aynı not olarak eşleşen (skor ≥ grade_match.SHADOW_MIN) SAIS not kalemlerinin id'leri."""
    return set(grade_match.shadowed_ids(rows))


def reconcile_grade_events(store: Store, course_ids: list[int] | None = None) -> int:
    """Gölgelenen SAIS notlarının mevcut not olaylarını `duplicate_of` ile işaretler (sync sonunda).

    Moodle notu SAIS kopyasından sonra gelirse SAIS olayı zaten yazılmıştır; burada işaretlenir ve
    artık "önemli" sayılmaz. Eşleşme bozulursa (ör. Moodle notu kaldırıldı) işaret kalkar. Dönüş: değişen satır.
    """
    conn = store.conn
    if course_ids is None:
        course_ids = [int(r[0]) for r in conn.execute(
            "SELECT DISTINCT course_id FROM grades WHERE source = 'stars' AND course_id IS NOT NULL")]
    changed = 0
    for cid in course_ids:
        shadows = grade_match.shadowed_ids(read.grades(conn, cid))
        for r in conn.execute(
                """SELECT id, entity_id, duplicate_of FROM changes WHERE entity = 'grade' AND source = 'stars'
                   AND course_id = ? AND kind IN ('grade_posted', 'grade_changed')""", (cid,)).fetchall():
            m = shadows.get(int(r["entity_id"]))
            want = m.moodle_id if m else None
            if r["duplicate_of"] != want:
                conn.execute("UPDATE changes SET duplicate_of = ? WHERE id = ?", (want, r["id"]))
                changed += 1
    return changed


def _pct(x: float) -> str:
    return f"{x:g} %" if float(x).is_integer() else f"{x:.2f} %"


def ungraded_components(store: Store, course: read.CourseRef, rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    """Syllabus'ta olup henüz not defterinde notu olmayan kalemler (`graded: false`, source='syllabus').

    Birden çok adetli bileşen ("Lab Quiz ×2") kalan adetlere açılır; not defterinde notsuz da olsa
    kaydı bulunan kalem (ör. "HW1 (Upload)") tekrar listelenmez.
    """
    from odtu_asistan.services.planning import build_grade_plan

    plan = build_grade_plan(store, course)
    present = {_key(r) for r in rows if r["item_type"] != "course"}
    out = []
    for c in plan["components"]:
        if c["done_fraction"] >= 1 or c["multi"]:
            continue
        count = c["count"] or 1
        done = round(c["done_fraction"] * count)
        names = ([c["untrusted_name"]] if count == 1
                 else [f"{c['untrusted_name']} {i}" for i in range(done + 1, count + 1)])
        each = float(c["weight"]) / count
        for name in names:
            if (c["category"], _number(name)) in present and c["category"] is not None:
                continue
            out.append({"id": None, "source": "syllabus", "untrusted_title": name, "type": c["category"],
                        "graded": False, "grade": None, "range": None, "weight": _pct(each)})
    return out


def course_grades(store: Store, course: read.CourseRef, tz: str, *, graded_only: bool = False) -> dict[str, Any]:
    rows = read.grades(store.conn, course.id)
    matches = grade_match.match_rows(rows)
    hidden = {sid for sid, m in matches.items() if m.shadow}
    total = next((r for r in rows if r["item_type"] == "course" and r["source"] == "moodle"), None)
    items = [r for r in rows if r["item_type"] != "course" and int(r["id"]) not in hidden
             and (_graded(r) or not graded_only)]
    items.sort(key=lambda r: (r["source"] != "moodle", r["id"]))
    views = [grade_view(r, tz, with_course=False) for r in items]
    if not graded_only:
        views += ungraded_components(store, course, rows)
    return {
        "course": course.label,
        "count": len(views),
        "graded": sum(1 for r in items if _graded(r)),
        "items": views,
        "course_total": grade_view(total, tz, with_course=False) if total is not None else None,
        "stars_shadowed": [r["title"] for r in rows if int(r["id"]) in hidden],
        "stars_shadowed_items": [_shadow_view(r, matches[int(r["id"])], tz) for r in rows if int(r["id"]) in hidden],
        "match_suggestions": [_shadow_view(r, m, tz, key="possible_duplicate_of") | {"warning": (
            "SAIS kalemi Moodle'daki bir notla eşleşiyor olabilir ama emin değilim; iki kez sayılmış olabilir.")}
            for r in rows if (m := matches.get(int(r["id"]))) is not None and not m.shadow],
    }


def _shadow_view(row: sqlite3.Row, m: grade_match.Match, tz: str, *, key: str = "shadowed_by") -> dict[str, Any]:
    v = grade_view(row, tz, with_course=False)
    return {"id": v["id"], "untrusted_title": v["untrusted_title"], "grade": v["grade"],
            "grade_value": v.get("grade_value"), "range": v["range"],
            "untrusted_feedback": v.get("untrusted_feedback"), key: m.moodle_id,
            "untrusted_shadowed_by_title": m.moodle_title, "match_score": m.score, "match_reasons": m.reasons}


def build_grades(store: Store, now: datetime, tz: str, course: read.CourseRef | None = None,
                 *, graded_only: bool = False) -> dict[str, Any]:
    if course is not None:
        courses = [course]
    else:
        courses = [read.CourseRef(int(r["id"]), r["code"], r["name"]) for r in store.conn.execute(
            """SELECT DISTINCT c.id, c.code, c.name FROM grades g JOIN courses c ON c.id = g.course_id
               WHERE g.removed_at IS NULL ORDER BY COALESCE(c.code, c.name)""")]
    out = [course_grades(store, c, tz, graded_only=graded_only) for c in courses]
    if course is None:
        out = [c for c in out if c["count"] or (c["course_total"] or {}).get("graded")]
    return envelope(store, now, tz, note=NOTE, graded_only=graded_only, courses=out)
