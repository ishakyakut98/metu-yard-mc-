"""Log ayarı ve maskeleme.

Kural: URL sorgu parametrelerinin değerleri, Authorization/Cookie başlıkları ve
bilinen gizli alanlar log'a, hata mesajına ya da ekrana açık yazılmaz.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

MASK = "***"

# Değeri her bağlamda maskelenecek anahtarlar (form gövdesi, JSON, query).
SECRET_KEYS = (
    "wstoken",
    "token",
    "privatetoken",
    "password",
    "passwd",
    "secret",
    "key",
    "authtoken",
    "userprivateaccesskey",
    "sesskey",
    "api_key",
)

# URL içindeki sorgu dizisi: '?' ile başlar, boşluk/tırnak/'#'e kadar sürer.
_QUERY_RE = re.compile(r"\?([^\s\"'#<>]+)")
_PAIR_RE = re.compile(r"([^&=]+)=([^&]*)")
# Authorization: Bearer xxx / Cookie: a=b; c=d / Set-Cookie
_HEADER_RE = re.compile(
    r"(?i)\b(authorization|proxy-authorization|cookie|set-cookie)(\s*[:=]\s*)([^\r\n,}]+)"
)
# key=value ya da "key": "value" biçimleri (URL dışı bağlamlar)
_KV_RE = re.compile(
    r"(?i)(?P<k>\b(?:" + "|".join(SECRET_KEYS) + r")\b)(?P<sep>[\"']?\s*[:=]\s*[\"']?)(?P<v>[^\s&\"',}]+)"
)


def _mask_query(match: re.Match[str]) -> str:
    query = match.group(1)
    masked = _PAIR_RE.sub(lambda m: f"{m.group(1)}={MASK}", query)
    return "?" + masked


def redact(text: str) -> str:
    """Metindeki gizli olabilecek değerleri maskeler. İdempotenttir."""
    if not text:
        return text
    out = _QUERY_RE.sub(_mask_query, text)
    out = _HEADER_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", out)
    out = _KV_RE.sub(lambda m: f"{m.group('k')}{m.group('sep')}{MASK}", out)
    return out


class RedactingFilter(logging.Filter):
    """Her log kaydını biçimlendirip maskeler; argümanlar da maskelenmiş olur."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except (TypeError, ValueError):  # biçim hatası: ham mesajı yine de maskele
            message = str(record.msg)
        record.msg = redact(message)
        record.args = None
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


_configured = False


def setup_logging(level: int = logging.WARNING) -> None:
    """Root logger'a maskeleyen bir handler kurar. Birden çok çağrı güvenlidir."""
    global _configured
    root = logging.getLogger()
    root.setLevel(level)
    if _configured:
        return
    handler = logging.StreamHandler()
    # Handler kendi seviyesini taşır: dosya handler'ı root'u INFO'ya indirince ekran sessiz kalır.
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactingFilter())
    root.addHandler(handler)
    # httpx/httpcore kendi logger'larında URL basar; onlara da filtre tak.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).addFilter(RedactingFilter())
    _configured = True


def add_file_handler(path: Path, level: int = logging.INFO) -> logging.Handler:
    """Maskeleyen, döndürülen (1 MB × 3) bir dosya handler'ı ekler. Arka plan sync içindir."""
    from logging.handlers import RotatingFileHandler

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handler = RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactingFilter())
    root = logging.getLogger()
    root.addHandler(handler)
    if root.level > level:
        root.setLevel(level)
    # Her HTTP isteği için satır basmasınlar; hatalar yine görünür.
    for name in ("httpx", "httpcore"):
        if logging.getLogger(name).level < logging.WARNING:  # NOTSET (0) dahil
            logging.getLogger(name).setLevel(logging.WARNING)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return handler
