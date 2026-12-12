"""Store sorguları: dersler, kayıtlar (items), notlar, ders kadrosu, sync çalıştırmaları, meta.

Connector'lar yalnızca bu katmanı bilir. Değişiklik yakalamanın tamamı
(`changes` tablosu) M2'de; burada first_seen / last_seen / removed_at /
content_hash tutulur.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from odtu_asistan.text import fold

COURSE_CODE_RE = re.compile(r"\b([A-Z]{2,5}) ?(\d{3})\b")


def extract_course_code(*names: str | None) -> str | None:
    """'CTIS 365 (All Sections)' → 'CTIS 365'. Bulunamazsa None."""
    for name in names:
        if not name:
            continue
        m = COURSE_CODE_RE.search(name)
        if m:
            return f"{m.group(1)} {m.group(2)}"
    return None


@dataclass(frozen=True)
class ItemRecord:
    source: str
    external_id: str
    kind: str
    title: str
    course_id: int | None = None
    module: str | None = None
    parent_external_id: str | None = None
    due_at: str | None = None
    opens_at: str | None = None
    body: str | None = None
    url: str | None = None
    # None = bu sync'te bilinmiyor; depodaki değer korunur.
    status: str | None = None
    source_created_at: str | None = None
    location: str | None = None   # sınav derslikleri (SAIS)
    ends_at: str | None = None    # sınav bloğunun bitişi (SAIS)
    # Moodle teslim zamanı; None = bu sync'te bilinmiyor, depodaki değer korunur (hash'e girmez).
    submitted_at: str | None = None


def _hash(rec: ItemRecord, status: str | None) -> str:
    fields: list[object] = [rec.kind, rec.module, rec.parent_external_id, rec.title, rec.due_at, rec.opens_at,
                            rec.body, rec.url, status, rec.source_created_at]
    # Yalnızca doluysa: Moodle kayıtlarının (0005 öncesi) hash'i değişmesin.
    if rec.location is not None or rec.ends_at is not None:
        fields += [rec.location, rec.ends_at]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()


# Değişiklik satırında karşılaştırılan alanlar; yalnızca _VALUED olanların değeri saklanır.
_TRACKED_ITEM_FIELDS = ("kind", "module", "title", "due_at", "opens_at", "body", "url", "status",
                        "location", "ends_at")
_VALUED_ITEM_FIELDS = ("title", "opens_at", "status", "location", "ends_at")


@dataclass(frozen=True)
class GradeRecord:
    source: str
    external_id: str
    course_id: int
    title: str
    item_type: str | None = None
    module: str | None = None
    grade_raw: float | None = None
    grade_text: str | None = None
    range_text: str | None = None
    percentage_text: str | None = None
    weight_text: str | None = None
    feedback: str | None = None
    hidden: bool = False
    graded_at: str | None = None

    @property
    def has_grade(self) -> bool:
        """Öğrencinin gördüğü bir not var mı? Moodle boş notu '-' olarak biçimlendirir."""
        if self.grade_raw is not None:
            return True
        return bool(self.grade_text and self.grade_text.strip() not in ("", "-"))


def _grade_hash(rec: GradeRecord) -> str:
    payload = json.dumps(
        [rec.title, rec.item_type, rec.module, rec.grade_raw, rec.grade_text, rec.range_text,
         rec.percentage_text, rec.weight_text, rec.feedback, rec.hidden, rec.graded_at],
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


@dataclass(frozen=True)
class AttendanceRecord:
    source: str
    external_id: str
    course_id: int
    title: str
    date: str                  # yerel YYYY-MM-DD
    attended: float | None
    hours: float | None

    @property
    def missed(self) -> float:
        if self.attended is None or self.hours is None:
            return 0.0
        return max(0.0, self.hours - self.attended)


def _attendance_hash(rec: AttendanceRecord) -> str:
    payload = json.dumps([rec.title, rec.date, rec.attended, rec.hours], ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


@dataclass(frozen=True)
class ScheduleSlot:
    course_id: int | None
    weekday: int
    start: str
    end: str
    room: str | None
    kind: str | None
    spare: bool = False
    section: str | None = None


@dataclass(frozen=True)
class StaffRow:
    fullname: str
    role: str
    role_name: str


@dataclass(frozen=True)
class PersonRecord:
    """Bir kişinin profil alanları. Metinler güvenilmez dış içeriktir."""

    external_id: str
    fullname: str
    firstname: str | None = None
    lastname: str | None = None
    email: str | None = None
    city: str | None = None
    country: str | None = None
    department: str | None = None
    idnumber: str | None = None
    description: str | None = None
    customfields: tuple[tuple[str, str, str], ...] = ()   # (shortname, name, value)
    courses: tuple[tuple[str, str, str], ...] = ()        # (external_id, shortname, fullname)
    firstaccess: str | None = None
    lastaccess: str | None = None


@dataclass(frozen=True)
class MemberRecord:
    person: PersonRecord
    kind: str                                  # kadro | öğrenci | tanınmayan
    roles: tuple[tuple[str, str], ...] = ()    # (kısa ad, görünen ad)
    groups: tuple[str, ...] = ()
    lastcourseaccess: str | None = None


@dataclass(frozen=True)
class LiveProfile:
    """Tek kişi tazelemesinin yalnızca orada gelen alanları."""

    timezone: str | None = None
    suspended: bool | None = None
    online: bool | None = None
    profile_url: str | None = None


_PERSON_COLUMNS = ("fullname", "firstname", "lastname", "email", "city", "country", "department",
                   "idnumber", "description", "customfields", "firstaccess", "lastaccess")


def _person_values(rec: PersonRecord) -> tuple[object, ...]:
    fields = json.dumps([{"shortname": s, "name": n, "value": v} for s, n, v in rec.customfields],
                        ensure_ascii=False) if rec.customfields else None
    return (rec.fullname, rec.firstname, rec.lastname, rec.email, rec.city, rec.country, rec.department,
            rec.idnumber, rec.description, fields, rec.firstaccess, rec.lastaccess)


class Store:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    # -- meta ---------------------------------------------------------------

    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    # -- değişiklikler (mimari §4.3) -------------------------------------------

    def record_change(self, now: str, *, source: str, entity: str, entity_id: int,
                      course_id: int | None, kind: str, old: dict | None = None,
                      new: dict | None = None) -> None:
        """`changes`'e bir satır yazar. Çağıran baseline yazımlarında bunu çağırmaz."""
        self.conn.execute(
            """INSERT INTO changes(at, source, entity, entity_id, course_id, kind, old, new)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (now, source, entity, entity_id, course_id, kind,
             json.dumps(old, ensure_ascii=False) if old is not None else None,
             json.dumps(new, ensure_ascii=False) if new is not None else None),
        )

    def mark_changes_seen(self, ids: Iterable[int], now: str) -> int:
        ids = list(ids)
        if not ids:
            return 0
        cur = self.conn.execute(
            f"UPDATE changes SET seen_at = ? WHERE seen_at IS NULL AND id IN ({','.join('?' * len(ids))})",
            (now, *ids))
        return cur.rowcount

    def mark_changes_seen_until(self, until: str, now: str) -> int:
        """`until`dan (dahil) önce yakalanan bütün görülmemiş değişiklikleri görüldü işaretler."""
        return self.conn.execute("UPDATE changes SET seen_at = ? WHERE seen_at IS NULL AND at <= ?",
                                 (now, until)).rowcount

    def mark_changes_notified(self, ids: Iterable[int], now: str) -> int:
        ids = list(ids)
        if not ids:
            return 0
        cur = self.conn.execute(
            f"UPDATE changes SET notified_at = ? WHERE notified_at IS NULL "
            f"AND id IN ({','.join('?' * len(ids))})", (now, *ids))
        return cur.rowcount

    # -- dersler ------------------------------------------------------------

    def course_id_for(self, source: str, external_id: str) -> int | None:
        row = self.conn.execute(
            "SELECT course_id FROM course_aliases WHERE source = ? AND external_id = ?",
            (source, external_id),
        ).fetchone()
        return int(row["course_id"]) if row else None

    def upsert_course_alias(self, source: str, external_id: str, external_name: str,
                            code: str | None, name: str) -> int:
        """Kaynak dersini kanonik derse bağlar, course_id döner.

        Önce alias, sonra ders kodu ile eşleştirilir; ikisi de yoksa yeni ders açılır.
        """
        row = self.conn.execute(
            "SELECT course_id FROM course_aliases WHERE source = ? AND external_id = ?",
            (source, external_id),
        ).fetchone()
        if row:
            self.conn.execute(
                "UPDATE course_aliases SET external_name = ? WHERE source = ? AND external_id = ?",
                (external_name, source, external_id),
            )
            return int(row["course_id"])

        course_id: int | None = None
        if code:
            found = self.conn.execute("SELECT id FROM courses WHERE code = ? ORDER BY id LIMIT 1",
                                      (code,)).fetchone()
            course_id = int(found["id"]) if found else None
        if course_id is None:
            cur = self.conn.execute("INSERT INTO courses(code, name) VALUES (?, ?)", (code, name))
            course_id = int(cur.lastrowid)
        self.conn.execute(
            "INSERT INTO course_aliases(source, external_id, external_name, course_id) VALUES (?, ?, ?, ?)",
            (source, external_id, external_name, course_id),
        )
        return course_id

    # -- kayıtlar -----------------------------------------------------------

    def item_id(self, source: str, external_id: str) -> int | None:
        row = self.conn.execute("SELECT id FROM items WHERE source = ? AND external_id = ?",
                                (source, external_id)).fetchone()
        return int(row["id"]) if row else None

    def upsert_item(self, rec: ItemRecord, now: str, *, baseline: bool) -> str:
        """Kaydı ekler ya da günceller. 'new' | 'updated' | 'unchanged' | 'restored' döner.

        Baseline değilse `changes`'e yazar: new, due_changed (eski/yeni tarih),
        updated (değişen alan adları; durum/başlık/açılış için eski/yeni değer), restored.
        """
        parent_id = self.item_id(rec.source, rec.parent_external_id) if rec.parent_external_id else None
        old = self.conn.execute(
            f"""SELECT id, content_hash, removed_at, {', '.join(_TRACKED_ITEM_FIELDS)}
                FROM items WHERE source = ? AND external_id = ?""",
            (rec.source, rec.external_id),
        ).fetchone()

        if old is None:
            cur = self.conn.execute(
                """INSERT INTO items(source, external_id, kind, module, course_id, parent_id, title,
                       due_at, opens_at, body, url, status, content_hash, source_created_at,
                       first_seen, last_seen, baseline, location, ends_at, submitted_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (rec.source, rec.external_id, rec.kind, rec.module, rec.course_id, parent_id,
                 rec.title, rec.due_at, rec.opens_at, rec.body, rec.url, rec.status,
                 _hash(rec, rec.status), rec.source_created_at, now, now, int(baseline),
                 rec.location, rec.ends_at, rec.submitted_at),
            )
            if not baseline:
                self.record_change(now, source=rec.source, entity="item", entity_id=int(cur.lastrowid),
                                   course_id=rec.course_id, kind="new",
                                   new={"due_at": rec.due_at} if rec.due_at else None)
            return "new"

        status = rec.status if rec.status is not None else old["status"]
        new_hash = _hash(rec, status)
        self.conn.execute(
            """UPDATE items SET kind = ?, module = ?, course_id = ?, parent_id = ?, title = ?,
                   due_at = ?, opens_at = ?, body = ?, url = ?, status = ?, content_hash = ?,
                   source_created_at = ?, last_seen = ?, removed_at = NULL, location = ?, ends_at = ?,
                   submitted_at = COALESCE(?, submitted_at)
               WHERE id = ?""",
            (rec.kind, rec.module, rec.course_id, parent_id, rec.title, rec.due_at, rec.opens_at,
             rec.body, rec.url, status, new_hash, rec.source_created_at, now, rec.location, rec.ends_at,
             rec.submitted_at, old["id"]),
        )
        if old["removed_at"] is not None:
            if not baseline:
                self.record_change(now, source=rec.source, entity="item", entity_id=int(old["id"]),
                                   course_id=rec.course_id, kind="restored")
            return "restored"
        if new_hash == old["content_hash"]:
            return "unchanged"
        if not baseline:
            self._item_diff_changes(rec, status, old, now)
        return "updated"

    def _item_diff_changes(self, rec: ItemRecord, status: str | None, old: sqlite3.Row, now: str) -> None:
        current = {"kind": rec.kind, "module": rec.module, "title": rec.title, "due_at": rec.due_at,
                   "opens_at": rec.opens_at, "body": rec.body, "url": rec.url, "status": status,
                   "location": rec.location, "ends_at": rec.ends_at}
        common = {"source": rec.source, "entity": "item", "entity_id": int(old["id"]),
                  "course_id": rec.course_id}
        skip = {"due_at"}
        if current["due_at"] != old["due_at"]:
            self.record_change(now, **common, kind="due_changed",
                               old={"due_at": old["due_at"]}, new={"due_at": rec.due_at})
            skip.add("ends_at")  # sınav kaydıysa bitiş de onunla birlikte kayar; ayrıca anılmaz
        fields = [f for f in _TRACKED_ITEM_FIELDS if f not in skip and current[f] != old[f]]
        if fields:
            # Gövde ve adres büyük/gürültülü olabilir: yalnızca adı tutulur.
            valued = [f for f in fields if f in _VALUED_ITEM_FIELDS]
            self.record_change(now, **common, kind="updated",
                               old={f: old[f] for f in valued},
                               new={"fields": fields, **{f: current[f] for f in valued}})

    def item_first_seen(self, item_id: int) -> tuple[str | None, bool]:
        """(first_seen, baseline) — kayıt yoksa (None, True)."""
        row = self.conn.execute("SELECT first_seen, baseline FROM items WHERE id = ?", (item_id,)).fetchone()
        return (row["first_seen"], bool(row["baseline"])) if row else (None, True)

    # -- dosya içerikleri (0013) ---------------------------------------------

    def file_text_fingerprints(self, item_ids: Iterable[int]) -> dict[int, tuple[str, str, str | None]]:
        """item_id → (parmak izi, durum, yöntem)."""
        ids = list(item_ids)
        out: dict[int, tuple[str, str, str | None]] = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            rows = self.conn.execute(
                f"SELECT item_id, fingerprint, status, method FROM file_texts "
                f"WHERE item_id IN ({','.join('?' * len(chunk))})", chunk)
            out.update({int(r["item_id"]): (str(r["fingerprint"]), str(r["status"]), r["method"]) for r in rows})
        return out

    def set_file_text(self, item_id: int, fingerprint: str, status: str, text: str | None, now: str,
                      method: str | None = None) -> None:
        self.conn.execute(
            """INSERT INTO file_texts(item_id, fingerprint, status, text, folded, extracted_at, method)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(item_id) DO UPDATE SET fingerprint = excluded.fingerprint,
                   status = excluded.status, text = excluded.text, folded = excluded.folded,
                   extracted_at = excluded.extracted_at, method = excluded.method""",
            (item_id, fingerprint, status, text, fold(text) if text else None, now, method))

    def mention_lines(self, item_id: int) -> set[str]:
        rows = self.conn.execute(
            "SELECT new FROM changes WHERE entity = 'item' AND entity_id = ? AND kind = 'mentions_me'",
            (item_id,))
        out: set[str] = set()
        for r in rows:
            try:
                line = json.loads(r["new"] or "{}").get("line")
            except ValueError:
                continue
            if line:
                out.add(str(line))
        return out

    def mark_removed(self, source: str, now: str, *, kind: str, course_id: int | None = None,
                     external_prefix: str | None = None, seen: Iterable[str] = ()) -> int:
        """Bir çağrının sahip olduğu kapsamda, yanıtta olmayan kayıtları silinmiş işaretler.

        Kapsam: source + kind (+ course_id) (+ external_id öneki). Çağıran yalnızca
        kapsamı getiren çağrı başarılıysa bunu çağırır.
        """
        sql = ["SELECT id, external_id FROM items WHERE source = ? AND kind = ? AND removed_at IS NULL"]
        args: list[object] = [source, kind]
        if course_id is not None:
            sql.append("AND course_id = ?")
            args.append(course_id)
        if external_prefix is not None:
            sql.append("AND substr(external_id, 1, ?) = ?")
            args.extend([len(external_prefix), external_prefix])
        sql[0] = sql[0].replace("SELECT id, external_id", "SELECT id, external_id, course_id, due_at")
        seen_set = set(seen)
        gone = [r for r in self.conn.execute(" ".join(sql), args) if r["external_id"] not in seen_set]
        self._remove_items(source, gone, now)
        return len(gone)

    def mark_removed_outside_courses(self, source: str, now: str, course_ids: Iterable[int]) -> int:
        """Ders listesinden düşen derslerin (ör. bırakılan ders) aktif kayıtlarını işaretler."""
        ids = list(course_ids)
        placeholders = ",".join("?" * len(ids)) or "NULL"
        gone = list(self.conn.execute(
            f"""SELECT id, course_id, due_at FROM items
                WHERE source = ? AND removed_at IS NULL AND course_id IS NOT NULL
                  AND course_id NOT IN ({placeholders})""",
            (source, *ids),
        ))
        self._remove_items(source, gone, now)
        return len(gone)

    def _remove_items(self, source: str, rows: list[sqlite3.Row], now: str) -> None:
        self.conn.executemany("UPDATE items SET removed_at = ? WHERE id = ?", [(now, r["id"]) for r in rows])
        for r in rows:
            self.record_change(now, source=source, entity="item", entity_id=int(r["id"]),
                               course_id=r["course_id"], kind="removed",
                               old={"due_at": r["due_at"]} if r["due_at"] else None)

    def announcement_forum_ids(self, source: str, course_id: int) -> set[int]:
        """Dersin aktif duyurularının forum kimlikleri ('forum:<fid>:discussion:<did>')."""
        rows = self.conn.execute(
            """SELECT external_id FROM items WHERE source = ? AND course_id = ? AND kind = 'announcement'
                   AND removed_at IS NULL""",
            (source, course_id),
        )
        out: set[int] = set()
        for r in rows:
            parts = r["external_id"].split(":")
            if len(parts) >= 2 and parts[0] == "forum" and parts[1].isdigit():
                out.add(int(parts[1]))
        return out

    def active_counts_by_course(self, source: str, labels: dict[int, str]) -> dict[str, dict[str, int]]:
        """Ders etiketi → (tür ya da module) → aktif kayıt sayısı. İçerik döndürmez."""
        out: dict[str, dict[str, int]] = {}
        rows = self.conn.execute(
            """SELECT course_id, kind, module, COUNT(*) AS n FROM items
               WHERE source = ? AND removed_at IS NULL GROUP BY course_id, kind, module""",
            (source,),
        )
        for r in rows:
            label = labels.get(r["course_id"], f"course {r['course_id']}")
            key = r["kind"] if r["kind"] != "resource" else f"resource/{r['module']}"
            out.setdefault(label, {})[key] = int(r["n"])
        return out

    # -- notlar ----------------------------------------------------------------

    def course_has_grades(self, source: str, course_id: int) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM grades WHERE source = ? AND course_id = ? LIMIT 1", (source, course_id)
        ).fetchone() is not None

    def upsert_grade(self, rec: GradeRecord, now: str, *, baseline: bool, record_event: bool = True) -> str:
        """Not kalemini ekler ya da günceller.

        Dönüş: 'new' (yeni kalem, not yok ya da baseline), 'posted' (not göründü),
        'updated' (not ya da başka alan değişti), 'unchanged', 'restored'.

        `grade_seen_at` notun öğrenciye görünür olduğu andır: baseline'da kaynağın
        notlama zamanı (graded_at), sonrasında notun ilk görüldüğü ya da değiştiği
        sync anı. Not kaybolursa (gizlendi) NULL olur. `record_event=False`: kayıt güncellenir ama değişiklik
        olayı yazılmaz (ör. Moodle'daki aynı notun SAIS kopyası).
        """
        quiet = baseline or not record_event   # değişiklik olayı yazılmayacak
        new_hash = _grade_hash(rec)
        old = self.conn.execute(
            """SELECT id, grade_raw, grade_text, grade_seen_at, content_hash, removed_at
               FROM grades WHERE source = ? AND external_id = ?""",
            (rec.source, rec.external_id),
        ).fetchone()
        cols = (rec.course_id, rec.title, rec.item_type, rec.module, rec.grade_raw, rec.grade_text,
                rec.range_text, rec.percentage_text, rec.weight_text, rec.feedback, int(rec.hidden),
                rec.graded_at)

        if old is None:
            seen_at = (rec.graded_at if baseline else now) if rec.has_grade else None
            cur = self.conn.execute(
                """INSERT INTO grades(course_id, title, item_type, module, grade_raw, grade_text,
                       range_text, percentage_text, weight_text, feedback, hidden, graded_at,
                       source, external_id, grade_seen_at, baseline, content_hash, first_seen, last_seen)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (*cols, rec.source, rec.external_id, seen_at, int(baseline), new_hash, now, now),
            )
            if rec.has_grade and not baseline:
                if not quiet:
                    self._grade_change(rec, int(cur.lastrowid), now, "grade_posted")
                return "posted"
            return "new"

        old_had = old["grade_raw"] is not None or (old["grade_text"] or "-").strip() not in ("", "-")
        grade_changed = (old["grade_raw"], old["grade_text"]) != (rec.grade_raw, rec.grade_text)
        if not rec.has_grade:
            seen_at = None
        elif not old_had or grade_changed:
            seen_at = now
        else:
            seen_at = old["grade_seen_at"]
        self.conn.execute(
            """UPDATE grades SET course_id = ?, title = ?, item_type = ?, module = ?, grade_raw = ?,
                   grade_text = ?, range_text = ?, percentage_text = ?, weight_text = ?, feedback = ?,
                   hidden = ?, graded_at = ?, grade_seen_at = ?, content_hash = ?, last_seen = ?,
                   removed_at = NULL
               WHERE id = ?""",
            (*cols, seen_at, new_hash, now, old["id"]),
        )
        if old["removed_at"] is not None:
            return "restored"
        if rec.has_grade and not old_had:
            if not quiet:
                self._grade_change(rec, int(old["id"]), now, "grade_posted")
            return "posted"
        if rec.has_grade and grade_changed and not quiet:
            self._grade_change(rec, int(old["id"]), now, "grade_changed",
                               old={"grade": old["grade_text"], "grade_raw": old["grade_raw"]})
        return "unchanged" if new_hash == old["content_hash"] else "updated"

    def _grade_change(self, rec: GradeRecord, grade_id: int, now: str, kind: str,
                      old: dict | None = None) -> None:
        self.record_change(now, source=rec.source, entity="grade", entity_id=grade_id,
                           course_id=rec.course_id, kind=kind, old=old,
                           new={"grade": rec.grade_text, "grade_raw": rec.grade_raw})

    def mark_grades_removed(self, source: str, now: str, *, course_id: int, seen: Iterable[str]) -> int:
        seen_set = set(seen)
        rows = self.conn.execute(
            "SELECT id, external_id FROM grades WHERE source = ? AND course_id = ? AND removed_at IS NULL",
            (source, course_id),
        )
        gone = [r["id"] for r in rows if r["external_id"] not in seen_set]
        self.conn.executemany("UPDATE grades SET removed_at = ? WHERE id = ?", [(now, i) for i in gone])
        return len(gone)

    def mark_grades_removed_outside_courses(self, source: str, now: str, course_ids: Iterable[int]) -> int:
        ids = list(course_ids)
        placeholders = ",".join("?" * len(ids)) or "NULL"
        cur = self.conn.execute(
            f"""UPDATE grades SET removed_at = ?
                WHERE source = ? AND removed_at IS NULL AND course_id NOT IN ({placeholders})""",
            (now, source, *ids),
        )
        return cur.rowcount

    # -- SAIS: devamsızlık, program, ders ayrıntıları ----------------------------

    def upsert_attendance(self, rec: AttendanceRecord, now: str, *, baseline: bool) -> str:
        """'new' | 'updated' | 'unchanged' | 'restored'. Baseline değilse kaçırılan saat
        arttığında (yeni satır ya da düşen katılım) `absence_added` yazar."""
        new_hash = _attendance_hash(rec)
        old = self.conn.execute(
            """SELECT id, attended, hours, content_hash, removed_at FROM attendance
               WHERE source = ? AND external_id = ?""", (rec.source, rec.external_id)).fetchone()
        change = {"title": rec.title, "date": rec.date, "attended": rec.attended, "hours": rec.hours}
        if old is None:
            cur = self.conn.execute(
                """INSERT INTO attendance(source, external_id, course_id, title, date, attended, hours,
                       content_hash, baseline, first_seen, last_seen)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (rec.source, rec.external_id, rec.course_id, rec.title, rec.date, rec.attended, rec.hours,
                 new_hash, int(baseline), now, now))
            if not baseline and rec.missed > 0:
                self.record_change(now, source=rec.source, entity="attendance", entity_id=int(cur.lastrowid),
                                   course_id=rec.course_id, kind="absence_added", new=change)
            return "new"
        self.conn.execute(
            """UPDATE attendance SET course_id = ?, title = ?, date = ?, attended = ?, hours = ?,
                   content_hash = ?, last_seen = ?, removed_at = NULL WHERE id = ?""",
            (rec.course_id, rec.title, rec.date, rec.attended, rec.hours, new_hash, now, old["id"]))
        if old["removed_at"] is not None:
            return "restored"
        if new_hash == old["content_hash"]:
            return "unchanged"
        old_missed = AttendanceRecord(rec.source, "", 0, "", "", old["attended"], old["hours"]).missed
        if not baseline and rec.missed > old_missed:
            self.record_change(now, source=rec.source, entity="attendance", entity_id=int(old["id"]),
                               course_id=rec.course_id, kind="absence_added",
                               old={"attended": old["attended"], "hours": old["hours"]}, new=change)
        return "updated"

    def mark_attendance_removed(self, source: str, now: str, *, course_id: int, seen: Iterable[str]) -> int:
        seen_set = set(seen)
        rows = self.conn.execute(
            "SELECT id, external_id FROM attendance WHERE source = ? AND course_id = ? AND removed_at IS NULL",
            (source, course_id))
        gone = [r["id"] for r in rows if r["external_id"] not in seen_set]
        self.conn.executemany("UPDATE attendance SET removed_at = ? WHERE id = ?", [(now, i) for i in gone])
        return len(gone)

    def course_has_attendance(self, source: str, course_id: int) -> bool:
        return self.conn.execute("SELECT 1 FROM attendance WHERE source = ? AND course_id = ? LIMIT 1",
                                 (source, course_id)).fetchone() is not None

    def set_attendance_summary(self, source: str, course_id: int, ratio_text: str | None,
                               ratio: float | None, now: str) -> None:
        self.conn.execute(
            """INSERT INTO attendance_summary(course_id, source, ratio_text, ratio, fetched_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(course_id, source) DO UPDATE SET ratio_text = excluded.ratio_text,
                   ratio = excluded.ratio, fetched_at = excluded.fetched_at""",
            (course_id, source, ratio_text, ratio, now))

    def replace_schedule(self, source: str, slots: Iterable[ScheduleSlot]) -> int:
        self.conn.execute("DELETE FROM schedule WHERE source = ?", (source,))
        rows = [(source, s.course_id, s.weekday, s.start, s.end, s.room, s.kind, int(s.spare), s.section)
                for s in slots]
        self.conn.executemany(
            """INSERT INTO schedule(source, course_id, weekday, start, "end", room, kind, spare, section)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""", rows)
        return len(rows)

    def set_course_details(self, course_id: int, *, name: str | None = None,
                           section: str | None = None) -> None:
        """SAIS dersin kanonik adı ve şubesinin kaynağıdır (mimari §4.2)."""
        if name:
            self.conn.execute("UPDATE courses SET name = ? WHERE id = ?", (name, course_id))
        if section:
            self.conn.execute("UPDATE courses SET section = ? WHERE id = ?", (section, course_id))

    # -- SAIS: akademik durum ------------------------------------------------------

    def set_academic_status(self, source: str, now: str, *, cgpa_text: str | None, cgpa: float | None,
                            standing: str | None, class_year: str | None, curriculum_semester: int | None,
                            registration_semester: int | None) -> None:
        self.conn.execute(
            """INSERT INTO academic_status(source, cgpa_text, cgpa, standing, class_year, curriculum_semester,
                   registration_semester, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(source) DO UPDATE SET cgpa_text = excluded.cgpa_text, cgpa = excluded.cgpa,
                   standing = excluded.standing, class_year = excluded.class_year,
                   curriculum_semester = excluded.curriculum_semester,
                   registration_semester = excluded.registration_semester, fetched_at = excluded.fetched_at""",
            (source, cgpa_text, cgpa, standing, class_year, curriculum_semester, registration_semester, now))

    def has_semester_records(self, source: str) -> bool:
        return self.conn.execute("SELECT 1 FROM semester_records WHERE source = ? LIMIT 1",
                                 (source,)).fetchone() is not None

    def upsert_semester(self, source: str, now: str, *, semester: str, order: int, gpa_text: str | None,
                        gpa: float | None, cumgpa_text: str | None, cumgpa: float | None, standing: str | None,
                        credits: float | None, points: float | None, total_credits: float | None,
                        total_points: float | None, baseline: bool) -> str:
        """'new' | 'updated' | 'unchanged'. Dönem GPA'sı ilk kez göründüğünde (baseline değilse)
        `gpa_posted` yazar."""
        cols = (order, gpa_text, gpa, cumgpa_text, cumgpa, standing, credits, points, total_credits, total_points)
        old = self.conn.execute(
            """SELECT id, ord, gpa_text, gpa, cumgpa_text, cumgpa, standing, credits, points, total_credits,
                      total_points FROM semester_records WHERE source = ? AND semester = ?""",
            (source, semester)).fetchone()
        change = {"semester": semester, "gpa": gpa_text, "cumgpa": cumgpa_text, "standing": standing}
        if old is None:
            cur = self.conn.execute(
                """INSERT INTO semester_records(ord, gpa_text, gpa, cumgpa_text, cumgpa, standing, credits, points,
                       total_credits, total_points, source, semester, first_seen, last_seen)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", (*cols, source, semester, now, now))
            if gpa_text and not baseline:
                self.record_change(now, source=source, entity="semester", entity_id=int(cur.lastrowid),
                                   course_id=None, kind="gpa_posted", new=change)
            return "new"
        self.conn.execute(
            """UPDATE semester_records SET ord = ?, gpa_text = ?, gpa = ?, cumgpa_text = ?, cumgpa = ?, standing = ?,
                   credits = ?, points = ?, total_credits = ?, total_points = ?, last_seen = ? WHERE id = ?""",
            (*cols, now, old["id"]))
        if tuple(old)[1:] == cols:
            return "unchanged"
        if gpa_text and gpa_text != old["gpa_text"] and not baseline:
            self.record_change(now, source=source, entity="semester", entity_id=int(old["id"]), course_id=None,
                               kind="gpa_posted", old={"gpa": old["gpa_text"], "cumgpa": old["cumgpa_text"]},
                               new=change)
        return "updated"

    def has_letter_grades(self, source: str) -> bool:
        return self.conn.execute("SELECT 1 FROM letter_grades WHERE source = ? LIMIT 1",
                                 (source,)).fetchone() is not None

    def upsert_letter(self, source: str, now: str, *, semester: str, code: str, name: str,
                      course_id: int | None, letter: str | None, credits: float | None, points: float | None,
                      repeating: str | None, baseline: bool) -> str:
        """'new' | 'updated' | 'unchanged' | 'restored'. Harf notu ilk kez göründüğünde ya da
        değiştiğinde (baseline değilse) `letter_posted` yazar."""
        ext = f"{semester}:{code}"
        old = self.conn.execute(
            """SELECT id, name, letter, credits, points, repeating, course_id, removed_at FROM letter_grades
               WHERE source = ? AND external_id = ?""", (source, ext)).fetchone()
        change = {"semester": semester, "code": code, "letter": letter, "credits": credits}
        if old is None:
            cur = self.conn.execute(
                """INSERT INTO letter_grades(source, external_id, semester, course_id, code, name, letter, credits,
                       points, repeating, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (source, ext, semester, course_id, code, name, letter, credits, points, repeating, now, now))
            if letter and not baseline:
                self.record_change(now, source=source, entity="letter", entity_id=int(cur.lastrowid),
                                   course_id=course_id, kind="letter_posted", new=change)
            return "new"
        self.conn.execute(
            """UPDATE letter_grades SET name = ?, letter = ?, credits = ?, points = ?, repeating = ?,
                   course_id = COALESCE(?, course_id), last_seen = ?, removed_at = NULL WHERE id = ?""",
            (name, letter, credits, points, repeating, course_id, now, old["id"]))
        if old["removed_at"] is not None:
            return "restored"
        if (old["name"], old["letter"], old["credits"], old["points"], old["repeating"]) == \
                (name, letter, credits, points, repeating):
            return "unchanged"
        if letter and letter != old["letter"] and not baseline:
            self.record_change(now, source=source, entity="letter", entity_id=int(old["id"]),
                               course_id=course_id or old["course_id"], kind="letter_posted",
                               old={"letter": old["letter"]}, new=change)
        return "updated"

    def mark_letters_removed(self, source: str, now: str, seen: Iterable[str]) -> int:
        seen_set = set(seen)
        rows = self.conn.execute("SELECT id, external_id FROM letter_grades WHERE source = ? AND removed_at IS NULL",
                                 (source,))
        gone = [r["id"] for r in rows if r["external_id"] not in seen_set]
        self.conn.executemany("UPDATE letter_grades SET removed_at = ? WHERE id = ?", [(now, i) for i in gone])
        return len(gone)

    # -- SAIS: sayfa haritası (0007) ----------------------------------------------

    def set_course_offering(self, course_id: int, *, section: str | None, instructor: str | None,
                            semester: str | None, credits: float | None, ects: float | None,
                            course_type: str | None, withdrawn: bool) -> None:
        """Dönemin ders listesinden (courses.php) gelen alanlar; SAIS bu alanların kaynağıdır."""
        self.conn.execute(
            """UPDATE courses SET section = COALESCE(?, section), instructor = ?, semester = ?, credits = ?,
                   ects = ?, course_type = ?, withdrawn = ? WHERE id = ?""",
            (section, instructor, semester, credits, ects, course_type, int(withdrawn), course_id))

    def page_fetched_at(self, source: str, page: str) -> str | None:
        row = self.conn.execute("SELECT fetched_at FROM page_fetches WHERE source = ? AND page = ?",
                                (source, page)).fetchone()
        return row["fetched_at"] if row else None

    def mark_page_fetched(self, source: str, page: str, now: str) -> None:
        self.conn.execute(
            """INSERT INTO page_fetches(source, page, fetched_at) VALUES (?, ?, ?)
               ON CONFLICT(source, page) DO UPDATE SET fetched_at = excluded.fetched_at""", (source, page, now))

    _PROFILE_COLUMNS = frozenset({
        "advisor_name", "advisor_email", "nominal_credit_load", "course_load_min", "course_load_max", "cohort",
        "agpa", "rank", "rank_of", "scholarship", "withdraw_limit", "withdraw_used", "withdraw_remaining",
        "withdraw_start", "withdraw_deadline", "curriculum_program", "curriculum_counts"})

    def set_academic_profile(self, source: str, **fields: object) -> None:
        """Yalnızca verilen sütunları yazar (bilgi kartı, çekilme ve müfredat ayrı sayfalardan gelir)."""
        unknown = set(fields) - self._PROFILE_COLUMNS
        if unknown or not fields:
            raise ValueError(f"academic_profile: bilinmeyen sütun {sorted(unknown)}")
        cols = sorted(fields)
        values = [json.dumps(v, ensure_ascii=False) if isinstance(v, dict) else v for v in (fields[c] for c in cols)]
        self.conn.execute(
            f"""INSERT INTO academic_profile(source, {", ".join(cols)}) VALUES (?, {", ".join("?" * len(cols))})
                ON CONFLICT(source) DO UPDATE SET {", ".join(f"{c} = excluded.{c}" for c in cols)}""",
            (source, *values))

    def replace_curriculum(self, source: str, items: Iterable[dict[str, object]],
                           elective_sets: Iterable[tuple[str, int | None, str | None]]) -> int:
        """Müfredat satırları ve seçmeli setleri baştan yazılır. `items` sözlük anahtarları sütun adlarıdır."""
        self.conn.execute("DELETE FROM curriculum_items WHERE source = ?", (source,))
        self.conn.execute("DELETE FROM elective_sets WHERE source = ?", (source,))
        rows = [(source, i, it["year"], it["term"], it["code"], it["name"], it["status"], it["grade"],
                 it["credits"], it["semester"], it["taken_instead"], json.dumps(it["attempts"], ensure_ascii=False))
                for i, it in enumerate(items)]
        self.conn.executemany(
            """INSERT INTO curriculum_items(source, ord, year, term, code, name, status, grade, credits, semester,
                   taken_instead, attempts) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", rows)
        self.conn.executemany(
            "INSERT OR REPLACE INTO elective_sets(source, name, required, set_code) VALUES (?, ?, ?, ?)",
            [(source, *s) for s in elective_sets])
        return len(rows)

    def course_credit_keys(self, source: str, retry_before: str) -> set[str]:
        """Yeniden okunmayacak anahtarlar: kredisi bulunanlar ve `retry_before`'dan sonra bulunamayanlar."""
        return {r[0] for r in self.conn.execute(
            "SELECT key FROM course_credits WHERE source = ? AND (credits IS NOT NULL OR fetched_at > ?)",
            (source, retry_before))}

    def set_course_credit(self, source: str, key: str, credits: float | None, *, uniform: bool, origin: str,
                          now: str) -> None:
        self.conn.execute(
            """INSERT OR REPLACE INTO course_credits(source, key, credits, uniform, origin, fetched_at)
               VALUES (?, ?, ?, ?, ?, ?)""", (source, key, credits, int(uniform), origin, now))

    def syllabus_semester(self, course_id: int) -> str | None:
        row = self.conn.execute("SELECT semester FROM syllabi WHERE course_id = ?", (course_id,)).fetchone()
        return row["semester"] if row else None

    def replace_syllabus(self, source: str, course_id: int, now: str, *, semester: str | None,
                         section: int | None, coordinator: str | None, instructors: list[str],
                         prerequisites: str | None, final_requirement: str | None, weekly: list[str],
                         assessments: Iterable[tuple[str, str, int | None, float | None]]) -> int:
        self.conn.execute(
            """INSERT OR REPLACE INTO syllabi(course_id, source, semester, section, coordinator, instructors,
                   prerequisites, final_requirement, weekly, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (course_id, source, semester, section, coordinator, json.dumps(instructors, ensure_ascii=False),
             prerequisites, final_requirement, json.dumps(weekly, ensure_ascii=False), now))
        self.conn.execute("DELETE FROM assessment_weights WHERE course_id = ?", (course_id,))
        rows = [(course_id, i, *a) for i, a in enumerate(assessments)]
        self.conn.executemany(
            "INSERT INTO assessment_weights(course_id, ord, type, label, count, weight) VALUES (?, ?, ?, ?, ?, ?)",
            rows)
        return len(rows)

    # -- ders kadrosu ve gruplar -------------------------------------------------

    def replace_course_people(self, source: str, course_id: int, now: str, *,
                              role_counts: dict[str, int], staff: Iterable[StaffRow],
                              instructor: str | None) -> None:
        """Dersin kadro + rol sayılarını tümüyle değiştirir. Öğrenci adı almaz."""
        self.conn.execute("DELETE FROM course_staff WHERE source = ? AND course_id = ?", (source, course_id))
        self.conn.execute("DELETE FROM course_role_counts WHERE source = ? AND course_id = ?",
                          (source, course_id))
        self.conn.executemany(
            "INSERT INTO course_staff(course_id, source, fullname, role, role_name) VALUES (?, ?, ?, ?, ?)",
            [(course_id, source, s.fullname, s.role, s.role_name) for s in staff],
        )
        self.conn.executemany(
            "INSERT INTO course_role_counts(course_id, source, role, count) VALUES (?, ?, ?, ?)",
            [(course_id, source, role, int(n)) for role, n in role_counts.items()],
        )
        self.conn.execute("UPDATE courses SET instructor = ? WHERE id = ?", (instructor, course_id))
        self.conn.execute(
            """INSERT INTO course_people_meta(course_id, source, fetched_at) VALUES (?, ?, ?)
               ON CONFLICT(course_id, source) DO UPDATE SET fetched_at = excluded.fetched_at""",
            (course_id, source, now),
        )

    def replace_course_groups(self, source: str, course_id: int, names: Iterable[str]) -> None:
        self.conn.execute("DELETE FROM course_groups WHERE source = ? AND course_id = ?", (source, course_id))
        self.conn.executemany(
            "INSERT INTO course_groups(course_id, source, name) VALUES (?, ?, ?)",
            [(course_id, source, n) for n in sorted(set(names))],
        )

    # -- katılımcılar (roster) -------------------------------------------------------

    def _upsert_person(self, source: str, rec: PersonRecord, now: str) -> int:
        cols = ", ".join(_PERSON_COLUMNS)
        marks = ", ".join("?" * len(_PERSON_COLUMNS))
        sets = ", ".join(f"{c} = excluded.{c}" for c in _PERSON_COLUMNS)
        row = self.conn.execute(
            f"""INSERT INTO people(source, external_id, {cols}, fetched_at) VALUES (?, ?, {marks}, ?)
                ON CONFLICT(source, external_id) DO UPDATE SET {sets}, fetched_at = excluded.fetched_at
                RETURNING id""",
            (source, rec.external_id, *_person_values(rec), now),
        ).fetchone()
        person_id = int(row["id"])
        self.conn.execute("DELETE FROM person_courses WHERE person_id = ?", (person_id,))
        self.conn.executemany(
            "INSERT OR IGNORE INTO person_courses(person_id, external_id, shortname, fullname) VALUES (?, ?, ?, ?)",
            [(person_id, ext, short, full) for ext, short, full in rec.courses],
        )
        return person_id

    def replace_course_members(self, source: str, course_id: int, now: str,
                               members: Iterable[MemberRecord]) -> int:
        """Dersin katılımcı listesini tümüyle değiştirir; hiçbir derste kalmayan kişiyi siler."""
        self.conn.execute(
            """DELETE FROM course_members WHERE course_id = ?
               AND person_id IN (SELECT id FROM people WHERE source = ?)""", (course_id, source))
        n = 0
        for m in members:
            pid = self._upsert_person(source, m.person, now)
            self.conn.execute(
                """INSERT OR REPLACE INTO course_members(course_id, person_id, kind, roles, role_names, groups,
                                                        lastcourseaccess) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (course_id, pid, m.kind, ",".join(r for r, _ in m.roles), ",".join(n for _, n in m.roles),
                 json.dumps(list(m.groups), ensure_ascii=False), m.lastcourseaccess),
            )
            n += 1
        self.conn.execute(
            """DELETE FROM people WHERE source = ?
               AND id NOT IN (SELECT DISTINCT person_id FROM course_members)""", (source,))
        return n

    def update_person_profile(self, person_id: int, rec: PersonRecord, live: LiveProfile, now: str) -> None:
        """Tek kişi tazelemesi: roster alanları + yalnızca profilde gelenler."""
        row = self.conn.execute("SELECT source, external_id FROM people WHERE id = ?", (person_id,)).fetchone()
        if row is None or row["external_id"] != rec.external_id:
            raise ValueError("kişi kaydı ile profil eşleşmiyor")
        self._upsert_person(row["source"], rec, now)
        self.conn.execute(
            """UPDATE people SET timezone = ?, suspended = ?, online = ?, profile_url = ?,
                                 profile_fetched_at = ? WHERE id = ?""",
            (live.timezone, None if live.suspended is None else int(live.suspended),
             None if live.online is None else int(live.online), live.profile_url, now, person_id),
        )

    def course_has_members(self, course_id: int) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM course_members WHERE course_id = ? LIMIT 1", (course_id,)).fetchone() is not None

    def people_fetched_at(self, source: str, course_id: int) -> str | None:
        row = self.conn.execute(
            "SELECT fetched_at FROM course_people_meta WHERE source = ? AND course_id = ?",
            (source, course_id),
        ).fetchone()
        return row["fetched_at"] if row else None

    # -- sync çalıştırmaları -------------------------------------------------

    def has_successful_run(self, source: str) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM sync_runs WHERE source = ? AND ok = 1 LIMIT 1", (source,)
        ).fetchone() is not None

    def course_has_items(self, source: str, course_id: int) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM items WHERE source = ? AND course_id = ? LIMIT 1", (source, course_id)
        ).fetchone() is not None

    def start_run(self, source: str, now: str, *, baseline: bool) -> int:
        cur = self.conn.execute(
            "INSERT INTO sync_runs(source, started_at, baseline) VALUES (?, ?, ?)",
            (source, now, int(baseline)),
        )
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, now: str, *, ok: bool, errors: list[str],
                   counts: dict[str, object], requests: int) -> None:
        self.conn.execute(
            """UPDATE sync_runs SET finished_at = ?, ok = ?, error = ?, counts = ?, requests = ?
               WHERE id = ?""",
            (now, int(ok), ", ".join(errors) or None, json.dumps(counts, ensure_ascii=False),
             requests, run_id),
        )

    def last_run(self, source: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM sync_runs WHERE source = ? ORDER BY id DESC LIMIT 1", (source,)
        ).fetchone()

    # -- mail (M3) -----------------------------------------------------------

    def upsert_mail(self, rec: object, course_id: int | None, now: str) -> bool:
        """`rec`: connectors.mail.MailRecord. Yeni satırsa True.

        Aynı (klasör, UIDVALIDITY, UID) ya da aynı Message-ID zaten varsa yalnızca `last_seen` ve IMAP
        kimliği güncellenir (UIDVALIDITY değişince kopya oluşmaz); içerik ve ders tahmini korunur.
        """
        r: Any = rec
        row = self.conn.execute(
            "SELECT id FROM mails WHERE folder = ? AND uidvalidity = ? AND uid = ?",
            (r.folder, r.uidvalidity, r.uid)).fetchone()
        if row is None and r.message_id:
            row = self.conn.execute(
                "SELECT id FROM mails WHERE message_id = ? AND folder = ? ORDER BY id LIMIT 1",
                (r.message_id, r.folder)).fetchone()
        if row is not None:
            self.conn.execute(
                "UPDATE mails SET uidvalidity = ?, uid = ?, last_seen = ? WHERE id = ?",
                (r.uidvalidity, r.uid, now, row["id"]))
            return False
        self.conn.execute(
            """INSERT INTO mails(folder, uidvalidity, uid, message_id, from_addr, to_addr, cc_addr, subject,
                   date, body_text, body_truncated, attachments, course_id, first_seen, last_seen,
                   list_id, list_unsubscribe)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (r.folder, r.uidvalidity, r.uid, r.message_id, r.from_addr, r.to_addr, r.cc_addr, r.subject,
             r.date, r.body_text, int(r.body_truncated),
             json.dumps(r.attachments, ensure_ascii=False) if r.attachments else None,
             course_id, now, now, getattr(r, "list_id", None), getattr(r, "list_unsubscribe", None)))
        return True
