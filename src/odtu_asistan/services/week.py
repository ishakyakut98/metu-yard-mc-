"""Haftalık görünüm: `odtu week` ve `get_week` tool'u bu modeli kullanır.

Bölümler: yaklaşan teslim/quiz, süresi geçmiş ve teslim edilmemiş ödevler,
yeni girilen notlar, yeni duyurular, derslere eklenenler. Model gerekmez.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from odtu_asistan.services.common import envelope, grade_view, item_view, local_time
from odtu_asistan.i18n import t
from odtu_asistan.services.mail_tasks import local_today, resolve_mail_items
from odtu_asistan.store import read
from odtu_asistan.store.repo import Store
from odtu_asistan.timeutil import to_iso

DEFAULT_DAYS = 7
OVERDUE_LOOKBACK = timedelta(days=14)
ADDED_PER_COURSE = 5
ADDED_KINDS = ("resource", "assignment", "quiz")


def _with_added(row: Any, now: datetime, tz: str) -> dict[str, Any]:
    it = item_view(row, now, tz)
    it["added_local"] = local_time(row["added_at"], tz)
    return it


def build_week(store: Store, now: datetime, tz: str, days: int = DEFAULT_DAYS) -> dict[str, Any]:
    conn = store.conn
    until = now + timedelta(days=days)
    since = now - timedelta(days=days)
    now_s, until_s, since_s = to_iso(now), to_iso(until), to_iso(since)

    res = resolve_mail_items(conn, local_today(now, tz), local_today(until, tz), now, tz)
    upcoming = res.annotate([item_view(r, now, tz) for r in read.upcoming(conn, now_s, until_s)])
    overdue = [item_view(r, now, tz) for r in read.overdue_unsubmitted(conn, to_iso(now - OVERDUE_LOOKBACK), now_s)]
    new_grades = [grade_view(r, tz, with_feedback=False) for r in read.recent_grades(conn, since_s, now_s)]
    ann = read.course_updates(conn, since_s, now_s, kinds=("announcement",))
    added = read.course_updates(conn, since_s, now_s, kinds=ADDED_KINDS)

    by_course: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in added.rows:
        by_course[r["course_code"] or r["course_name"]].append(_with_added(r, now, tz))
    added_groups = [{"course": c, "count": len(items), "items": items[:ADDED_PER_COURSE],
                     "more": max(0, len(items) - ADDED_PER_COURSE)}
                    for c, items in sorted(by_course.items())]

    body: dict[str, Any] = {
        "window": {"days_each_side": days, "days": days, "since_local": local_time(since_s, tz), "until_local": local_time(until_s, tz)},
        "upcoming": upcoming,
        "overdue_unsubmitted": overdue,
        "new_grades": new_grades,
        "announcements": [_with_added(r, now, tz) for r in ann.rows],
        "added": added_groups,
        "added_truncated": added.truncated,
        "from_mail": res.items,
        "hidden_mail_items": len(res.hidden),
        "course_sources": [c for c in read.course_sources(conn) if c["reason"]],
    }
    notes = []
    if any(o["status"] is None for o in overdue):
        notes.append(t("week.note.status_unknown"))
    if added.unknown_date:
        notes.append(t("week.note.unknown_date", n=added.unknown_date))
    if body["course_sources"]:
        notes.append(t("week.note.course_sources"))
    if body["from_mail"]:
        notes.append(t("week.note.from_mail"))
    if notes:
        body["notes"] = notes
    return envelope(store, now, tz, **body)
