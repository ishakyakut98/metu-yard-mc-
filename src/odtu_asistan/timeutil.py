"""Zaman yardımcıları. Saklama her zaman UTC ISO-8601 ('Z' sonekli), gösterim yerel saat."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

Clock = Callable[[], datetime]


def utc_now() -> datetime:
    return datetime.now(UTC)


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("naive datetime saklanmaz; UTC verin")
    return dt.astimezone(UTC).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def from_iso(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


def epoch_to_iso(value: object) -> str | None:
    """Moodle epoch saniyesi → ISO. 0, None ve geçersiz değerler 'yok' (None) sayılır."""
    try:
        seconds = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    return to_iso(datetime.fromtimestamp(seconds, UTC))


def to_local(text: str | None, tz: str = "Europe/Istanbul") -> datetime | None:
    if not text:
        return None
    return from_iso(text).astimezone(ZoneInfo(tz))
