"""Görünüm modeli yardımcıları: tool'lar, CLI ve ileride MCP/UI aynı sözlükleri kullanır.

Kurallar (mimari §3): kalan süre ve yerel saati kod hesaplar (6); her sonuç
verinin tazeliğini taşır (7); dış içerik `untrusted_` önekli alanlarda döner (4).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from odtu_asistan.grade_match import parse_range, to_number
from odtu_asistan.store import read
from odtu_asistan.store.repo import Store
from odtu_asistan.timeutil import from_iso

SOURCE = "moodle"
STALE_AFTER = timedelta(hours=6)  # sync 2 saatte bir: 3 kaçırılmış sync
# SAIS elle girişle okunur ve az değişir; 3 günden eskisi "eski" sayılır.
STALE_AFTER_BY_SOURCE = {"moodle": STALE_AFTER, "stars": timedelta(days=3)}


def local_time(iso: str | None, tz: str) -> str | None:
    if not iso:
        return None
    return from_iso(iso).astimezone(ZoneInfo(tz)).isoformat(timespec="minutes")


def humanize(delta: timedelta) -> str:
    """Pozitif süre → '2 gün 3 saat' / '3 saat 15 dakika' / '15 dakika' (dil: i18n)."""
    from odtu_asistan import i18n

    return i18n.humanize(delta)


def course_label(row: sqlite3.Row) -> str:
    return row["course_code"] or row["course_name"]


def _submitted(row: Any) -> bool | None:
    if row["kind"] != "assignment" or row["status"] is None:
        return None
    return row["status"] == "submitted"


def deadline_state(row: Any, now: datetime) -> dict[str, Any]:
    """Son tarih durumu, tek kural (madde 2): bütün tool'lar ve `odtu brief` bunu kullanır.

    Bir kayıt ancak son tarihi geçmişse VE teslim edilmemişse `overdue: true` olur. Teslim edilmiş ödevde
    `overdue: false`; teslim zamanı biliniyorsa `submitted_late` (son tarihten sonra mı). Teslim kavramı olmayan
    kayıtlarda (quiz, sınav) son tarihin geçmesi yeterlidir.
    """
    if not row["due_at"]:
        return {}
    due = from_iso(row["due_at"])
    submitted = _submitted(row)
    out: dict[str, Any] = {}
    if due >= now:
        out["overdue"] = False
        out["remaining"] = humanize(due - now)
    elif submitted:
        out["overdue"] = False
    else:
        out["overdue"] = True
        out["overdue_by"] = humanize(now - due)
    if row["kind"] == "assignment":
        out["submitted"] = submitted
        keys = row.keys()
        sub_at = row["submitted_at"] if "submitted_at" in keys else None
        if submitted:
            out["submitted_late"] = None if not sub_at else from_iso(sub_at) > due
    return out


def item_view(row: sqlite3.Row, now: datetime, tz: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": row["id"],
        "course": course_label(row),
        "kind": row["kind"],
        "module": row["module"],
        "untrusted_title": row["title"],
    }
    if row["parent_title"]:
        out["untrusted_folder"] = row["parent_title"]
    if row["due_at"]:
        out["due_local"] = local_time(row["due_at"], tz)
        out.update(deadline_state(row, now))
    if row["opens_at"]:
        out["opens_local"] = local_time(row["opens_at"], tz)
    keys = row.keys()
    if "ends_at" in keys and row["ends_at"]:
        out["ends_local"] = local_time(row["ends_at"], tz)
    if "location" in keys and row["location"]:
        out["untrusted_location"] = row["location"]
    if row["kind"] == "exam":
        out["source"] = row["source"]
    if row["kind"] == "assignment":
        out["status"] = row["status"]
        out["submitted"] = _submitted(row)
        if out["submitted"] and "submitted_at" in keys and row["submitted_at"]:
            out["submitted_local"] = local_time(row["submitted_at"], tz)
    out["url"] = row["url"]
    return out


def grade_view(row: sqlite3.Row, tz: str, *, with_course: bool = True,
               with_feedback: bool = True) -> dict[str, Any]:
    """Not kalemi. Değerler Moodle'ın biçimlendirdiği metinlerdir; kod hesap yapmaz."""
    has_grade = row["grade_raw"] is not None or (row["grade_text"] or "-").strip() not in ("", "-")
    out: dict[str, Any] = {"id": row["id"]}
    if "source" in row.keys():  # noqa: SIM118 — sqlite3.Row'da `in row` değerlere bakar
        out["source"] = row["source"]
    if with_course:
        out["course"] = course_label(row)
    out["untrusted_title"] = row["title"]
    out["type"] = row["item_type"]
    if row["module"]:
        out["module"] = row["module"]
    out["graded"] = has_grade
    out["grade"] = row["grade_text"] if has_grade else None
    out["range"] = row["range_text"]
    # Ham metin kaynağın gösterdiği gibi kalır ("4,5", "0–5"); yanında sayısal biçim (madde 11d).
    out["grade_value"] = (float(row["grade_raw"]) if row["grade_raw"] is not None
                          else to_number(row["grade_text"])) if has_grade else None
    out["range_min"], out["range_max"] = parse_range(row["range_text"])
    if has_grade and row["percentage_text"] and row["percentage_text"].strip() != "-":
        out["percentage"] = row["percentage_text"]
    if row["weight_text"] and row["weight_text"].strip() != "-":
        out["weight"] = row["weight_text"]
    if row["hidden"]:
        out["hidden"] = True
    if row["grade_seen_at"]:
        out["posted_local"] = local_time(row["grade_seen_at"], tz)
    if with_feedback and row["feedback"]:
        out["untrusted_feedback"] = row["feedback"]
    return out


_NEVER_NOTE = {
    "moodle": "Moodle henüz hiç başarıyla sync edilmedi; `odtu sync` çalıştırılmalı.",
    "stars": "SAIS henüz hiç okunmadı; `odtu sais login` ve `odtu sais sync` gerekir.",
    "mail": "Okul maili henüz hiç okunmadı; `odtu mail --setup` ve `odtu sync` gerekir.",
}


def freshness_info(store: Store, now: datetime, tz: str, source: str = SOURCE) -> dict[str, Any]:
    f = read.freshness(store.conn, source)
    if f.last_ok_at is None:
        return {"last_sync_local": None, "stale": True,
                "note": _NEVER_NOTE.get(source, f"{source} henüz hiç sync edilmedi.")}
    age = now - from_iso(f.last_ok_at)
    out: dict[str, Any] = {
        "last_sync_local": local_time(f.last_ok_at, tz),
        "age_hours": round(age.total_seconds() / 3600, 1),
        "stale": age > STALE_AFTER_BY_SOURCE.get(source, STALE_AFTER),
    }
    if f.last_attempt_ok is False and f.last_attempt_at and f.last_attempt_at > f.last_ok_at:
        out["last_attempt_failed"] = True
    return out


def envelope(store: Store, now: datetime, tz: str, **body: Any) -> dict[str, Any]:
    return {"now_local": now.astimezone(ZoneInfo(tz)).isoformat(timespec="minutes"),
            **body, "freshness": freshness_all(store, now, tz)}


def freshness_all(store: Store, now: datetime, tz: str) -> dict[str, Any]:
    """Moodle her zaman; mail yalnızca bir kez denendiyse; SAIS yalnızca bir kez denendiyse (henüz kurulmamışsa gürültü olmasın)."""
    out = {"moodle": freshness_info(store, now, tz)}
    if read.freshness(store.conn, "stars").last_attempt_at or store.get_meta("stars_login_needed"):
        out["stars"] = freshness_info(store, now, tz, "stars")
        if store.get_meta("stars_login_needed"):
            out["stars"]["login_needed"] = True
    if read.freshness(store.conn, "mail").last_attempt_at:   # mail yalnızca kurulduysa
        out["mail"] = freshness_info(store, now, tz, "mail")
    return out
