"""Ders özeti: `odtu course` ve `get_course_overview` tool'u bu modeli kullanır."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from odtu_asistan.services.common import envelope, grade_view, item_view, local_time
from odtu_asistan.services.mail_tasks import local_today, resolve_mail_items
from odtu_asistan.store import read
from odtu_asistan.store.repo import Store
from odtu_asistan.timeutil import to_iso

UPCOMING_DAYS = 60
RECENT_DAYS = 14
RECENT_LIMIT = 10
PEOPLE_NOTE = ("Sayılar Moodle'ın öğrenciye gösterdiği katılımcılardır; ayrı gruplu derslerde "
               "yalnızca kendi grubundakiler sayılır. Tam liste için search_people / `odtu people`.")


def _staff(rows: list[Any]) -> list[dict[str, Any]]:
    """Aynı kişinin birden çok rolü (ör. TA hem editing hem non-editing) tek satırda toplanır."""
    merged: dict[str, dict[str, Any]] = {}
    for r in rows:
        person = merged.setdefault(r["fullname"], {"name": r["fullname"], "roles": []})
        person["roles"].append({"role": r["role"], "role_name": r["role_name"]})
    return list(merged.values())


def build_course(store: Store, course: read.CourseRef, now: datetime, tz: str) -> dict[str, Any]:
    conn = store.conn
    now_s = to_iso(now)
    row = conn.execute("SELECT instructor FROM courses WHERE id = ?", (course.id,)).fetchone()
    people = read.course_people(conn, course.id)
    grade_rows = read.grades(conn, course.id)
    total = [grade_view(g, tz, with_course=False) for g in grade_rows if g["item_type"] == "course"]
    items = [grade_view(g, tz, with_course=False) for g in grade_rows if g["item_type"] != "course"]
    upcoming = read.upcoming(conn, now_s, to_iso(now + timedelta(days=UPCOMING_DAYS)), course.id)
    recent = read.course_updates(conn, to_iso(now - timedelta(days=RECENT_DAYS)), now_s, course.id,
                                 limit=RECENT_LIMIT)
    res = resolve_mail_items(conn, local_today(now, tz), local_today(now + timedelta(days=UPCOMING_DAYS), tz), now,
                             tz, course.id)
    recent_items = []
    for r in recent.rows:
        it = item_view(r, now, tz)
        it["added_local"] = local_time(r["added_at"], tz)
        recent_items.append(it)

    return envelope(
        store, now, tz,
        course={"label": course.label, "name": course.name,
                "instructor": row["instructor"] if row else None},
        staff=_staff(people.staff),
        people={"role_counts": people.role_counts, "refreshed_local": local_time(people.fetched_at, tz),
                "note": PEOPLE_NOTE},
        untrusted_my_groups=people.groups,
        course_total=total[0] if total else None,
        grades=items,
        upcoming={"days": UPCOMING_DAYS, "items": res.annotate([item_view(r, now, tz) for r in upcoming]),
                  # Hocanın maillerinden çıkan görev/iptaller; list_upcoming ile aynı bağlama kuralları (madde 11c).
                  "mail_items": res.items, "hidden_mail_items": len(res.hidden)},
        recently_added={"days": RECENT_DAYS, "truncated": recent.truncated, "items": recent_items},
        item_counts=read.active_kind_counts(conn, course.id),
    )
