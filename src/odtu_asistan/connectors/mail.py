"""Okul maili connector'ı (M3): Bilkent IMAP, salt okunur, UID ile artımlı.

Salt okunurluk (pazarlık dışı):
- Kutu `select(readonly=True)` ile, yani `EXAMINE` ile açılır.
- Yalnızca `UID SEARCH` ve `UID FETCH (... BODY.PEEK[]<0.N>)`: `\\Seen` dahil hiçbir bayrak değişmez.
- `STORE`, `COPY`, `MOVE`, `EXPUNGE`, `APPEND` ve mail gönderme bu modülde yoktur; `_ReadOnly`
  sarmalayıcısı yalnızca izinli komutları geçirir.

Artımlılık: `meta`'da klasörün UIDVALIDITY'si ve son görülen UID tutulur. UIDVALIDITY yoksa ya da
değiştiyse son `FIRST_SYNC_DAYS` gün yeniden taranır (aynı Message-ID'li satır yeni UID'yle güncellenir,
kopya oluşmaz). Bir sync en çok `MAX_PER_SYNC` mail alır; kalanı sonraki sync'e kalır.

Gövde: düz metin tercih edilir, yoksa HTML düz metne çevrilir; `BODY_MAX` karakterle sınırlı. Ekler
indirilmez, yalnızca adları tutulur. Büyük mailler `FETCH_MAX` bayttan sonra kesilir (gövde yine okunur).
Şifre hiçbir log'a, hata mesajına ya da sonuca yazılmaz; hatalar yalnızca kod taşır.
"""

from __future__ import annotations

import email
import imaplib
import logging
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.header import decode_header, make_header
from email.message import Message
from email.utils import parsedate_to_datetime
from typing import Any

from odtu_asistan.config import imap_login_name
from odtu_asistan.connectors.base import Health, SyncContext, SyncResult
from odtu_asistan.store.repo import COURSE_CODE_RE, Store
from odtu_asistan.text import html_to_text
from odtu_asistan.timeutil import to_iso

log = logging.getLogger(__name__)

SOURCE = "mail"
FOLDER = "INBOX"
FIRST_SYNC_DAYS = 30
MAX_PER_SYNC = 500
BATCH = 25
FETCH_MAX = 1_000_000          # bir mailden en çok bu kadar bayt (ekler çoğunlukla dışarıda kalır)
BODY_MAX = 20_000              # saklanan düz metin gövdenin üst sınırı (karakter)
HEADER_MAX = 1_000
META_UIDVALIDITY = "mail_uidvalidity"
META_LAST_UID = "mail_last_uid"

ImapFactory = Callable[[str, int], imaplib.IMAP4]
# Testler bunu değiştirir (conftest gerçek ağı yasaklar); çağrı anında okunur.
IMAP_FACTORY: ImapFactory = imaplib.IMAP4_SSL

class MailError(Exception):
    """Kodlar: connect, login, select, search, fetch. Mesajda gizli bilgi olmaz."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code

# Bu FETCH öğeleri `\Seen` bayrağını koyar; yalnızca BODY.PEEK[...] ve RFC822.SIZE izinli.
_MARKS_SEEN = re.compile(r"BODY\[|RFC822(?!\.SIZE)")

class _ReadOnly:
    """IMAP bağlantısının yalnızca okuyan yüzü: başka komut çağrılamaz."""

    _UID_COMMANDS = {"SEARCH", "FETCH"}

    def __init__(self, conn: imaplib.IMAP4) -> None:
        self._conn = conn

    def examine(self, folder: str) -> int:
        typ, _ = self._conn.select(folder, readonly=True)   # imaplib: readonly → EXAMINE
        if typ != "OK":
            raise MailError("select")
        _, data = self._conn.response("UIDVALIDITY")
        try:
            return int(data[0])
        except (TypeError, ValueError, IndexError):
            raise MailError("select") from None

    def uid(self, command: str, *args: Any) -> tuple[str, list[Any]]:
        command = command.upper()
        if command not in self._UID_COMMANDS:
            raise ValueError(f"salt okunur IMAP: {command} izinli değil")
        if command == "FETCH" and _MARKS_SEEN.search(str(args[-1]).upper()):
            raise ValueError("salt okunur IMAP: gövde yalnızca BODY.PEEK ile alınır")
        return self._conn.uid(command, *args)

@dataclass(frozen=True)
class MailRecord:
    uidvalidity: int
    uid: int
    message_id: str | None
    from_addr: str | None
    to_addr: str | None
    cc_addr: str | None
    subject: str | None
    date: str | None
    body_text: str
    body_truncated: bool
    attachments: list[str] = field(default_factory=list)
    folder: str = FOLDER
    list_id: str | None = None            # List-Id başlığı (toplu liste)
    list_unsubscribe: str | None = None   # List-Unsubscribe başlığı

# -- ayrıştırma (saf fonksiyonlar) --------------------------------------------------------------------

def _header(msg: Message, name: str) -> str | None:
    raw = msg.get(name)
    if raw is None:
        return None
    try:
        text = str(make_header(decode_header(str(raw))))
    except (UnicodeError, LookupError, ValueError):
        text = str(raw)
    text = " ".join(text.split())
    return text[:HEADER_MAX] or None

def _decode_part(part: Message) -> str:
    payload = part.get_payload(decode=True)
    if not isinstance(payload, bytes):
        return ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")

def _filename(part: Message) -> str | None:
    name = part.get_filename()
    if not name:
        return None
    name = str(name)
    try:
        name = str(make_header(decode_header(name)))
    except (UnicodeError, LookupError, ValueError):
        pass
    return name.replace("/", "_").replace("\\", "_").strip()[:200] or None

def extract_body(msg: Message) -> tuple[str, list[str]]:
    """(düz metin gövde, ek adları). text/plain varsa o, yoksa HTML düz metne çevrilir."""
    plain: list[str] = []
    html: list[str] = []
    attachments: list[str] = []
    for part in (msg.walk() if msg.is_multipart() else [msg]):
        if part.is_multipart():
            continue
        # Ham 8-bit başlık (ör. UTF-8 dosya adı) compat32'de str değil Header döner.
        disposition = str(part.get("Content-Disposition") or "").lower()
        name = _filename(part)
        if "attachment" in disposition or (name and part.get_content_maintype() != "text"):
            if name:
                attachments.append(name)
            continue
        if part.get_content_type() == "text/plain":
            plain.append(_decode_part(part))
        elif part.get_content_type() == "text/html":
            html.append(_decode_part(part))
    if any(p.strip() for p in plain):
        text = "\n".join(plain)
    else:
        text = "\n".join(html_to_text(h) for h in html)
    lines = [ln.rstrip() for ln in text.replace("\r\n", "\n").split("\n")]
    out: list[str] = []
    for ln in lines:
        if ln or (out and out[-1]):
            out.append(ln)
    return "\n".join(out).strip(), attachments

def _date(msg: Message, internal: datetime | None) -> str | None:
    try:
        when = parsedate_to_datetime(str(msg.get("Date") or ""))
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        return to_iso(when.astimezone(UTC))
    except (TypeError, ValueError, IndexError):
        return to_iso(internal) if internal else None

def parse_mail(raw: bytes, *, uid: int, uidvalidity: int, internal: datetime | None = None,
               truncated: bool = False) -> MailRecord:
    msg = email.message_from_bytes(raw)
    body, attachments = extract_body(msg)
    cut = len(body) > BODY_MAX
    return MailRecord(
        uidvalidity=uidvalidity, uid=uid,
        message_id=(_header(msg, "Message-ID") or "").strip("<> ") or None,
        from_addr=_header(msg, "From"), to_addr=_header(msg, "To"), cc_addr=_header(msg, "Cc"),
        subject=_header(msg, "Subject"), date=_date(msg, internal),
        body_text=body[:BODY_MAX], body_truncated=cut or truncated, attachments=attachments,
        list_id=_header(msg, "List-Id"), list_unsubscribe=_header(msg, "List-Unsubscribe"),
    )

def guess_course_id(store: Store, rec: MailRecord) -> int | None:
    """Konu (sonra gönderen adı) içindeki ders kodu depodaki bir derse uyuyorsa onun id'si.

    Yalnızca depoda olan kodlar sayılır; böylece "RE 123" gibi rastlantılar ders sanılmaz.
    """
    known = {row["code"]: row["id"] for row in store.conn.execute(
        "SELECT code, MIN(id) AS id FROM courses WHERE code IS NOT NULL GROUP BY code")}
    if not known:
        return None
    for text in (rec.subject, rec.from_addr):
        for m in COURSE_CODE_RE.finditer((text or "").upper()):
            code = f"{m.group(1)} {m.group(2)}"
            if code in known:
                return int(known[code])
    return None

_UID_RE = re.compile(rb"\bUID (\d+)")
_INTERNAL_RE = re.compile(rb'INTERNALDATE "([^"]+)"')
_SIZE_RE = re.compile(rb"RFC822\.SIZE (\d+)")

def _fetch_parts(data: list[Any]) -> Iterator[tuple[int, datetime | None, int | None, bytes]]:
    for item in data:
        if not isinstance(item, tuple) or len(item) < 2:
            continue
        meta, raw = item[0], item[1]
        m = _UID_RE.search(meta)
        if not m or not isinstance(raw, bytes):
            continue
        internal = None
        im = _INTERNAL_RE.search(meta)
        if im:
            parsed = imaplib.Internaldate2tuple(b'INTERNALDATE "' + im.group(1) + b'"')
            if parsed is not None:
                internal = datetime.fromtimestamp(time.mktime(parsed), UTC)
        sm = _SIZE_RE.search(meta)
        yield int(m.group(1)), internal, int(sm.group(1)) if sm else None, raw

# -- connector ----------------------------------------------------------------------------------------

class MailConnector:
    name = SOURCE

    def __init__(self, address: str, password: str, *, host: str, port: int,
                 imap_factory: ImapFactory | None = None, folder: str = FOLDER) -> None:
        self.address = address
        self._password = password
        self.host = host
        self.port = port
        self.imap_factory = imap_factory
        self.folder = folder

    def _connect(self) -> imaplib.IMAP4:
        factory = self.imap_factory or IMAP_FACTORY
        try:
            conn = factory(self.host, self.port)
        except (OSError, imaplib.IMAP4.error):
            raise MailError("connect") from None
        try:
            conn.login(imap_login_name(self.address), self._password)
        except imaplib.IMAP4.error:
            _logout(conn)
            raise MailError("login") from None
        except OSError:
            raise MailError("connect") from None
        return conn

    def health(self) -> Health:
        try:
            conn = self._connect()
        except MailError as exc:
            return Health(ok=False, summary=exc.code)
        _logout(conn)
        return Health(ok=True, summary="ok")

    def sync(self, ctx: SyncContext) -> SyncResult:
        store = ctx.store
        started = ctx.clock()
        baseline = not store.has_successful_run(SOURCE)
        with store.transaction():
            run_id = store.start_run(SOURCE, to_iso(started), baseline=baseline)
        counts = {"new": 0, "seen": 0, "fetched": 0, "pending": 0}
        errors: list[str] = []
        requests = 0
        try:
            conn = self._connect()
        except MailError as exc:
            errors.append(exc.code)
        else:
            try:
                requests = self._sync_folder(_ReadOnly(conn), store, ctx, counts)
            except MailError as exc:
                errors.append(exc.code)
            except (imaplib.IMAP4.error, OSError):
                errors.append("fetch")
            finally:
                _logout(conn)
        ok = not errors
        with store.transaction():
            store.finish_run(run_id, to_iso(ctx.clock()), ok=ok, errors=errors, counts=counts, requests=requests)
        if errors:
            log.warning("mail sync: %s", ", ".join(errors))
        return SyncResult(source=SOURCE, ok=ok, baseline=baseline, requests=requests,
                          counts=counts, errors=errors)

    def _sync_folder(self, imap: _ReadOnly, store: Store, ctx: SyncContext, counts: dict[str, int]) -> int:
        requests = 1
        uidvalidity = imap.examine(self.folder)
        prev_validity = store.get_meta(META_UIDVALIDITY)
        last_uid = int(store.get_meta(META_LAST_UID) or 0)
        if prev_validity != str(uidvalidity):
            last_uid = 0
        if last_uid:
            typ, data = imap.uid("SEARCH", None, "UID", f"{last_uid + 1}:*")
        else:
            since = (ctx.clock() - timedelta(days=FIRST_SYNC_DAYS)).strftime("%d-%b-%Y")
            typ, data = imap.uid("SEARCH", None, "SINCE", since)
        requests += 1
        if typ != "OK":
            raise MailError("search")
        uids = sorted({int(u) for u in (data[0] or b"").split()} if data else set())
        uids = [u for u in uids if u > last_uid]   # "n:*" en büyük UID'yi hep döndürür
        counts["pending"] = max(0, len(uids) - MAX_PER_SYNC)
        uids = uids[:MAX_PER_SYNC]

        with store.transaction():
            store.set_meta(META_UIDVALIDITY, str(uidvalidity))
            if not last_uid:
                store.set_meta(META_LAST_UID, "0")
        for i in range(0, len(uids), BATCH):
            chunk = uids[i:i + BATCH]
            typ, data = imap.uid("FETCH", ",".join(map(str, chunk)),
                                 f"(UID INTERNALDATE RFC822.SIZE BODY.PEEK[]<0.{FETCH_MAX}>)")
            requests += 1
            if typ != "OK":
                raise MailError("fetch")
            now = to_iso(ctx.clock())
            with store.transaction():
                for uid, internal, size, raw in _fetch_parts(data):
                    rec = parse_mail(raw, uid=uid, uidvalidity=uidvalidity, internal=internal,
                                     truncated=size is not None and size > len(raw))
                    created = store.upsert_mail(rec, guess_course_id(store, rec), now)
                    counts["new" if created else "seen"] += 1
                    counts["fetched"] += 1
                store.set_meta(META_LAST_UID, str(max(chunk)))
        return requests

def _logout(conn: imaplib.IMAP4) -> None:
    try:
        conn.logout()
    except (imaplib.IMAP4.error, OSError):
        pass

