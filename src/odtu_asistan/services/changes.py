"""Yakalanan değişiklikler: görünüm modeli ve önem kuralı.

`odtu changes`, `odtu brief`, `list_changes` tool'u ve bildirimler aynı
görünümü kullanır. Önem kuralı düz koddur (model yok): kullanıcının bir şey
yapmasını gerektirebilecek değişiklikler önemlidir.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from odtu_asistan.config import DEFAULT_TIMEZONE

from odtu_asistan.services.common import course_label, local_time
from odtu_asistan.store import read
from odtu_asistan.store.repo import Store
from odtu_asistan.timeutil import from_iso, to_iso

DEADLINE_KINDS = ("assignment", "quiz", "exam")
# Son tarih değişikliği ancak şu kadar öne çekildiyse ya da (ileri/geri) şu kadar değiştiyse önemlidir (madde 8).
DUE_EARLIER_IMPORTANT = timedelta(minutes=30)
DUE_SHIFT_IMPORTANT = timedelta(hours=24)
NEWS_KINDS = (*DEADLINE_KINDS, "announcement")
DEFAULT_DAYS = 14
PER_COURSE = 10


def _json(text: str | None) -> dict[str, Any]:
    if not text:
        return {}
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _in_future(iso: str | None, now: datetime) -> bool:
    return bool(iso) and from_iso(iso) >= now  # type: ignore[arg-type]


def _normalized_due(iso: str, tz: str) -> datetime:
    """Yerel 00:00 bir önceki günün 23:59'u sayılır: "ertesi gün 00:00" ↔ "23:59" farkı bir dakikadır, gün değil."""
    local = from_iso(iso).astimezone(ZoneInfo(tz))
    if (local.hour, local.minute) == (0, 0):
        local -= timedelta(minutes=1)
    return local


def due_shift_important(old: str | None, new: str | None, tz: str = DEFAULT_TIMEZONE) -> bool:
    """Son tarih eklendi/kaldırıldı, en az DUE_EARLIER_IMPORTANT öne çekildi ya da en az DUE_SHIFT_IMPORTANT
    değişti mi. Daha küçük kaymalar (10:00 → 10:05, 00:00 → 23:59) kaydedilir ama önemli değildir."""
    if not old or not new:
        return old != new
    delta = _normalized_due(new, tz) - _normalized_due(old, tz)
    return -delta >= DUE_EARLIER_IMPORTANT or abs(delta) >= DUE_SHIFT_IMPORTANT


def is_important(row: sqlite3.Row, now: datetime) -> bool:
    kind, item_kind = row["kind"], row["item_kind"]
    if "duplicate_of" in row.keys() and row["duplicate_of"] is not None:  # noqa: SIM118
        return False   # Moodle'daki aynı notun SAIS kopyası (madde 1)
    if kind in ("grade_posted", "grade_changed", "absence_added", "letter_posted", "gpa_posted",
                "mentions_me", "syllabus_changed"):
        return True
    if kind == "new":
        return item_kind in NEWS_KINDS
    if kind == "due_changed":
        return item_kind in DEADLINE_KINDS and due_shift_important(_json(row["old"]).get("due_at"),
                                                                     _json(row["new"]).get("due_at"))
    if kind == "removed":
        return item_kind in DEADLINE_KINDS and _in_future(_json(row["old"]).get("due_at"), now)
    if kind == "restored":
        return item_kind in DEADLINE_KINDS and _in_future(row["due_at"], now)
    if kind == "updated" and item_kind == "exam":
        fields = _json(row["new"]).get("fields", [])
        return ("location" in fields or "ends_at" in fields) and _in_future(row["due_at"], now)
    return False


def change_view(row: sqlite3.Row, now: datetime, tz: str) -> dict[str, Any]:
    old, new = _json(row["old"]), _json(row["new"])
    out: dict[str, Any] = {
        "id": row["id"],
        "at_local": local_time(row["at"], tz),
        "source": row["source"],
        "course": course_label(row) if (row["course_code"] or row["course_name"]) else None,
        "change": row["kind"],
        "entity": row["entity"],
        "entity_id": row["entity_id"],
        "important": is_important(row, now),
        "untrusted_title": row["title"],
    }
    if row["entity"] == "item":
        out["item_kind"] = row["item_kind"]
        if row["item_module"]:
            out["module"] = row["item_module"]
        if row["due_at"]:
            out["due_local"] = local_time(row["due_at"], tz)
    kind = row["kind"]
    if kind == "due_changed":
        out["due_old_local"] = local_time(old.get("due_at"), tz)
        out["due_new_local"] = local_time(new.get("due_at"), tz)
    elif kind == "updated":
        out["fields"] = new.get("fields", [])
        for f in ("status", "title", "opens_at", "location", "ends_at"):
            if f in new.get("fields", []):
                out[f"{f}_old"] = old.get(f)
                out[f"{f}_new"] = new.get(f)
    elif kind == "removed" and old.get("due_at"):
        out["due_local"] = local_time(old["due_at"], tz)
    elif kind in ("grade_posted", "grade_changed"):
        out["grade"] = new.get("grade")
        if kind == "grade_changed":
            out["grade_old"] = old.get("grade")
    elif kind == "absence_added":
        out.update({k: v for k, v in new.items() if k in ("date", "attended", "hours")})
    elif kind == "letter_posted":
        out.update({"semester": new.get("semester"), "letter": new.get("letter"),
                    "letter_old": old.get("letter"), "credits": new.get("credits")})
    elif kind == "gpa_posted":
        out.update({"semester": new.get("semester"), "gpa": new.get("gpa"), "cumgpa": new.get("cumgpa"),
                    "standing": new.get("standing")})
    elif kind == "mentions_me":
        # Dosya/sayfa metninde öğrencinin numarası ya da adı geçen satır (dış içerik).
        out["untrusted_line"] = new.get("line")
        if new.get("header"):
            out["untrusted_header"] = new.get("header")
    elif kind == "syllabus_changed":
        # Moodle syllabus dosyası değişti: kurallar/ağırlıklar yeniden ayrıştırıldı.
        out["untrusted_file"] = new.get("file")
        out["parse_status"] = new.get("status")
    if "duplicate_of" in row.keys() and row["duplicate_of"] is not None:  # noqa: SIM118
        out["duplicate_of"] = row["duplicate_of"]   # aynı notun Moodle kalemi (grades.id)
    if row["seen_at"]:
        out["seen"] = True
    return out


GRADE_KINDS = ("grade_posted", "grade_changed", "letter_posted", "gpa_posted")


def build_changes(store: Store, now: datetime, tz: str, *, days: int = DEFAULT_DAYS,
                  unseen_only: bool = True, course_id: int | None = None,
                  per_course: int = PER_COURSE, exclude: tuple[str, ...] = ()) -> dict[str, Any]:
    """Derse göre gruplanmış değişiklikler. Önemliler önce; ders başına `per_course` satır.
    `exclude`: bu türler (ör. özetin ayrı bölümde gösterdiği notlar) dışarıda kalır."""
    since = to_iso(now - timedelta(days=days))
    rows = read.changes(store.conn, since, unseen_only=unseen_only, course_id=course_id)
    views = [change_view(r, now, tz) for r in rows if r["kind"] not in exclude]

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for v in views:
        groups[v["course"] or "-"].append(v)
    out_groups = []
    for course, items in sorted(groups.items()):
        items.sort(key=lambda v: (not v["important"], v["at_local"] or "", v["id"]))
        out_groups.append({"course": course, "count": len(items),
                           "important": sum(1 for v in items if v["important"]),
                           "items": items[:per_course], "more": max(0, len(items) - per_course)})
    return {
        "window": {"days": days, "since_local": local_time(since, tz)},
        "unseen_only": unseen_only,
        "total": len(views),
        "important": sum(1 for v in views if v["important"]),
        "groups": out_groups,
        "ids": [v["id"] for v in views],
    }


# -- tek satır metin (CLI, bildirim) -------------------------------------------------

_KIND_TR = {"assignment": "ödev", "quiz": "quiz", "exam": "sınav", "announcement": "duyuru",
            "resource": "dosya"}
_STATUS_TR = {"submitted": "teslim edildi", "new": "teslim yok", "draft": "taslak",
              "reopened": "yeniden açıldı"}


def _fmt(x: Any) -> str:
    if x is None:
        return "?"
    return str(int(x)) if float(x).is_integer() else str(x)


def short_time(local_iso: str | None) -> str:
    if not local_iso:
        return "?"
    return f"{datetime.fromisoformat(local_iso):%d.%m %H:%M}"


def describe_change(v: dict[str, Any]) -> str:
    """'HW2 (ödev): son tarih 12.11 23:59 → 14.11 23:59' gibi tek satır. Ders adı eklenmez."""
    title = v.get("untrusted_title") or "(adsız)"
    what = _KIND_TR.get(v.get("item_kind") or "", v.get("module") or "")
    label = f"{title} ({what})" if what else title
    kind = v["change"]
    if kind == "new":
        due = f", son tarih {short_time(v['due_local'])}" if v.get("due_local") else ""
        return f"yeni: {label}{due}"
    if kind == "due_changed":
        return f"{label}: son tarih {short_time(v.get('due_old_local'))} → {short_time(v.get('due_new_local'))}"
    if kind == "removed":
        due = f" (son tarihi {short_time(v['due_local'])} idi)" if v.get("due_local") else ""
        return f"kaldırıldı: {label}{due}"
    if kind == "restored":
        return f"geri geldi: {label}"
    if kind == "updated":
        if "status" in v.get("fields", []):
            new = _STATUS_TR.get(v.get("status_new") or "", v.get("status_new") or "?")
            return f"{label}: durum → {new}"
        if "title" in v.get("fields", []):
            return f"{v.get('title_old') or '?'} → yeni adı: {title}"
        if "location" in v.get("fields", []):
            return f"{label}: derslik {v.get('location_old') or '?'} → {v.get('location_new') or '?'}"
        if "ends_at" in v.get("fields", []):
            return f"{label}: bitiş saati değişti"
        return f"güncellendi: {label} ({', '.join(v.get('fields', []))})"
    if kind == "grade_posted":
        return f"not girildi: {title} → {v.get('grade') or '?'}"
    if kind == "grade_changed":
        return f"not değişti: {title} {v.get('grade_old') or '?'} → {v.get('grade') or '?'}"
    if kind == "letter_posted":
        was = f" (önce {v['letter_old']})" if v.get("letter_old") else ""
        return f"harf notu: {title} → {v.get('letter') or '?'}{was} [{v.get('semester') or '?'}]"
    if kind == "gpa_posted":
        standing = f", {v['standing']}" if v.get("standing") else ""
        return f"{v.get('semester') or title} GPA {v.get('gpa') or '?'} (CGPA {v.get('cumgpa') or '?'}{standing})"
    if kind == "absence_added":
        when = f" ({v['date']})" if v.get("date") else ""
        hours = (f", katılım {_fmt(v.get('attended'))}/{_fmt(v.get('hours'))} saat"
                 if v.get("hours") is not None else "")
        return f"devamsızlık: {title}{when}{hours}"
    if kind == "mentions_me":
        line = " ".join(str(v.get("untrusted_line") or "").split())
        head = " ".join(str(v.get("untrusted_header") or "").split())
        shown = f"{head} → {line}" if head else line
        return f"{title}: senin satırın — {shown[:160]}"
    if kind == "syllabus_changed":
        return f"syllabus değişti: {title} — kurallar ve ağırlıklar yeniden okundu (get_syllabus)"
    return f"{kind}: {label}"
