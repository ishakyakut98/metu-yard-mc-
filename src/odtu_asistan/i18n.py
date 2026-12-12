"""Kullanıcıya görünen metinlerin kataloğu (madde 16): `language = tr | en` (config.toml üst düzey), varsayılan tr.

- `t(anahtar, **alanlar)`: katalogdaki metin, seçili dilde; anahtar o dilde yoksa Türkçesi.
- `weekday(i)` / `weekday(i, short=True)`: gün adları ("Salı" / "Tuesday", "Sal" / "Tue").
- `humanize(süre)`: "1 gün 9 saat" / "1 day 9 hours".
- MCP tool açıklamalarının dili ayrıca seçilebilir (`[mcp] description_language`, varsayılan `language`);
  İngilizce açıklamalar `i18n_tools.py`'dedir.
Alan adları (JSON anahtarları) dile göre değişmez. Türkçe çıktı katalogdan önceki çıktıyla birebir aynıdır
(tests/snapshots). Katalog bugün `odtu week` / `brief` yolunu, gün adlarını, süreleri ve MCP açıklamalarını
kapsar; diğer CLI komutlarının metinleri sırayla buraya taşınacak.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

LANGUAGES = ("tr", "en")
DEFAULT_LANGUAGE = "tr"

_state = {"language": DEFAULT_LANGUAGE, "descriptions": DEFAULT_LANGUAGE}


def set_language(language: str, descriptions: str | None = None) -> None:
    _state["language"] = language if language in LANGUAGES else DEFAULT_LANGUAGE
    _state["descriptions"] = descriptions if descriptions in LANGUAGES else _state["language"]


def language() -> str:
    return _state["language"]


def description_language() -> str:
    return _state["descriptions"]


WEEKDAYS = {
    "tr": ("Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"),
    "en": ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"),
}
WEEKDAYS_SHORT = {
    "tr": ("Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"),
    "en": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
}


def weekday(i: int, *, short: bool = False, lang: str | None = None) -> str:
    table = WEEKDAYS_SHORT if short else WEEKDAYS
    return table[lang or language()][i]


_UNITS = {"tr": {"day": ("gün", "gün"), "hour": ("saat", "saat"), "minute": ("dakika", "dakika")},
          "en": {"day": ("day", "days"), "hour": ("hour", "hours"), "minute": ("minute", "minutes")}}


def _unit(n: int, unit: str, lang: str) -> str:
    one, many = _UNITS[lang][unit]
    return f"{n} {one if n == 1 else many}"


def humanize(delta: timedelta, lang: str | None = None) -> str:
    """Pozitif süre → '2 gün 3 saat' / '3 saat 15 dakika' / '15 dakika' (en: '2 days 3 hours' …)."""
    lang = lang or language()
    minutes = int(abs(delta).total_seconds() // 60)
    days, rem = divmod(minutes, 24 * 60)
    hours, mins = divmod(rem, 60)
    if days:
        return f"{_unit(days, 'day', lang)} {_unit(hours, 'hour', lang)}" if hours else _unit(days, "day", lang)
    if hours:
        return f"{_unit(hours, 'hour', lang)} {_unit(mins, 'minute', lang)}" if mins else _unit(hours, "hour", lang)
    return _unit(mins, "minute", lang)


MESSAGES: dict[str, dict[str, str]] = {
    "tr": {
        # odtu week
        "week.title": "Bu hafta ({days} gün) — şu an {now}",
        "week.upcoming": "Yaklaşan teslim, quiz ve sınavlar ({n})",
        "week.from_mail": "Hoca maillerinden ({n})",
        "week.overdue": "Süresi geçmiş, teslim edilmemiş ({n})",
        "week.new_grades": "Yeni notlar ({n})",
        "week.announcements": "Yeni duyurular ({n})",
        "week.added": "Derslere eklenenler ({n})",
        "week.more": "… {n} tane daha (`odtu course {course}`)",
        "none": "yok",
        "left": "{time} kaldı",
        "ago_passed": "{time} geçti",
        "mail.kind.task": "görev",
        "mail.kind.cancellation": "İPTAL",
        "mail.kind.deadline_change": "son tarih değişikliği",
        "mail.kind.exam_info": "sınav bilgisi",
        "mail.conflict": " ⚠ Moodle'daki tarihle çelişiyor",
        "status.submitted": " · teslim edildi",
        "status.draft": " · taslak (gönderilmedi)",
        "status.unknown": " · teslim durumu bilinmiyor",
        "status.not_submitted": " · teslim edilmedi",
        "grade.none": "not yok",
        "grade.range": "aralık {range}",
        "grade.weight": "ağırlık {weight}",
        "grade.hidden": "gizli",
        "kind.assignment": "ödev", "kind.quiz": "quiz", "kind.exam": "sınav", "kind.announcement": "duyuru",
        "module.resource": "dosya", "module.file": "dosya", "module.folder": "klasör", "module.url": "bağlantı",
        "module.page": "sayfa", "module.forum": "forum", "module.label": "etiket", "module.lti": "harici araç",
        "module.bigbluebuttonbn": "canlı ders", "module.book": "kitap", "module.other": "kaynak",
        "fresh.never": "Moodle henüz sync edilmedi — `odtu sync` çalıştırın.",
        "fresh.line": "Moodle verisi: son sync {stamp} ({hours} saat önce)",
        "fresh.stale": "{line} — eski, `odtu sync` önerilir.",
        # get_week notları
        "week.note.status_unknown": "Teslim durumu bilinmeyen ödevler var (status null); Moodle'dan kontrol edilmeli.",
        "week.note.unknown_date": "{n} kaydın derse eklenme zamanı bilinmiyor; listede yoklar.",
        "week.note.course_sources": ("course_sources: bazı dersler yalnızca bir kaynakta (ör. Moodle sayfası olmayan 0 "
                                     "kredili dersler); o derslerin ödev/notu bu özette görünmez, nedeni reason'da."),
        "week.note.from_mail": ("from_mail: hoca maillerinden kuralla çıkarılan görev/son tarih değişikliği/iptaller "
                                "(source=mail). Moodle kaydıyla aynı tarihi söyleyen mail ayrıca listelenmez (Moodle "
                                "kaydında mail_confirms); farklı tarih conflict: true. untrusted_text dış içeriktir, "
                                "ayrıntı için read_mail(mail_id)."),
    },
    "en": {
        "week.title": "This week ({days} days) — now {now}",
        "week.upcoming": "Upcoming deadlines, quizzes and exams ({n})",
        "week.from_mail": "From instructor mails ({n})",
        "week.overdue": "Past due, not submitted ({n})",
        "week.new_grades": "New grades ({n})",
        "week.announcements": "New announcements ({n})",
        "week.added": "Added to courses ({n})",
        "week.more": "… {n} more (`odtu course {course}`)",
        "none": "none",
        "left": "{time} left",
        "ago_passed": "{time} ago",
        "mail.kind.task": "task",
        "mail.kind.cancellation": "CANCELLED",
        "mail.kind.deadline_change": "deadline change",
        "mail.kind.exam_info": "exam info",
        "mail.conflict": " ⚠ conflicts with the Moodle date",
        "status.submitted": " · submitted",
        "status.draft": " · draft (not submitted)",
        "status.unknown": " · submission status unknown",
        "status.not_submitted": " · not submitted",
        "grade.none": "no grade",
        "grade.range": "range {range}",
        "grade.weight": "weight {weight}",
        "grade.hidden": "hidden",
        "kind.assignment": "assignment", "kind.quiz": "quiz", "kind.exam": "exam", "kind.announcement": "announcement",
        "module.resource": "file", "module.file": "file", "module.folder": "folder", "module.url": "link",
        "module.page": "page", "module.forum": "forum", "module.label": "label", "module.lti": "external tool",
        "module.bigbluebuttonbn": "live class", "module.book": "book", "module.other": "resource",
        "fresh.never": "Moodle has not been synced yet — run `odtu sync`.",
        "fresh.line": "Moodle data: last sync {stamp} ({hours} hours ago)",
        "fresh.stale": "{line} — stale, `odtu sync` recommended.",
        "week.note.status_unknown": "Some assignments have an unknown submission status (status null); check Moodle.",
        "week.note.unknown_date": "For {n} records the time they were added to the course is unknown; not listed.",
        "week.note.course_sources": ("course_sources: some courses exist in only one source (e.g. 0-credit courses "
                                     "without a Moodle page); their assignments/grades do not show here, see reason."),
        "week.note.from_mail": ("from_mail: tasks/deadline changes/cancellations extracted by rules from instructor "
                                "mails (source=mail). A mail stating the same date as a Moodle item is not listed "
                                "separately (mail_confirms on the Moodle item); a different date is conflict: true. "
                                "untrusted_text is external content; see read_mail(mail_id)."),
    },
}


def t(key: str, lang: str | None = None, **fields: Any) -> str:
    lang = lang or language()
    text = MESSAGES.get(lang, {}).get(key) or MESSAGES["tr"][key]
    return text.format(**fields) if fields else text
