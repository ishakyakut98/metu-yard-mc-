"""Taslağı okul sunucusundaki Drafts klasörüne yazar (madde 22). Mail GÖNDERMEZ.

Okuyan connector (connectors/mail.py, `_ReadOnly`) bundan ayrıdır ve dokunulmaz. Bu modül ayrı bir IMAP
bağlantısında yalnızca tek bir yazma komutu çalıştırır: `APPEND <Drafts> (\\Draft) <mesaj>`. STORE, COPY,
MOVE, EXPUNGE, SELECT ve SMTP yoktur; `_AppendOnly` başka komut geçirmez. Taslak, kullanıcının mail
istemcisinde (Outlook/webmail) "Taslaklar"da görünür; göndermek kullanıcının işidir.

Varsayılan kapalı: `[mail] server_drafts = true` olmadan hiç çağrılmaz.
Yanıt başlıkları: `In-Reply-To` yanıtlanan mailin Message-ID'si, `References` aynı Message-ID.
"""

from __future__ import annotations

import imaplib
import time
from collections.abc import Callable
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any

from odtu_asistan.config import imap_login_name
from odtu_asistan.connectors.mail import IMAP_FACTORY, MailError, _logout

ImapFactory = Callable[[str, int], imaplib.IMAP4]


class _AppendOnly:
    """IMAP bağlantısının yalnızca APPEND yapan yüzü."""

    def __init__(self, conn: imaplib.IMAP4) -> None:
        self._conn = conn

    def append(self, folder: str, message: bytes) -> None:
        typ, _ = self._conn.append(folder, r"(\Draft)", imaplib.Time2Internaldate(time.time()), message)
        if typ != "OK":
            raise MailError("append")

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(f"taslak bağlantısı: {name} izinli değil (yalnızca APPEND)")


def build_message(*, sender: str, to: str | None, subject: str, body: str,
                  in_reply_to: str | None) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = sender
    if to:
        msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2] or None)
    if in_reply_to:
        ref = in_reply_to if in_reply_to.startswith("<") else f"<{in_reply_to}>"
        msg["In-Reply-To"] = ref
        msg["References"] = ref
    msg.set_content(body)
    return msg


def append_draft(address: str, password: str, message: EmailMessage, *, host: str, port: int,
                 folder: str = "Drafts", imap_factory: ImapFactory | None = None) -> None:
    factory = imap_factory or IMAP_FACTORY
    try:
        conn = factory(host, port)
    except (OSError, imaplib.IMAP4.error):
        raise MailError("connect") from None
    try:
        try:
            conn.login(imap_login_name(address), password)
        except imaplib.IMAP4.error:
            raise MailError("login") from None
        try:
            _AppendOnly(conn).append(folder, message.as_bytes())
        except (imaplib.IMAP4.error, OSError):
            raise MailError("append") from None
    finally:
        _logout(conn)
