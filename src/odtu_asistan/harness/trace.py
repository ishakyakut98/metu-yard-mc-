"""İz kaydı: her agent çalıştırmasının adımları `traces` tablosuna yazılır.

Yazılanlar: rol, tool adı, maskelenmiş argümanlar, sonucun sha256 özeti, token
ve süre. Soru, cevap ve tool sonucunun kendisi yazılmaz: trace "ne oldu"yu
anlatır, kişisel veriyi ikinci bir yerde saklamaz.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import TYPE_CHECKING, Any

from odtu_asistan.logs import redact
from odtu_asistan.timeutil import Clock, to_iso, utc_now

if TYPE_CHECKING:
    from odtu_asistan.store.repo import Store

DIGEST_CHARS = 16


def digest(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:DIGEST_CHARS]


def new_run_id() -> str:
    return uuid.uuid4().hex


class Tracer:
    def __init__(self, store: Store, run_id: str | None = None, clock: Clock = utc_now) -> None:
        self.store = store
        self.run_id = run_id or new_run_id()
        self.clock = clock

    def record(self, step: int, role: str, *, tool: str | None = None, args: str | None = None,
               result: Any = None, tokens: int | None = None, ms: int | None = None) -> None:
        self.store.conn.execute(
            """INSERT INTO traces(run_id, step, role, tool, args, result_digest, tokens, ms, at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (self.run_id, step, role, tool, redact(args) if args else None,
             digest(result) if result is not None else None, tokens, ms, to_iso(self.clock())),
        )
