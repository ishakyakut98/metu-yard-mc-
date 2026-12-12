"""Lokal arama indeksi (madde 12): SQLite FTS5, kök bulma (porter) ve önek eşleşmesi.

Metinler indekse `text.fold` ile katlanmış hâlde girer (Türkçe ı/İ, aksanlar), sorgu da aynı biçimde
katlanır; her kelime önek olarak aranır ("cancel" → "cancelled", "iptal" → "iptali", "iptal edildi").
İngilizce için porter kökü de uygulanır ("testing" → "test"). İndeks türetilmiş veridir: içerik imzası
(mail/kayıt/dosya metni sayıları ve uzunlukları) değişince bir sonraki aramada baştan kurulur; kaynak
tablolara dokunulmaz.

`SearchBackend` ileride anlamsal (embedding) arama eklenebilsin diye ayrı bir arayüzdür; bugün tek
uygulaması `FtsBackend`. FTS5 bu SQLite'ta yoksa `candidates` None döner ve çağıran eski (Python) eşleşmeye
düşer.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from typing import Protocol

from odtu_asistan.text import fold

log = logging.getLogger(__name__)

FTS_TABLE = "search_fts"
FTS_TOKENIZE = "porter unicode61 remove_diacritics 2"
SIGNATURE_KEY = "search_fts_signature"
FILE_TEXT_MAX = 200_000   # dosya başına indekse giren metin (karakter)


class SearchBackend(Protocol):
    def candidates(self, conn: sqlite3.Connection, kind: str, query: str) -> list[int] | None:
        """`kind` (mail | item) kayıtlarından sorguya uyanların id'leri, en iyi önce. None: arka uç yok."""
        ...


def query_tokens(query: str) -> list[str]:
    return [t for t in re.split(r"[^\w]+", fold(query)) if t]


def fts_expression(tokens: list[str]) -> str:
    return " ".join(f'"{t}"*' for t in tokens)


def _signature(conn: sqlite3.Connection) -> str:
    m = conn.execute("SELECT COUNT(*), COALESCE(MAX(id), 0), TOTAL(LENGTH(body_text)) FROM mails").fetchone()
    i = conn.execute("""SELECT COUNT(*), COALESCE(MAX(id), 0), TOTAL(LENGTH(title)) + TOTAL(LENGTH(body))
                        FROM items""").fetchone()
    f = conn.execute("SELECT COUNT(*), COALESCE(MAX(extracted_at), ''), TOTAL(LENGTH(folded)) FROM file_texts "
                     "WHERE status = 'ok'").fetchone()
    return "|".join(str(tuple(r)) for r in (m, i, f))


def _available(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (FTS_TABLE,)).fetchone() is not None


def rebuild(conn: sqlite3.Connection) -> None:
    """İndeksi baştan kurar (tek işlem)."""
    in_tx = conn.in_transaction
    if not in_tx:
        conn.execute("BEGIN")
    try:
        conn.execute(f"DELETE FROM {FTS_TABLE}")
        for r in conn.execute("SELECT id, subject, from_addr, to_addr, body_text FROM mails").fetchall():
            conn.execute(f"INSERT INTO {FTS_TABLE}(kind, ref, title, body) VALUES ('mail', ?, ?, ?)",
                         (r["id"], fold(r["subject"]),
                          fold(f"{r['from_addr'] or ''} {r['to_addr'] or ''} {r['body_text'] or ''}")))
        for r in conn.execute(
                """SELECT i.id, i.title, p.title AS parent_title, i.body, ft.folded
                   FROM items i LEFT JOIN items p ON p.id = i.parent_id
                   LEFT JOIN file_texts ft ON ft.item_id = i.id AND ft.status = 'ok'""").fetchall():
            conn.execute(f"INSERT INTO {FTS_TABLE}(kind, ref, title, body) VALUES ('item', ?, ?, ?)",
                         (r["id"], fold(f"{r['title'] or ''} {r['parent_title'] or ''}"),
                          f"{fold(r['body'])} {(r['folded'] or '')[:FILE_TEXT_MAX]}"))
        conn.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = "
                     "excluded.value", (SIGNATURE_KEY, _signature(conn)))
        if not in_tx:
            conn.execute("COMMIT")
    except sqlite3.Error:
        if not in_tx and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def ensure_index(conn: sqlite3.Connection) -> bool:
    """İndeks güncel değilse kurar. False: FTS5 yok (çağıran eski eşleşmeye düşer)."""
    if not _available(conn):
        return False
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (SIGNATURE_KEY,)).fetchone()
    if row is None or row["value"] != _signature(conn):
        rebuild(conn)
    return True


class FtsBackend:
    def candidates(self, conn: sqlite3.Connection, kind: str, query: str) -> list[int] | None:
        tokens = query_tokens(query)
        if not tokens:
            return []
        try:
            if not ensure_index(conn):
                return None
            rows = conn.execute(
                f"SELECT ref FROM {FTS_TABLE} WHERE {FTS_TABLE} MATCH ? AND kind = ? ORDER BY bm25({FTS_TABLE}, "
                "0, 0, 5.0, 1.0)", (fts_expression(tokens), kind)).fetchall()
        except sqlite3.OperationalError as exc:   # FTS5 derlenmemiş ya da sorgu sözdizimi
            log.info("fts araması yapılamadı: %s", exc)
            return None
        return [int(r["ref"]) for r in rows]


BACKEND: SearchBackend = FtsBackend()


def exact(tokens: list[str], text: str) -> bool:
    """Bütün kelimeler tam kelime olarak geçiyor mu (sıralamada tam eşleşme üstte)."""
    return all(re.search(rf"(?<!\w){re.escape(t)}(?!\w)", text) for t in tokens)


_SUFFIX = re.compile(r"(?:ies|ing|edly|ed|es|s|ly)$")
STEM_MIN = 5   # kök bundan kısaysa kullanılmaz: "testing" → "test" t-test'leri, "sts" → "st" "studied"ı bulmasın


def stem(token: str) -> str:
    """Kaba İngilizce kök: "cancelled" → "cancell", "submissions" → "submission"; kök STEM_MIN'den kısaysa kelime aynen."""
    s = _SUFFIX.sub("", token)
    return s if len(s) >= STEM_MIN else token


def prefix(tokens: list[str], text: str) -> bool:
    """Her kelime metinde bir kelimenin başı olarak (ya da kökü) geçiyor mu. FTS adaylarının son süzgeci de budur:
    porter kısa kelimeleri fazla kısaltır, burada kısa kelime için gerçek önek aranır."""
    return all(re.search(rf"(?<!\w){re.escape(t)}", text) or re.search(rf"(?<!\w){re.escape(stem(t))}", text)
               for t in tokens)
