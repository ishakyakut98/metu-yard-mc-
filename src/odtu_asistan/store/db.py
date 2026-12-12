"""SQLite bağlantısı ve numaralı migration'lar (stdlib sqlite3, ORM yok).

Şema sürümü `PRAGMA user_version` ile tutulur. `migrations/NNNN_ad.sql`
dosyaları sırayla, her biri tek bir işlemde uygulanır.
"""

from __future__ import annotations

import os
import re
import sqlite3
from importlib import resources
from pathlib import Path

_MIGRATION_RE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


def _migrations() -> list[tuple[int, str]]:
    pkg = resources.files("odtu_asistan.store") / "migrations"
    found: list[tuple[int, str]] = []
    for entry in pkg.iterdir():
        m = _MIGRATION_RE.match(entry.name)
        if m:
            found.append((int(m.group(1)), entry.read_text(encoding="utf-8")))
    found.sort()
    numbers = [n for n, _ in found]
    if numbers != list(range(1, len(numbers) + 1)):
        raise RuntimeError(f"migration numaraları ardışık değil: {numbers}")
    return found


LATEST_VERSION = len(_migrations())


def migrate(conn: sqlite3.Connection) -> int:
    """Eksik migration'ları uygular, son sürümü döner. İdempotent."""
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    for number, sql in _migrations():
        if number <= current:
            continue
        # executescript kendi COMMIT'ini yapar; açıkça işleme sarıyoruz ve hata
        # olursa geri alıyoruz ki yarım şema kalmasın.
        try:
            conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {number};\nCOMMIT;")
        except sqlite3.Error:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        current = number
    return current


FIRST_REVERSIBLE = 17  # 0017'den itibaren her migration'ın migrations/down/NNNN.sql geri alma dosyası var


def rollback(conn: sqlite3.Connection, to_version: int) -> int:
    """Migration'ları `to_version`'a kadar geri alır (yalnızca FIRST_REVERSIBLE ve sonrası). Elle kurtarma ve
    testler içindir; uygulama kendiliğinden çağırmaz. Eklenen sütun/tablolar düşer, eski veriye dokunulmaz."""
    if to_version < FIRST_REVERSIBLE - 1:
        raise ValueError(f"{FIRST_REVERSIBLE:04d} öncesi migration'lar geri alınamaz")
    pkg = resources.files("odtu_asistan.store") / "migrations" / "down"
    current = conn.execute("PRAGMA user_version").fetchone()[0]
    while current > to_version:
        sql = (pkg / f"{current:04d}.sql").read_text(encoding="utf-8")
        try:
            conn.executescript(f"BEGIN;\n{sql}\nPRAGMA user_version = {current - 1};\nCOMMIT;")
        except sqlite3.Error:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        current -= 1
    return current


def connect(path: Path | str, *, check_same_thread: bool = True) -> sqlite3.Connection:
    """Store bağlantısı açar ve şemayı günceller. ':memory:' testler için.

    check_same_thread=False yalnızca erişimi kendisi kilitle sıraya koyan çağıran içindir (masaüstü API'si).
    """
    if str(path) != ":memory:":
        Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None,  # işlemleri biz yönetiriz
                           check_same_thread=check_same_thread)
    if str(path) != ":memory:":
        os.chmod(path, 0o600)  # kişisel veri: yalnızca kullanıcı okur
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    migrate(conn)
    return conn
