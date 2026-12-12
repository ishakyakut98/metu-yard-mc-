"""Katılımcı, kişi ve lokal arama görünümleri.

`odtu people / person / search` ve `search_people`, `get_person`,
`refresh_person`, `search_local` tool'ları aynı sözlükleri kullanır. Kişi adları
ve profil metinleri Moodle'dan gelir; serbest metinler `untrusted_` öneklidir.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from odtu_asistan.connectors.moodle_sync import USERID_META
from odtu_asistan.services.common import envelope, item_view, local_time
from odtu_asistan.store import read
from odtu_asistan.store.repo import Store
from odtu_asistan.text import fold

SCOPE_NOTE = ("Liste Moodle'ın öğrenciye gösterdiği katılımcılardır; ayrı gruplu derslerde yalnızca "
              "kendi grubundakiler görünür. Katılımcı listesi günde bir tazelenir.")
SNIPPET_WIDTH = 160
SEARCH_PEOPLE_LIMIT = 10


def _me(store: Store) -> int | None:
    """Kullanıcının kendi `people.id`'si (varsa)."""
    uid = store.get_meta(USERID_META)
    if not uid:
        return None
    row = store.conn.execute("SELECT id FROM people WHERE external_id = ?", (uid,)).fetchone()
    return int(row["id"]) if row else None


def membership_view(m: read.Membership, tz: str) -> dict[str, Any]:
    return {"course": m.course, "kind": m.kind, "roles": m.roles, "untrusted_groups": m.groups,
            "last_course_access_local": local_time(m.lastcourseaccess, tz)}


def _hit_view(h: read.PersonHit, tz: str, me: int | None, course_id: int | None) -> dict[str, Any]:
    ms = [m for m in h.memberships if course_id is None or m.course_id == course_id]
    out: dict[str, Any] = {"id": h.id, "name": h.fullname, "email": h.email, "kind": h.kind,
                           "courses": [membership_view(m, tz) for m in ms]}
    if h.id == me:
        out["me"] = True
    return out


def build_people(store: Store, now: datetime, tz: str, *, query: str = "",
                 course: read.CourseRef | None = None, kind: str | None = None,
                 limit: int = read.PEOPLE_LIMIT) -> dict[str, Any]:
    res = read.search_people(store.conn, query, course.id if course else None, kind, limit)
    me = _me(store)
    body: dict[str, Any] = {
        "query": query or None, "course": course.label if course else None, "kind": kind,
        "count": len(res.hits), "total": res.total, "truncated": res.truncated,
        "roster_refreshed_local": local_time(read.roster_fetched_at(store.conn), tz),
        "note": SCOPE_NOTE,
        "people": [_hit_view(h, tz, me, course.id if course else None) for h in res.hits],
    }
    if res.total == 0 and read.roster_fetched_at(store.conn) is None:
        body["note"] = "Katılımcı listesi henüz alınmadı; `odtu sync` çalıştırın."
    return envelope(store, now, tz, **body)


def person_view(store: Store, person_id: int, tz: str) -> dict[str, Any] | None:
    d = read.person_detail(store.conn, person_id)
    if d is None:
        return None
    r = d.row
    out: dict[str, Any] = {
        "id": r["id"], "name": r["fullname"], "firstname": r["firstname"], "lastname": r["lastname"],
        "email": r["email"], "city": r["city"], "country": r["country"], "department": r["department"],
        "idnumber": r["idnumber"],
        "untrusted_description": r["description"],
        "untrusted_custom_fields": [{"name": f.get("name"), "value": f.get("value")} for f in d.customfields],
        "first_access_local": local_time(r["firstaccess"], tz),
        "last_access_local": local_time(r["lastaccess"], tz),
        "courses": [membership_view(m, tz) for m in d.memberships],
        "other_courses": [{"shortname": c["shortname"], "untrusted_name": c["fullname"]} for c in d.other_courses],
        "roster_refreshed_local": local_time(r["fetched_at"], tz),
        "live_profile": None,
    }
    if r["profile_fetched_at"]:
        out["live_profile"] = {
            "refreshed_local": local_time(r["profile_fetched_at"], tz),
            "timezone": r["timezone"],
            "suspended": None if r["suspended"] is None else bool(r["suspended"]),
            "online": None if r["online"] is None else bool(r["online"]),
            "profile_url": r["profile_url"],
        }
    if person_id == _me(store):
        out["me"] = True
    return out


def build_person(store: Store, person_id: int, now: datetime, tz: str) -> dict[str, Any] | None:
    view = person_view(store, person_id, tz)
    return None if view is None else envelope(store, now, tz, person=view)


def snippet(body: str | None, query: str, width: int = SNIPPET_WIDTH) -> str | None:
    """Gövdede ilk eşleşen kelimenin çevresi. Eşleşme fold'lanmış metinde, kesit özgün metinde."""
    if not body:
        return None
    tokens = fold(query).split()
    folded, index = [], []
    for i, ch in enumerate(body):
        piece = fold(ch)
        folded.append(piece)
        index.extend([i] * len(piece))
    flat = "".join(folded)
    pos = min((p for p in (flat.find(t) for t in tokens) if p >= 0), default=-1)
    if pos < 0:
        return None
    start = max(0, index[pos] - width // 3)
    end = min(len(body), start + width)
    text = " ".join(body[start:end].split())
    return ("…" if start else "") + text + ("…" if end < len(body) else "")


FILE_SNIPPET_LINES = 3


def file_snippet(text: str | None, query: str) -> str | None:
    """Dosya metninde kelimelerin en çoğunu içeren satır ± 1 satır. Tablo satırıysa (tab'lı)
    bloğun ilk satırı (sütun başlıkları) da başa eklenir; hücreler ' | ' ile ayrılır."""
    if not text:
        return None
    tokens = fold(query).split()
    lines = text.splitlines()
    best, best_score = -1, 0
    for i, line in enumerate(lines):
        f = fold(line)
        score = sum(1 for t in tokens if t in f)
        if score > best_score:
            best, best_score = i, score
            if score == len(tokens):
                break
    if best < 0:
        return None
    start, end = max(0, best - 1), min(len(lines), best + 2)
    picked = lines[start:end]
    if "\t" in lines[best]:
        head = best
        while head > 0 and lines[head - 1].strip():
            head -= 1
        if head < start and "\t" in lines[head]:
            picked = [lines[head], "…", *picked]
    out = "\n".join(ln.replace("\t", " | ") for ln in picked if ln.strip() or ln == "…")
    return out[:600]


_EXT = re.compile(r"\.([A-Za-z0-9]{2,5})$")


def group_alternates(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Aynı klasörde aynı adı taşıyıp uzantısı farklı dosyalar (ör. .pptx ve .ppsx) tek sonuçta toplanır
    (madde 12): ilk (en iyi sıralı) kayıt kalır, diğerlerinin id'leri `alternates`, uzantıları `alternate_formats`."""
    out: list[dict[str, Any]] = []
    seen: dict[tuple[Any, ...], dict[str, Any]] = {}
    for it in items:
        m = _EXT.search(it.get("untrusted_title") or "")
        if not m or it.get("kind") != "resource":
            out.append(it)
            continue
        key = (it.get("course"), it.get("untrusted_folder"), fold(it["untrusted_title"][:m.start()]).strip())
        first = seen.get(key)
        if first is None:
            seen[key] = it
            out.append(it)
            continue
        first.setdefault("alternates", []).append(it["id"])
        first.setdefault("alternate_formats", []).append(m.group(1).lower())
    return out


def build_search(store: Store, now: datetime, tz: str, query: str,
                 course: read.CourseRef | None = None) -> dict[str, Any]:
    res = read.search_items(store.conn, query, course.id if course else None)
    items = []
    for r, where in zip(res.rows, res.matches, strict=True):
        it = item_view(r, now, tz)
        it["match_in"] = where
        if where == "file":
            it["untrusted_snippet"] = file_snippet(read.file_text(store.conn, r["id"]), query)
        else:
            it["untrusted_snippet"] = snippet(r["body"], query)
        items.append(it)
    raw_count = len(items)
    items = group_alternates(items)
    idx = read.file_index_state(store.conn)
    note = ("Arama lokal depoda yapılır (Bilkent Moodle'ında genel arama kapalı; kelime başı ve kök eşleşmesi, tam "
            "kelime üstte; aynı adlı farklı uzantılı dosyalar tek sonuçta, alternates): ödev/duyuru/dosya "
            "başlıkları ve açıklamaları, ders sayfasındaki metinler (bölüm özetleri, label), dosyaların "
            f"içi (PDF/DOCX/XLSX/PPTX/CSV, ≤15 MB; {idx.indexed} dosya indekslendi), katılımcı adları ve "
            "e-postaları. Taranmış (resim) PDF'lerin içi okunamaz.")
    if idx.unreadable:
        note += f" {idx.unreadable} dosyanın içi okunamadı (resim/desteklenmeyen/büyük)."
    if idx.pending:
        note += (f" {idx.pending} dosya henüz indekslenmedi (sonraki sync'lerde); sonuç yoksa "
                 "Moodle'a bakmadan 'yok' deme.")
    people = read.search_people(store.conn, query, course.id if course else None,
                                limit=SEARCH_PEOPLE_LIMIT)
    me = _me(store)
    return envelope(
        store, now, tz,
        query=query, course=course.label if course else None,
        note=note,
        items={"count": len(items), "total": res.total, "truncated": res.truncated, "items": items,
               **({"grouped_from": raw_count} if raw_count != len(items) else {})},
        people={"count": len(people.hits), "total": people.total, "truncated": people.truncated,
                "people": [_hit_view(h, tz, me, None) for h in people.hits]},
    )
