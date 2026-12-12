"""Okuma sorguları (yalnızca SELECT): agent tool'ları ve ileride `week` buradan okur.

Yazma tarafı `repo.py`. Zamanlar UTC ISO-8601 metin olarak karşılaştırılır
(hepsi aynı 'YYYY-MM-DDTHH:MM:SSZ' biçiminde olduğu için sıralama doğrudur).
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from odtu_asistan.text import fold

UPCOMING_KINDS = ("assignment", "quiz", "exam")
UPDATES_LIMIT = 50
CHILDREN_LIMIT = 50
PEOPLE_LIMIT = 50
SEARCH_LIMIT = 30
KIND_ORDER = {"kadro": 0, "tanınmayan": 1, "öğrenci": 2}

_NORM_RE = re.compile(r"[\s\-_./]+")


def _norm(text: str) -> str:
    return _NORM_RE.sub("", text.casefold())


@dataclass(frozen=True)
class CourseRef:
    id: int
    code: str | None
    name: str

    @property
    def label(self) -> str:
        return self.code or self.name


class CourseLookupError(Exception):
    """'not_found' ya da 'ambiguous'. `candidates` modele gösterilecek ders etiketleri."""

    def __init__(self, code: str, query: str, candidates: list[str]) -> None:
        super().__init__(code)
        self.code = code
        self.query = query
        self.candidates = candidates


def all_courses(conn: sqlite3.Connection) -> list[CourseRef]:
    rows = conn.execute("SELECT id, code, name FROM courses ORDER BY code, name")
    return [CourseRef(int(r["id"]), r["code"], r["name"]) for r in rows]


def resolve_course(conn: sqlite3.Connection, text: str) -> CourseRef:
    """'ctis365', 'CTIS 365', 'ctis-365' ya da ad parçası ('hciv') → tek ders."""
    q = _norm(text)
    courses = all_courses(conn)
    if not q:
        raise CourseLookupError("not_found", text, [c.label for c in courses])

    names: dict[int, list[str]] = {c.id: [c.name] for c in courses}
    for r in conn.execute("SELECT course_id, external_name FROM course_aliases"):
        names.setdefault(int(r["course_id"]), []).append(r["external_name"])

    exact = [c for c in courses if c.code and _norm(c.code) == q]
    if len(exact) == 1:
        return exact[0]
    partial = [c for c in courses
               if (c.code and q in _norm(c.code)) or any(q in _norm(n) for n in names.get(c.id, []))]
    if len(partial) == 1:
        return partial[0]
    if not partial:
        raise CourseLookupError("not_found", text, [c.label for c in courses])
    raise CourseLookupError("ambiguous", text, [c.label for c in partial])


@dataclass(frozen=True)
class Freshness:
    source: str
    last_ok_at: str | None        # son başarılı sync'in bitişi
    last_attempt_at: str | None   # son denemenin bitişi (başarılı ya da değil)
    last_attempt_ok: bool | None


def freshness(conn: sqlite3.Connection, source: str) -> Freshness:
    ok = conn.execute(
        """SELECT finished_at FROM sync_runs WHERE source = ? AND ok = 1
           ORDER BY finished_at DESC LIMIT 1""", (source,)).fetchone()
    last = conn.execute(
        """SELECT finished_at, ok FROM sync_runs WHERE source = ? AND finished_at IS NOT NULL
           ORDER BY finished_at DESC LIMIT 1""", (source,)).fetchone()
    return Freshness(
        source=source,
        last_ok_at=ok["finished_at"] if ok else None,
        last_attempt_at=last["finished_at"] if last else None,
        last_attempt_ok=bool(last["ok"]) if last else None,
    )


_ITEM_COLUMNS = """
    i.id, i.source, i.kind, i.module, i.title, i.due_at, i.opens_at, i.url, i.status, i.submitted_at,
    i.source_created_at, i.first_seen, i.baseline, i.removed_at, i.course_id, i.location, i.ends_at,
    c.code AS course_code, c.name AS course_name, p.title AS parent_title
"""
_ITEM_FROM = """
    FROM items i
    LEFT JOIN courses c ON c.id = i.course_id
    LEFT JOIN items p ON p.id = i.parent_id
"""


def upcoming(conn: sqlite3.Connection, now: str, until: str,
             course_id: int | None = None) -> list[sqlite3.Row]:
    """Son tarihi [now, until] aralığında olan aktif ödev/quiz/sınavlar, tarihe göre."""
    sql = [f"SELECT {_ITEM_COLUMNS} {_ITEM_FROM}",
           f"WHERE i.removed_at IS NULL AND i.kind IN ({','.join('?' * len(UPCOMING_KINDS))})",
           "AND i.due_at IS NOT NULL AND i.due_at >= ? AND i.due_at <= ?"]
    args: list[object] = [*UPCOMING_KINDS, now, until]
    if course_id is not None:
        sql.append("AND i.course_id = ?")
        args.append(course_id)
    sql.append("ORDER BY i.due_at, i.id")
    return list(conn.execute(" ".join(sql), args))


# Eklenme zamanı:
# - baseline olmayan kayıt: ilk görüldüğü an (first_seen). Kaynağın oluşturma
#   zamanı eski olabilir (ör. gizli modül sonradan açıldı) ama öğrenci için yeni.
# - baseline kaydı: ilk sync her şeyi "yeni" gördüğü için first_seen anlamsız;
#   kaynağın oluşturma zamanı (dosya timecreated, duyuru created) kullanılır.
#   O da yoksa eklenme zamanı bilinmez ve kayıt listelenmez.
ADDED_AT_SQL = "(CASE WHEN i.baseline = 0 THEN i.first_seen ELSE i.source_created_at END)"


@dataclass
class Updates:
    rows: list[sqlite3.Row] = field(default_factory=list)
    truncated: bool = False
    # baseline'da olup oluşturma zamanı bilinmediği için listeye giremeyen aktif kayıt sayısı
    unknown_date: int = 0


NOT_ADDED_MODULES = ("section",)   # bölüm başlıkları "eklenen" sayılmaz; içlerine gelen içerik kendisi listelenir


def course_updates(conn: sqlite3.Connection, since: str, now: str,
                   course_id: int | None = None, limit: int = UPDATES_LIMIT,
                   kinds: tuple[str, ...] | None = None,
                   exclude_modules: tuple[str, ...] = NOT_ADDED_MODULES) -> Updates:
    """[since, now] aralığında derse eklenen aktif kayıtlar, en yeni önce. `kinds` ile süzülebilir; bölüm başlıkları
    (module='section') varsayılan olarak hariç (madde 18)."""
    where = ["i.removed_at IS NULL"]
    args: list[object] = []
    if exclude_modules:
        where.append(f"AND COALESCE(i.module, '') NOT IN ({','.join('?' * len(exclude_modules))})")
        args.extend(exclude_modules)
    if course_id is not None:
        where.append("AND i.course_id = ?")
        args.append(course_id)
    if kinds:
        where.append(f"AND i.kind IN ({','.join('?' * len(kinds))})")
        args.extend(kinds)
    cond = " ".join(where)
    rows = list(conn.execute(
        f"""SELECT {_ITEM_COLUMNS}, {ADDED_AT_SQL} AS added_at {_ITEM_FROM}
            WHERE {cond} AND {ADDED_AT_SQL} >= ? AND {ADDED_AT_SQL} <= ?
            ORDER BY added_at DESC, i.id DESC LIMIT ?""",
        (*args, since, now, limit + 1)))
    unknown = conn.execute(
        f"SELECT COUNT(*) {_ITEM_FROM} WHERE {cond} AND {ADDED_AT_SQL} IS NULL", args).fetchone()[0]
    return Updates(rows=rows[:limit], truncated=len(rows) > limit, unknown_date=int(unknown))


@dataclass
class ItemDetail:
    row: sqlite3.Row
    body: str | None
    children: list[sqlite3.Row] = field(default_factory=list)
    children_total: int = 0


def item_detail(conn: sqlite3.Connection, item_id: int) -> ItemDetail | None:
    row = conn.execute(f"SELECT {_ITEM_COLUMNS}, i.body {_ITEM_FROM} WHERE i.id = ?",
                       (item_id,)).fetchone()
    if row is None:
        return None
    children = list(conn.execute(
        """SELECT id, title, source_created_at FROM items
           WHERE parent_id = ? AND removed_at IS NULL ORDER BY title LIMIT ?""",
        (item_id, CHILDREN_LIMIT)))
    total = conn.execute("SELECT COUNT(*) FROM items WHERE parent_id = ? AND removed_at IS NULL",
                         (item_id,)).fetchone()[0]
    return ItemDetail(row=row, body=row["body"], children=children, children_total=int(total))


def course_sources(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Her ders hangi kaynakta (Moodle/SAIS) ve neden (madde 26). Bırakılan (withdrawn) dersler hariç."""
    out: list[dict[str, Any]] = []
    for r in conn.execute(
            """SELECT c.id, c.code, c.name, c.credits,
                      EXISTS(SELECT 1 FROM course_aliases a WHERE a.course_id = c.id AND a.source = 'moodle') AS moodle,
                      EXISTS(SELECT 1 FROM course_aliases a WHERE a.course_id = c.id AND a.source = 'stars')
                        OR EXISTS(SELECT 1 FROM syllabi y WHERE y.course_id = c.id) AS stars,
                      EXISTS(SELECT 1 FROM schedule s WHERE s.course_id = c.id) AS scheduled
               FROM courses c WHERE c.withdrawn = 0 ORDER BY c.code"""):
        reasons = []
        if not r["moodle"]:
            reasons.append("Moodle'da ders sayfası yok (Moodle verisi: ödev, dosya, not gelmez)")
        if r["credits"] == 0:
            reasons.append("0 kredili ders (genelde staj/seminer; programı ve notu olmayabilir)")
        if r["stars"] and not r["scheduled"]:
            reasons.append("SAIS'te haftalık ders saati yok")
        if not r["stars"]:
            reasons.append("SAIS kaydı yok (yalnızca Moodle)")
        out.append({"course": r["code"] or r["name"], "moodle": bool(r["moodle"]), "stars": bool(r["stars"]),
                    "schedule": bool(r["scheduled"]), "credits": r["credits"], "reason": "; ".join(reasons) or None})
    return out


_PREVIEW = 400


def _size_text(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def file_meta(conn: sqlite3.Connection, item_id: int) -> dict[str, Any]:
    """Dosya kaydının (module file/resource) adı, türü, boyutu, klasör yolu ve Moodle açıklaması (madde 24).

    Boyut `file_texts.fingerprint`'ten ("<bayt>:<timemodified>", Moodle'ın verdiği); tür dosya adının
    uzantısından. Tek dosyalı `resource` modüllerinde Moodle dosya adını değil modül adını verir.
    """
    import mimetypes

    row = conn.execute("SELECT id, title, module, body, parent_id FROM items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        return {}
    path: list[str] = []
    desc = row["body"] if row["module"] == "resource" else None
    parent, seen = row["parent_id"], 0
    while parent is not None and seen < 10:
        p = conn.execute("SELECT title, body, parent_id FROM items WHERE id = ?", (parent,)).fetchone()
        if p is None:
            break
        path.insert(0, p["title"])
        desc = desc or p["body"]
        parent, seen = p["parent_id"], seen + 1
    ft = conn.execute("SELECT fingerprint, status, text FROM file_texts WHERE item_id = ?", (item_id,)).fetchone()
    size = None
    if ft is not None:
        head = ft["fingerprint"].split(":", 1)[0]
        size = int(head) if head.isdigit() else None
    name = row["title"]
    ext = name.rsplit(".", 1)[-1].lower() if "." in name[-6:] else None
    out: dict[str, Any] = {
        "untrusted_name": name,
        "type": ext,
        "mimetype": mimetypes.guess_type(name)[0] if ext else None,
        "size_bytes": size,
        "size": _size_text(size) if size is not None else None,
        "untrusted_folder_path": "/".join(path) or None,
        "untrusted_description": (desc or "").strip()[:2000] or None,
        "text_index": ft["status"] if ft is not None else None,
    }
    if ft is not None and ft["text"]:
        out["untrusted_text_preview"] = ft["text"][:_PREVIEW]
    return out


# -- teslim edilmemiş, süresi geçmiş ödevler ----------------------------------------

def overdue_unsubmitted(conn: sqlite3.Connection, since: str, now: str,
                        course_id: int | None = None) -> list[sqlite3.Row]:
    """Son tarihi [since, now) aralığında geçmiş ve teslim edildi görünmeyen aktif ödevler.

    Teslim durumu yalnızca son 14 günün ödevleri için çekildiği için (sync bütçesi)
    `status` NULL olabilir; NULL "teslim edilmedi" değil "bilinmiyor" demektir ve
    çağıran bunu ayrıca göstermelidir.
    """
    sql = [f"SELECT {_ITEM_COLUMNS} {_ITEM_FROM}",
           "WHERE i.removed_at IS NULL AND i.kind = 'assignment'",
           "AND i.due_at IS NOT NULL AND i.due_at >= ? AND i.due_at < ?",
           "AND (i.status IS NULL OR i.status != 'submitted')"]
    args: list[object] = [since, now]
    if course_id is not None:
        sql.append("AND i.course_id = ?")
        args.append(course_id)
    sql.append("ORDER BY i.due_at DESC, i.id")
    return list(conn.execute(" ".join(sql), args))


# -- notlar ---------------------------------------------------------------------------

_GRADE_COLUMNS = """
    g.id, g.source, g.course_id, g.title, g.item_type, g.module, g.grade_raw, g.grade_text, g.range_text,
    g.percentage_text, g.weight_text, g.feedback, g.hidden, g.graded_at, g.grade_seen_at,
    c.code AS course_code, c.name AS course_name
"""
_GRADE_FROM = "FROM grades g LEFT JOIN courses c ON c.id = g.course_id"
RECENT_GRADES_LIMIT = 50


def grades(conn: sqlite3.Connection, course_id: int) -> list[sqlite3.Row]:
    """Dersin aktif not kalemleri; ders toplamı en sonda, diğerleri Moodle sırasıyla (id)."""
    return list(conn.execute(
        f"""SELECT {_GRADE_COLUMNS} {_GRADE_FROM}
            WHERE g.course_id = ? AND g.removed_at IS NULL
            ORDER BY (g.item_type = 'course'), g.id""", (course_id,)))


def recent_grades(conn: sqlite3.Connection, since: str, now: str, course_id: int | None = None,
                  limit: int = RECENT_GRADES_LIMIT) -> list[sqlite3.Row]:
    """[since, now] aralığında görünür hale gelen notlar, en yeni önce. Ders toplamı hariç.

    Moodle'daki aynı notun SAIS kopyası (grade_match ile gölgelenen) listelenmez: aynı not iki kez
    "yeni not" olmasın.
    """
    from odtu_asistan.grade_match import shadowed_ids
    sql = [f"SELECT {_GRADE_COLUMNS} {_GRADE_FROM}",
           "WHERE g.removed_at IS NULL AND g.item_type IS NOT 'course'",
           "AND g.grade_seen_at IS NOT NULL AND g.grade_seen_at >= ? AND g.grade_seen_at <= ?"]
    args: list[object] = [since, now]
    if course_id is not None:
        sql.append("AND g.course_id = ?")
        args.append(course_id)
    sql.append("ORDER BY g.grade_seen_at DESC, g.id DESC")
    rows = list(conn.execute(" ".join(sql), args))
    hidden: set[int] = set()
    for cid in {r["course_id"] for r in rows if r["source"] == "stars" and r["course_id"] is not None}:
        hidden |= set(shadowed_ids(grades(conn, cid)))
    return [r for r in rows if int(r["id"]) not in hidden][:limit]


# -- kadro, sayılar, gruplar -------------------------------------------------------------

@dataclass
class CoursePeople:
    staff: list[sqlite3.Row] = field(default_factory=list)       # fullname, role, role_name
    role_counts: dict[str, int] = field(default_factory=dict)
    groups: list[str] = field(default_factory=list)
    fetched_at: str | None = None


def course_people(conn: sqlite3.Connection, course_id: int) -> CoursePeople:
    staff = list(conn.execute(
        """SELECT fullname, role, role_name FROM course_staff WHERE course_id = ?
           ORDER BY (role != 'editingteacher'), role, fullname""", (course_id,)))
    counts = {r["role"]: int(r["count"]) for r in conn.execute(
        "SELECT role, count FROM course_role_counts WHERE course_id = ? ORDER BY role", (course_id,))}
    groups = [r["name"] for r in conn.execute(
        "SELECT name FROM course_groups WHERE course_id = ? ORDER BY name", (course_id,))]
    meta = conn.execute("SELECT MAX(fetched_at) FROM course_people_meta WHERE course_id = ?",
                        (course_id,)).fetchone()[0]
    return CoursePeople(staff=staff, role_counts=counts, groups=groups, fetched_at=meta)


def active_kind_counts(conn: sqlite3.Connection, course_id: int) -> dict[str, int]:
    """Tür (resource için module) → aktif kayıt sayısı."""
    out: dict[str, int] = {}
    for r in conn.execute(
            """SELECT kind, module, COUNT(*) AS n FROM items
               WHERE course_id = ? AND removed_at IS NULL GROUP BY kind, module""", (course_id,)):
        key = r["kind"] if r["kind"] != "resource" else (r["module"] or "resource")
        out[key] = out.get(key, 0) + int(r["n"])
    return dict(sorted(out.items()))


# -- katılımcılar (Adım 4) -------------------------------------------------------------

@dataclass(frozen=True)
class Membership:
    course_id: int
    course: str           # etiket: kod ya da ad
    kind: str
    roles: list[str]      # görünen adlar
    groups: list[str]     # güvenilmez
    lastcourseaccess: str | None


@dataclass(frozen=True)
class PersonHit:
    id: int
    fullname: str
    email: str | None
    kind: str             # derslerdeki en "yüksek" tür (kadro > tanınmayan > öğrenci)
    memberships: list[Membership]


@dataclass
class PeopleResult:
    hits: list[PersonHit]
    total: int
    truncated: bool


def _memberships(conn: sqlite3.Connection, where: str, args: list[object]) -> dict[int, list[Membership]]:
    out: dict[int, list[Membership]] = {}
    for r in conn.execute(
            f"""SELECT m.person_id, m.course_id, m.kind, m.role_names, m.groups, m.lastcourseaccess,
                       c.code, c.name
                FROM course_members m JOIN courses c ON c.id = m.course_id
                WHERE {where} ORDER BY c.code, c.name""", args):
        out.setdefault(int(r["person_id"]), []).append(Membership(
            course_id=int(r["course_id"]), course=r["code"] or r["name"], kind=r["kind"],
            roles=[x for x in (r["role_names"] or "").split(",") if x],
            groups=list(json.loads(r["groups"] or "[]")), lastcourseaccess=r["lastcourseaccess"]))
    return out


def search_people(conn: sqlite3.Connection, query: str = "", course_id: int | None = None,
                  kind: str | None = None, limit: int = PEOPLE_LIMIT) -> PeopleResult:
    """Ad ya da e-posta parçasıyla kişi arar; her kelime eşleşmeli, Türkçe harf/büyüklük duyarsız.

    `course_id` / `kind` verilirse yalnızca o derste / o türde (kadro, öğrenci) üyeliği olanlar.
    Sıra: kadro önce, sonra ad.
    """
    where, args = ["1"], []
    if course_id is not None:
        where.append("m.course_id = ?")
        args.append(course_id)
    if kind:
        where.append("m.kind = ?")
        args.append(kind)
    cond = " AND ".join(where)
    people = {int(r["id"]): r for r in conn.execute(
        f"""SELECT DISTINCT p.id, p.fullname, p.email FROM people p
            JOIN course_members m ON m.person_id = p.id WHERE {cond}""", args)}
    tokens = fold(query).split()
    matched = [r for r in people.values()
               if all(t in fold(f"{r['fullname']} {r['email'] or ''}") for t in tokens)]
    members = _memberships(conn, "1", []) if matched else {}
    hits = []
    for r in matched:
        ms = members.get(int(r["id"]), [])
        scoped = [m for m in ms if (course_id is None or m.course_id == course_id)] or ms
        best = min((m.kind for m in scoped), key=lambda k: KIND_ORDER.get(k, 9), default="tanınmayan")
        hits.append(PersonHit(int(r["id"]), r["fullname"], r["email"], best, ms))
    hits.sort(key=lambda h: (KIND_ORDER.get(h.kind, 9), fold(h.fullname)))
    return PeopleResult(hits=hits[:limit], total=len(hits), truncated=len(hits) > limit)


@dataclass
class PersonDetail:
    row: sqlite3.Row
    memberships: list[Membership]
    other_courses: list[sqlite3.Row]      # benimle ortak olmayan dersleri (shortname, fullname)
    customfields: list[dict[str, str]]


def person_detail(conn: sqlite3.Connection, person_id: int) -> PersonDetail | None:
    row = conn.execute("SELECT * FROM people WHERE id = ?", (person_id,)).fetchone()
    if row is None:
        return None
    others = list(conn.execute(
        """SELECT pc.external_id, pc.shortname, pc.fullname FROM person_courses pc
           WHERE pc.person_id = ? AND pc.external_id NOT IN
                 (SELECT external_id FROM course_aliases WHERE source = ?)
           ORDER BY pc.shortname""", (person_id, row["source"])))
    return PersonDetail(row=row,
                        memberships=_memberships(conn, "m.person_id = ?", [person_id]).get(person_id, []),
                        other_courses=others,
                        customfields=list(json.loads(row["customfields"] or "[]")))


def roster_fetched_at(conn: sqlite3.Connection) -> str | None:
    return conn.execute("SELECT MAX(fetched_at) FROM course_people_meta").fetchone()[0]


def person_moodle_target(conn: sqlite3.Connection, person_id: int) -> tuple[int, int] | None:
    """Tek kişi tazelemesi için (Moodle userid, ortak bir dersin Moodle id'si)."""
    row = conn.execute(
        """SELECT p.external_id AS uid, a.external_id AS cid FROM people p
           JOIN course_members m ON m.person_id = p.id
           JOIN course_aliases a ON a.course_id = m.course_id AND a.source = p.source
           WHERE p.id = ? ORDER BY a.external_id LIMIT 1""", (person_id,)).fetchone()
    return (int(row["uid"]), int(row["cid"])) if row else None


@dataclass(frozen=True)
class ItemTarget:
    """Bir kaydın Moodle'daki karşılığı: canlı indirme ve teslim bunu kullanır."""

    id: int
    external_id: str
    kind: str
    module: str | None
    title: str
    parent_title: str | None
    course_label: str
    moodle_course_id: int
    removed: bool


def item_moodle_target(conn: sqlite3.Connection, item_id: int) -> ItemTarget | None:
    row = conn.execute(
        """SELECT i.id, i.external_id, i.kind, i.module, i.title, i.removed_at,
                  p.title AS parent_title, c.code, c.name, a.external_id AS mcid
           FROM items i
           JOIN courses c ON c.id = i.course_id
           JOIN course_aliases a ON a.course_id = i.course_id AND a.source = i.source
           LEFT JOIN items p ON p.id = i.parent_id
           WHERE i.id = ? AND i.source = 'moodle'
           ORDER BY a.external_id LIMIT 1""", (item_id,)).fetchone()
    if row is None:
        return None
    return ItemTarget(id=int(row["id"]), external_id=row["external_id"], kind=row["kind"],
                      module=row["module"], title=row["title"], parent_title=row["parent_title"],
                      course_label=row["code"] or row["name"], moodle_course_id=int(row["mcid"]),
                      removed=row["removed_at"] is not None)


# -- lokal arama (Adım 4) --------------------------------------------------------------

@dataclass
class SearchResult:
    rows: list[sqlite3.Row]
    total: int
    truncated: bool
    # rows ile aynı sırada: "title" | "body" | "file" (eşleşmenin en iyi yeri)
    matches: list[str] = field(default_factory=list)


def search_items(conn: sqlite3.Connection, query: str, course_id: int | None = None,
                 limit: int = SEARCH_LIMIT) -> SearchResult:
    """Aktif kayıtlarda (başlık, üst kayıt başlığı, gövde, dosya içeriği) kelime araması; her
    kelime eşleşmeli. Başlıkta eşleşenler önce, sonra açıklamada, sonra yalnız dosya içinde;
    her grupta en yeni önce.
    """
    from odtu_asistan.store import search

    tokens = search.query_tokens(query)
    if not tokens:
        return SearchResult([], 0, False)
    ids = search.BACKEND.candidates(conn, "item", query)
    sql = (f"SELECT {_ITEM_COLUMNS}, i.body, ft.folded AS file_folded {_ITEM_FROM} "
           "LEFT JOIN file_texts ft ON ft.item_id = i.id AND ft.status = 'ok' "
           "WHERE i.removed_at IS NULL")
    args: list[object] = []
    if course_id is not None:
        sql += " AND i.course_id = ?"
        args.append(course_id)
    if ids is not None:
        if not ids:
            return SearchResult([], 0, False)
        sql += f" AND i.id IN ({','.join(str(i) for i in ids)})"
    hits = []
    for r in conn.execute(sql, args):
        title = fold(f"{r['title']} {r['parent_title'] or ''}")
        text = f"{title} {fold(r['body'])}"
        hay = f"{text} {r['file_folded'] or ''}"
        if not search.prefix(tokens, hay):   # FTS adayları da süzülür (porter kısa kelimeyi fazla kısaltır)
            continue
        # Sıra: başlıkta > açıklamada > yalnız dosya içinde; her grupta tam kelime eşleşmesi önce.
        rank = 0 if search.prefix(tokens, title) else 1 if search.prefix(tokens, text) else 2
        hits.append((rank, 0 if search.exact(tokens, hay) else 1, r["first_seen"] or "", r))
    hits.sort(key=lambda h: h[2], reverse=True)    # en yeni önce
    hits.sort(key=lambda h: (h[0], h[1]))          # kararlı: başlık > açıklama > dosya içi; tam kelime önce
    names = ("title", "body", "file")
    return SearchResult(rows=[h[3] for h in hits[:limit]], total=len(hits), truncated=len(hits) > limit,
                        matches=[names[h[0]] for h in hits[:limit]])


def file_text(conn: sqlite3.Connection, item_id: int) -> str | None:
    row = conn.execute("SELECT text FROM file_texts WHERE item_id = ? AND status = 'ok'", (item_id,)).fetchone()
    return row["text"] if row else None


@dataclass(frozen=True)
class FileIndexState:
    indexed: int       # metni çıkarılmış (ok)
    unreadable: int    # metin yok / desteklenmiyor / çok büyük / bozuk
    pending: int       # son sync'te sıraya kalan ya da indirilemeyen


UNREADABLE_LIMIT = 50


def unreadable_files(conn: sqlite3.Connection, limit: int = UNREADABLE_LIMIT) -> list[dict[str, Any]]:
    """İçi okunamayan dosyalar ve nedeni (madde 15): image_only (metin katmanı boş PDF; OCR eki yoksa ya da
    OCR da okuyamadıysa), no_text, unsupported, too_large, error."""
    out = []
    for r in conn.execute(
            """SELECT i.id, i.title, c.code AS course_code, c.name AS course_name, ft.status, ft.method
               FROM file_texts ft JOIN items i ON i.id = ft.item_id LEFT JOIN courses c ON c.id = i.course_id
               WHERE i.removed_at IS NULL AND ft.status != 'ok' ORDER BY c.code, i.title LIMIT ?""", (limit,)):
        reason = r["status"]
        if reason == "no_text" and (r["title"] or "").lower().endswith(".pdf"):
            reason = "image_only"
        entry: dict[str, Any] = {"id": int(r["id"]), "untrusted_name": r["title"],
                                 "course": r["course_code"] or r["course_name"], "reason": reason}
        if r["method"] == "ocr_empty":
            entry["ocr_tried"] = True
        out.append(entry)
    return out


def file_index_state(conn: sqlite3.Connection) -> FileIndexState:
    rows = dict(conn.execute(
        """SELECT ft.status = 'ok', COUNT(*) FROM file_texts ft JOIN items i ON i.id = ft.item_id
           WHERE i.removed_at IS NULL GROUP BY ft.status = 'ok'""").fetchall())
    meta = conn.execute("SELECT value FROM meta WHERE key = 'file_index_pending'").fetchone()
    return FileIndexState(indexed=int(rows.get(1, 0)), unreadable=int(rows.get(0, 0)),
                          pending=int(meta["value"]) if meta and str(meta["value"]).isdigit() else 0)


# -- değişiklikler ----------------------------------------------------------------------

CHANGES_LIMIT = 200


def changes(conn: sqlite3.Connection, since: str, *, unseen_only: bool = False,
            unnotified_only: bool = False, course_id: int | None = None,
            limit: int = CHANGES_LIMIT) -> list[sqlite3.Row]:
    """`since`ten bu yana yakalanan değişiklikler, eskiden yeniye.

    Her satırda değişikliğin kendisi (kind, old, new JSON metni) ve ait olduğu kaydın
    güncel hali vardır: ödev/dosya için başlık, tür, son tarih; not için başlık.
    """
    sql = ["""SELECT ch.id, ch.at, ch.source, ch.entity, ch.entity_id, ch.kind, ch.old, ch.new,
                     ch.seen_at, ch.notified_at, ch.course_id, ch.duplicate_of,
                     c.code AS course_code, c.name AS course_name,
                     COALESCE(i.title, g.title, a.title, l.code || ' ' || l.name, sr.semester) AS title,
                     i.kind AS item_kind, i.module AS item_module, i.due_at AS due_at, i.url AS url,
                     i.removed_at AS item_removed_at
              FROM changes ch
              LEFT JOIN courses c ON c.id = ch.course_id
              LEFT JOIN items i ON ch.entity = 'item' AND i.id = ch.entity_id
              LEFT JOIN grades g ON ch.entity = 'grade' AND g.id = ch.entity_id
              LEFT JOIN attendance a ON ch.entity = 'attendance' AND a.id = ch.entity_id
              LEFT JOIN letter_grades l ON ch.entity = 'letter' AND l.id = ch.entity_id
              LEFT JOIN semester_records sr ON ch.entity = 'semester' AND sr.id = ch.entity_id
              WHERE ch.at >= ?"""]
    args: list[object] = [since]
    if unseen_only:
        sql.append("AND ch.seen_at IS NULL")
    if unnotified_only:
        sql.append("AND ch.notified_at IS NULL")
    if course_id is not None:
        sql.append("AND ch.course_id = ?")
        args.append(course_id)
    sql.append("ORDER BY ch.at, ch.id LIMIT ?")
    args.append(limit)
    return list(conn.execute(" ".join(sql), args))


def last_runs(conn: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    """Kaynak → son sync çalıştırması (bitmiş ya da sürüyor)."""
    rows = conn.execute(
        """SELECT r.* FROM sync_runs r
           JOIN (SELECT source, MAX(id) AS id FROM sync_runs GROUP BY source) m ON m.id = r.id""")
    return {r["source"]: r for r in rows}


# -- SAIS: sınavlar, devam, program -----------------------------------------------------

def exams(conn: sqlite3.Connection, since: str, until: str | None = None,
          course_id: int | None = None) -> list[sqlite3.Row]:
    """Aktif sınavlar (başlangıcı `since`ten sonra), tarihe göre; gövde (tür, blok, not) dahil."""
    sql = [f"SELECT {_ITEM_COLUMNS}, i.body {_ITEM_FROM}",
           "WHERE i.removed_at IS NULL AND i.kind = 'exam' AND i.due_at >= ?"]
    args: list[object] = [since]
    if until is not None:
        sql.append("AND i.due_at <= ?")
        args.append(until)
    if course_id is not None:
        sql.append("AND i.course_id = ?")
        args.append(course_id)
    sql.append("ORDER BY i.due_at, i.id")
    return list(conn.execute(" ".join(sql), args))


def attendance(conn: sqlite3.Connection, course_id: int) -> list[sqlite3.Row]:
    return list(conn.execute(
        """SELECT id, title, date, attended, hours FROM attendance
           WHERE course_id = ? AND removed_at IS NULL ORDER BY date, id""", (course_id,)))


def attendance_summaries(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Devam verisi olan her ders: SAIS'in oranı ve toplam/kaçırılan saat (sayım, hesap değil)."""
    return list(conn.execute(
        """SELECT c.id AS course_id, c.code AS course_code, c.name AS course_name,
                  s.ratio_text, s.ratio, s.fetched_at,
                  COALESCE(SUM(a.hours), 0) AS hours, COALESCE(SUM(a.hours - a.attended), 0) AS missed,
                  COUNT(a.id) AS sessions
           FROM attendance_summary s
           JOIN courses c ON c.id = s.course_id
           LEFT JOIN attendance a ON a.course_id = s.course_id AND a.removed_at IS NULL
           GROUP BY s.course_id
           HAVING COUNT(a.id) > 0
           ORDER BY c.code"""))


def schedule(conn: sqlite3.Connection, weekday: int | None = None) -> list[sqlite3.Row]:
    sql = """SELECT s.weekday, s.start, s."end" AS end_, s.room, s.kind, s.spare, s.section, s.course_id,
                    c.code AS course_code, c.name AS course_name
             FROM schedule s LEFT JOIN courses c ON c.id = s.course_id"""
    args: list[object] = []
    if weekday is not None:
        sql += " WHERE s.weekday = ?"
        args.append(weekday)
    return list(conn.execute(sql + " ORDER BY s.weekday, s.start, c.code", args))


# -- SAIS: akademik durum ------------------------------------------------------------------

def academic_status(conn: sqlite3.Connection, source: str = "stars") -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM academic_status WHERE source = ?", (source,)).fetchone()


def semesters(conn: sqlite3.Connection, source: str = "stars") -> list[sqlite3.Row]:
    """Transkriptteki dönemler, en yeni önce."""
    return list(conn.execute("SELECT * FROM semester_records WHERE source = ? ORDER BY ord", (source,)))


def letters(conn: sqlite3.Connection, semester: str | None = None, source: str = "stars") -> list[sqlite3.Row]:
    sql = """SELECT l.*, s.ord FROM letter_grades l
             LEFT JOIN semester_records s ON s.source = l.source AND s.semester = l.semester
             WHERE l.source = ? AND l.removed_at IS NULL"""
    args: list[object] = [source]
    if semester is not None:
        sql += " AND l.semester = ?"
        args.append(semester)
    return list(conn.execute(sql + " ORDER BY s.ord, l.code", args))


# -- SAIS: sayfa haritası (0007) ------------------------------------------------------------

def academic_profile(conn: sqlite3.Connection, source: str = "stars") -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM academic_profile WHERE source = ?", (source,)).fetchone()


def page_fetched_at(conn: sqlite3.Connection, page: str, source: str = "stars") -> str | None:
    row = conn.execute("SELECT fetched_at FROM page_fetches WHERE source = ? AND page = ?",
                       (source, page)).fetchone()
    return row["fetched_at"] if row else None


def curriculum_items(conn: sqlite3.Connection, source: str = "stars") -> list[sqlite3.Row]:
    """Müfredat kalemleri + tek kredi kaynağı (madde 11b): `credits_known` müfredat satırındaki kredi, yoksa ders
    kredisi tablosu (ders kodu ya da seçmeli yuvasının set kodu); `credits_source` curriculum | course_credits | NULL.
    `get_curriculum` ve `project_gpa` aynı sorguyu kullanır."""
    return list(conn.execute(
        """SELECT i.*, COALESCE(i.credits, c.credits) AS credits_known,
                  CASE WHEN i.credits IS NOT NULL THEN 'curriculum'
                       WHEN c.credits IS NOT NULL THEN 'course_credits' END AS credits_source,
                  COALESCE(c.uniform, 1) AS credits_uniform
           FROM curriculum_items i
           LEFT JOIN elective_sets s ON s.source = i.source AND s.name = i.name AND i.code IS NULL
           LEFT JOIN course_credits c ON c.source = i.source AND c.key = COALESCE(i.code, s.set_code)
           WHERE i.source = ? ORDER BY i.ord""", (source,)))


def elective_sets(conn: sqlite3.Connection, source: str = "stars") -> list[sqlite3.Row]:
    return list(conn.execute("SELECT * FROM elective_sets WHERE source = ? ORDER BY name", (source,)))


def semester_courses(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """SAIS'in dönem ders listesinden gelen dersler (kredi/tür bilgisi olanlar)."""
    return list(conn.execute(
        """SELECT id, code, section, name, instructor, semester, credits, ects, course_type, withdrawn
           FROM courses WHERE semester IS NOT NULL AND course_type IS NOT NULL ORDER BY code"""))


def syllabus(conn: sqlite3.Connection, course_id: int) -> tuple[sqlite3.Row | None, list[sqlite3.Row]]:
    row = conn.execute("SELECT * FROM syllabi WHERE course_id = ?", (course_id,)).fetchone()
    weights = list(conn.execute("SELECT * FROM assessment_weights WHERE course_id = ? ORDER BY ord", (course_id,)))
    return row, weights


# -- mail (M3) ----------------------------------------------------------------------

MAIL_LIMIT = 30


@dataclass
class MailSearchResult:
    rows: list[sqlite3.Row]
    total: int
    truncated: bool
    offset: int = 0
    repeats: dict[int, int] = field(default_factory=dict)   # gösterilen mail id → aynı bildirimden kaç tane


_AUTOMATED = re.compile(r"(?i)(no-?reply|noreply|donot\.?reply|do-not-reply|notification|bildirim)")


def _repeat_key(row: sqlite3.Row) -> tuple[str, str] | None:
    """Her gün tekrar eden otomatik bildirim (ör. STS taslak hatırlatması): gönderen + rakamsız konu."""
    sender = (row["from_addr"] or "").lower()
    if not (_AUTOMATED.search(sender) or row["category"] in ("sistem", "duyuru", "reklam", "okul")):
        return None
    subject = re.sub(r"\d+", "#", fold(row["subject"] or ""))
    return (sender, " ".join(subject.split()))


def word_match(token: str, text: str) -> bool:
    """Tam kelime: "sts" "studied" ya da "stdmail" içinde eşleşmez (fold edilmiş metinde)."""
    return re.search(rf"(?<!\w){re.escape(token)}(?!\w)", text) is not None


_MAIL_COLUMNS = """
    m.id, m.message_id, m.from_addr, m.to_addr, m.cc_addr, m.subject, m.date, m.body_text,
    m.body_truncated, m.attachments, m.course_id, m.first_seen, c.code AS course_code, c.name AS course_name,
    m.category, m.importance, m.needs_reply, m.triage_reason, m.action_needed
"""


MAIL_RANK_LAST = ("reklam",)   # arama sonucunda alta inen triage kategorileri (madde 12)


def search_mails(conn: sqlite3.Connection, query: str = "", course_id: int | None = None,
                 since: str | None = None, limit: int = MAIL_LIMIT,
                 important_only: bool = False, offset: int = 0, collapse: bool = True) -> MailSearchResult:
    """Maillerde (konu, gönderen, alıcı, gövde) kelime araması (madde 12): her kelime kelime başı/önek ve kök
    olarak eşleşir ("cancel" → "cancelled", "iptal" → "iptali"; büyük/küçük harf ve Türkçe karakter katlanır).
    Reklam olarak ayrılmış mailler sonda; her grupta tam kelime eşleşmesi üstte, sonra en yeni; `offset` ile sayfalanır. `collapse`: aynı otomatik bildirimin
    tekrarları en yenisinde toplanır (`repeats`)."""
    where, args = ["1"], []
    if course_id is not None:
        where.append("m.course_id = ?")
        args.append(course_id)
    if important_only:
        where.append("(m.importance = 'yüksek' OR m.needs_reply = 1 OR m.action_needed = 1)")
    if since:
        where.append("COALESCE(m.date, m.first_seen) >= ?")
        args.append(since)
    rows = conn.execute(
        f"""SELECT {_MAIL_COLUMNS} FROM mails m LEFT JOIN courses c ON c.id = m.course_id
            WHERE {' AND '.join(where)} ORDER BY COALESCE(m.date, m.first_seen) DESC, m.id DESC""",
        args).fetchall()
    from odtu_asistan.store import search

    tokens = search.query_tokens(query)
    if tokens:
        ids = search.BACKEND.candidates(conn, "mail", query)

        def hay(r: sqlite3.Row) -> str:
            return fold(f"{r['subject'] or ''} {r['from_addr'] or ''} {r['to_addr'] or ''} {r['body_text'] or ''}")

        if ids is not None:
            wanted = set(ids)
            rows = [r for r in rows if int(r["id"]) in wanted]
        rows = [r for r in rows if search.prefix(tokens, hay(r))]   # kelime başı/kök; FTS yoksa tek süzgeç
        # kararlı sıralama, tarih sırası korunur: reklam olarak ayrılmış mailler sonda (MAIL_RANK_LAST),
        # her grupta tam kelime eşleşmesi önce
        rows.sort(key=lambda r: (r["category"] in MAIL_RANK_LAST, 0 if search.exact(tokens, hay(r)) else 1))
    repeats: dict[int, int] = {}
    if collapse:
        kept: list[sqlite3.Row] = []
        first: dict[tuple[str, str], int] = {}
        for r in rows:
            key = _repeat_key(r)
            if key is not None and key in first:
                repeats[first[key]] += 1
                continue
            if key is not None:
                first[key] = int(r["id"])
                repeats[int(r["id"])] = 1
            kept.append(r)
        rows = kept
    offset = max(0, offset)
    page = rows[offset: offset + limit]
    return MailSearchResult(rows=page, total=len(rows), truncated=offset + limit < len(rows), offset=offset,
                            repeats={i: n for i, n in repeats.items() if n > 1})


def get_mail(conn: sqlite3.Connection, mail_id: int) -> sqlite3.Row | None:
    return conn.execute(
        f"SELECT {_MAIL_COLUMNS} FROM mails m LEFT JOIN courses c ON c.id = m.course_id WHERE m.id = ?",
        (mail_id,)).fetchone()
