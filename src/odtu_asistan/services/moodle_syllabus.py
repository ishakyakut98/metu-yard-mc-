"""Dersin Moodle'daki syllabus dosyası: bulma, indirme (kural 2a), metnini çıkarma, ayrıştırma.

- Sync (`refresh_syllabi`): dosya indeksinin (`file_texts`) çıkardığı metin kurallara ayrıştırılır ve
  `moodle_syllabus`'a yazılır; dosya (parmak izi + metin özeti) değişmediyse yeniden ayrıştırılmaz,
  değiştiyse `syllabus_changed` değişikliği yazılır. Ağ isteği yapmaz.
- `odtu grade --from-moodle` ve `get_syllabus_text` tool'u (canlı) aynı dosyayı bulur.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from odtu_asistan.services.syllabus_rules import RULES_VERSION, RuleSet, parse_rules, text_hash
from odtu_asistan.services.syllabus_weights import ExtractError, file_text

if TYPE_CHECKING:
    from odtu_asistan.connectors.moodle_live import LiveMoodle
    from odtu_asistan.store.repo import Store

TITLE_RE = re.compile(r"(?i)syllab|outline|izlence|course\s+(?:info|description|policy)")
SUFFIXES = (".pdf", ".docx", ".txt", ".md", ".html", ".htm")
DIRNAME = "moodle_syllabi"


def syllabus_item(store: Store, course_id: int) -> int | None:
    """Başlığında (ya da klasörünün başlığında) syllabus/outline geçen ilk dosya ya da kaynak."""
    rows = store.conn.execute(
        """SELECT i.id, i.title, i.module, p.title AS parent_title FROM items i
           LEFT JOIN items p ON p.id = i.parent_id
           WHERE i.course_id = ? AND i.kind = 'resource' AND i.removed_at IS NULL
             AND COALESCE(i.module, '') IN ('file', 'resource', 'page', 'folder')
           ORDER BY CASE i.module WHEN 'file' THEN 0 WHEN 'resource' THEN 1 WHEN 'page' THEN 2 ELSE 3 END, i.id""",
        (course_id,))
    for r in rows:
        if TITLE_RE.search(f"{r['title']} {r['parent_title'] or ''}"):
            return int(r["id"])
    return None


@dataclass(frozen=True)
class SyllabusText:
    item_id: int
    path: Path
    text: str


class SyllabusError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def fetch_syllabus_text(live: LiveMoodle, store: Store, course_id: int, home: Path) -> SyllabusText:
    """Syllabus'ı `home/moodle_syllabi/` altına indirir ve metnini döner. LiveError'ı çağıran yakalar."""
    item_id = syllabus_item(store, course_id)
    if item_id is None:
        raise SyllabusError("syllabus_not_found",
                            "Moodle'da syllabus dosyası bulunamadı (başlıkta 'syllabus'/'outline' aranır)")
    result = live.download_item(item_id, home / DIRNAME)
    paths = [p for p, _ in result.saved] + [p for p, _ in result.skipped]
    path = next((p for p in paths if p.suffix.lower() in SUFFIXES), None)
    if path is None:
        raise SyllabusError("syllabus_unreadable",
                            "indirilen dosyalarda okunabilen syllabus yok (PDF, DOCX, TXT): "
                            + (", ".join(p.name for p in paths) or "dosya yok"))
    try:
        text = file_text(path)
    except ExtractError as exc:
        raise SyllabusError(exc.code, f"{path.name}: {exc.message}") from None
    return SyllabusText(item_id, path, text)


# -- sync: ayrıştır ve sakla -------------------------------------------------------------------------

def _syllabus_file(store: Store, item_id: int) -> Any:
    """Syllabus kaydının metni olan dosyası: kaynak/dosya kendisi, klasörse içindeki syllabus dosyası."""
    conn = store.conn
    row = conn.execute("SELECT id, title, module, body FROM items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        return None
    if row["module"] == "folder":
        kids = conn.execute(
            """SELECT i.id, i.title, i.module, i.body FROM items i JOIN file_texts ft ON ft.item_id = i.id
               WHERE i.parent_id = ? AND i.removed_at IS NULL ORDER BY i.id""", (item_id,)).fetchall()
        return next((k for k in kids if TITLE_RE.search(k["title"] or "")), kids[0] if kids else None)
    return row


def refresh_syllabi(store: Store, now: str, *, baseline: bool,
                    parser: Callable[[str], RuleSet] | None = None) -> dict[str, int]:
    """Her ders için Moodle syllabus'ını (metni indekslenmişse) ayrıştırır. Çağıran işlem açar."""
    parse = parser or parse_rules
    counts = {"syllabi_parsed": 0, "syllabi_changed": 0}
    conn = store.conn
    for c in conn.execute("SELECT id, code, name FROM courses").fetchall():
        item_id = syllabus_item(store, int(c["id"]))
        if item_id is None:
            continue
        f = _syllabus_file(store, item_id)
        if f is None:
            continue
        if f["module"] == "page":
            text = re.sub(r"<[^>]+>", "\n", f["body"] or "")
            fingerprint, status = "page", "ok" if text.strip() else "no_text"
        else:
            ft = conn.execute("SELECT fingerprint, status, text FROM file_texts WHERE item_id = ?",
                              (f["id"],)).fetchone()
            if ft is None:
                continue  # henüz indekslenmedi: sonraki sync
            text, fingerprint, status = ft["text"] or "", ft["fingerprint"], ft["status"]
        h = text_hash(text)
        prev = conn.execute("SELECT * FROM moodle_syllabus WHERE course_id = ?", (c["id"],)).fetchone()
        if prev is not None and prev["fingerprint"] == fingerprint and prev["text_hash"] == h \
                and prev["item_id"] == f["id"] and (prev["rules_version"] or 0) >= RULES_VERSION:
            continue
        if status != "ok":
            rules, st, method, note = None, "unreadable", None, f"dosyanın metni çıkarılamadı ({status})"
        else:
            try:
                rs = parse(text)
            except Exception:  # noqa: BLE001 — model/ayrıştırıcı hatası kurallıya düşer
                rs = parse_rules(text)
            rules = rs.to_json()
            st = "empty" if rs.empty else "ok"
            method, note = rs.method if rs.method in ("kural", "model") else "kural", rs.note
        conn.execute(
            """INSERT INTO moodle_syllabus(course_id, item_id, file_name, fingerprint, text_hash, status, method,
                                           rules, note, parsed_at, rules_version)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(course_id) DO UPDATE SET item_id = excluded.item_id, file_name = excluded.file_name,
                 fingerprint = excluded.fingerprint, text_hash = excluded.text_hash, status = excluded.status,
                 method = excluded.method, rules = excluded.rules, note = excluded.note,
                 parsed_at = excluded.parsed_at, rules_version = excluded.rules_version""",
            (c["id"], f["id"], f["title"], fingerprint, h, st, method, rules, note, now, RULES_VERSION))
        counts["syllabi_parsed"] += 1
        if prev is not None and not baseline and prev["text_hash"] != h:
            store.record_change(now, source="moodle", entity="item", entity_id=int(f["id"]), course_id=int(c["id"]),
                                kind="syllabus_changed", old={"file": prev["file_name"]},
                                new={"file": f["title"], "status": st})
            counts["syllabi_changed"] += 1
    return counts
