"""MCP yanıt boyutu (madde 14): `[mcp] verbosity = compact | full`, varsayılan compact.

Compact modda (yalnızca MCP; CLI ve masaüstü API'si değişmez):
- JSON girintisiz yazılır.
- `freshness` yalnızca bir kaynak eskiyse (stale, son deneme başarısız, giriş gerekli) ya da tool `sync_status`
  ise tam döner; diğer durumlarda tek alan: `fresh: true`.
- Deprecated alanlar çıkar (DEPRECATED).
- Değişmeyen açıklama notları yanıttan tool açıklamasına taşınır (CONSTANT_NOTES; get_week `notes`
  listesindeki katalog notları CATALOG_NOTES; yalnızca metin sabitle birebir aynıysa çıkarılır, dinamik notlar
  kalır).
- Yinelenen ya da başka tool'la alınabilen ayrıntılar kısalır (TRIM): liste tool'larında Moodle bağlantısı
  (`url`; get_item'da kalır), grup başlığında zaten olan ders adı, bileşen satırında matched_items'ta zaten
  olan eşleşme gerekçesi (güveni yüksek/elle eşleşmede gerekçe), türden belli olan Moodle modül adı, puan
  kuralının uzun `basis` metni (`basis_label` kalır). Değeri null olan alanlar yazılmaz.
Karar için gereken alanlara (KEEP) hiçbir kural dokunmaz: status, tarihler, submitted, overdue, warnings,
conflicts, important, untrusted_* ...
"""

from __future__ import annotations

import copy
from typing import Any

from odtu_asistan.i18n import t
from odtu_asistan.services.grades import NOTE as GRADES_NOTE
from odtu_asistan.services.planning import GRADE_PLAN_NOTE
from odtu_asistan.services.stars import ATTENDANCE_LIMIT_NOTE, ATTENDANCE_NOTE, ATTENDANCE_STATUS_NOTE

VERBOSITIES = ("compact", "full")
DEFAULT_VERBOSITY = "compact"

KEEP_KEYS = {"status", "submitted", "submitted_late", "overdue", "overdue_by", "remaining", "warnings", "conflicts",
             "conflict", "important", "grade", "grade_value", "score", "error", "outcome", "id", "mail_id",
             "fresh", "freshness"}


def _keep(key: str) -> bool:
    return (key in KEEP_KEYS or key.startswith("untrusted_") or key.endswith("_local") or key.startswith("date")
            or key.startswith("due"))


# tool → [(yol, sabit metin)]; yol "a.b" (iç içe sözlük)
def _constant_notes() -> dict[str, list[tuple[str, str]]]:
    from odtu_asistan.tools.read import MAIL_NOTE

    return {
        "get_attendance": [("note", ATTENDANCE_NOTE), ("limit_note", ATTENDANCE_LIMIT_NOTE),
                           ("status_note", ATTENDANCE_STATUS_NOTE)],
        "calc_needed_grade": [("grade.note", GRADE_PLAN_NOTE)],
        "list_upcoming": [("mail_note", MAIL_NOTE)],
        "list_grades": [("note", GRADES_NOTE)],
    }


# tool → [(liste, katalog anahtarı)]: listedeki sabit metinli notlar (yanıtın dilinde karşılaştırılır)
CATALOG_NOTES: dict[str, list[tuple[str, str]]] = {
    "get_week": [("notes", "week.note.course_sources"), ("notes", "week.note.from_mail")],
}


# tool → [(liste yolu, alan)]: "courses[]" listesinin her öğesinden `limit` (madde 11a'da deprecated)
DEPRECATED: dict[str, list[tuple[str, str]]] = {"get_attendance": [("courses", "limit")]}
URL_KEEP_TOOLS = {"get_item", "read_mail", "get_syllabus_text"}
_MODULE_IMPLIED = {"assignment", "quiz", "exam", "announcement"}
SOURCE_DEFAULT_TOOLS = {"list_changes"}
EXTRA_DESCRIPTION = {"list_changes": "Compact yanıtta değişiklik satırında source yoksa moodle'dır."}


def _get(body: dict[str, Any], path: str) -> tuple[dict[str, Any] | None, str]:
    *head, last = path.split(".")
    node: Any = body
    for part in head:
        node = node.get(part) if isinstance(node, dict) else None
    return (node if isinstance(node, dict) else None), last


def _fresh(block: dict[str, Any]) -> bool:
    return all(isinstance(v, dict) and not v.get("stale") and not v.get("last_attempt_failed")
               and not v.get("login_needed") for v in block.values())


def _trim(node: Any, tool: str, parent_course: str | None = None) -> Any:
    if isinstance(node, list):
        return [_trim(v, tool, parent_course) for v in node]
    if not isinstance(node, dict):
        return node
    course_here = node.get("course") if isinstance(node.get("course"), str) else parent_course
    out: dict[str, Any] = {}
    for k, v in node.items():
        if _keep(k):
            out[k] = _trim(v, tool, course_here)
            continue
        if v is None:
            continue
        if k == "url" and tool not in URL_KEEP_TOOLS:
            continue
        if k == "course" and parent_course is not None and v == parent_course and "items" not in node:
            continue      # grup başlığında zaten var (list_changes, get_week.added)
        if k == "match_reason" and ("matched_items" in node or node.get("match_confidence") in ("high", "manual")):
            continue      # bileşen satırında matched_items'ta; güveni yüksek eşleşmede gerekçe gereksiz
        if k == "module" and (node.get("item_kind") or node.get("kind")) in _MODULE_IMPLIED:
            continue      # assign/quiz/forum: tür alanı aynı bilgiyi taşıyor
        if k == "basis" and "basis_label" in node:
            continue
        if k == "entity" and "item_kind" in node:
            continue      # item_kind varsa entity 'item'dır
        if k == "source" and v == "moodle" and tool in SOURCE_DEFAULT_TOOLS and "change" in node:
            continue      # list_changes: source yoksa moodle (açıklamada yazılı)
        out[k] = _trim(v, tool, course_here if k in ("items", "groups") else parent_course)
    return out


def compact(tool: str, body: dict[str, Any]) -> dict[str, Any]:
    """Yanıtın compact biçimi. Hata yanıtları ve sync_status aynen kalır (sync_status'ta freshness tam)."""
    if "error" in body:
        return body
    out = copy.deepcopy(body)
    if tool != "sync_status" and isinstance(out.get("freshness"), dict) and _fresh(out["freshness"]):
        del out["freshness"]
        out["fresh"] = True
    for path, text in _constant_notes().get(tool, []):
        node, key = _get(out, path)
        if node is not None and node.get(key) == text:
            del node[key]
    for list_key, key in CATALOG_NOTES.get(tool, []):
        if isinstance(out.get(list_key), list):
            out[list_key] = [n for n in out[list_key] if n != t(key)]
            if not out[list_key]:
                del out[list_key]
    for list_key, field in DEPRECATED.get(tool, []):
        for entry in out.get(list_key) or []:
            if isinstance(entry, dict):
                entry.pop(field, None)
    return _trim(out, tool)


EXTRA_DESCRIPTION_EN = {"list_changes": "In compact responses a change row without source is from moodle."}


def description(tool: str, base: str, lang: str = "tr") -> str:
    """Compact modda tool açıklaması: yanıttan çıkarılan sabit notlar buraya eklenir (açıklamanın dilinde)."""
    from odtu_asistan.i18n_tools import note

    notes = [note(text, lang) for _, text in _constant_notes().get(tool, [])]
    notes += [t(key, lang=lang) for _, key in CATALOG_NOTES.get(tool, [])]
    extra = (EXTRA_DESCRIPTION_EN if lang == "en" else EXTRA_DESCRIPTION).get(tool)
    out = base + (" " + extra if extra else "")
    if not notes:
        return out
    head = " Constant notes (not repeated in responses): " if lang == "en" else \
        " Sabit notlar (yanıtta tekrar edilmez): "
    return out + head + " ".join(notes)
