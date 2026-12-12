"""`odtu doctor --probe`: izinli fonksiyonları birer kez, en küçük parametreyle dener.

Çıktı yalnızca ok/errorcode, kayıt sayısı ve uyarı sayısıdır. Yanıt içeriği
(ders adı, ID, başlık, açıklama) hiçbir yere basılmaz ya da loglanmaz; ID'ler
yalnızca bağımlı bir sonraki çağrıya parametre olarak geçer.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from odtu_asistan.connectors import moodle_functions
from odtu_asistan.connectors.moodle import (
    MoodleAPIError,
    MoodleClient,
    MoodleError,
)

PAUSE_SECONDS = 0.3

# Site'ta açık ama okuma listesinde olmayan fonksiyonlar çağrılmaz, nedeniyle atlanır.
NOT_READABLE_REASONS = {
    "mod_forum_get_discussion_posts": "okuma listesinde değil (okundu işareti doğrulanmadı)",
    "core_course_check_updates": "okuma listesinde değil (sync kullanmıyor)",
    "core_calendar_get_calendar_upcoming_view": "okuma listesinde değil (adı _view ile bitiyor)",
}
WEEK_SECONDS = 7 * 24 * 3600


@dataclass(frozen=True)
class ProbeResult:
    function: str
    status: str  # "ok" | "error" | "skipped"
    errorcode: str | None = None
    count: str | None = None  # "12", "3 bölüm / 40 modül", "1 nesne"
    warnings: int = 0
    reason: str | None = None  # atlanma nedeni (içerik değil, sabit metin)


def _len(data: Any, key: str) -> int:
    if isinstance(data, Mapping):
        value = data.get(key)
        return len(value) if isinstance(value, list) else 0
    return 0


def _warnings(data: Any) -> int:
    if isinstance(data, Mapping) and isinstance(data.get("warnings"), list):
        return len(data["warnings"])
    return 0


def _ids(items: Any, key: str = "id") -> list[int]:
    if not isinstance(items, list):
        return []
    return [int(i[key]) for i in items if isinstance(i, Mapping) and key in i]


class Prober:
    def __init__(
        self,
        client: MoodleClient,
        available: frozenset[str],
        userid: int,
        *,
        now: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.client = client
        self.available = available
        self.userid = userid
        self._now = now or time.time
        self._sleep = sleep or time.sleep
        self._called: set[str] = set()
        self.results: list[ProbeResult] = []

    # -- yardımcılar ------------------------------------------------------

    def _call(self, fn: str, count: Callable[[Any], str], **params: Any) -> Any | None:
        """fn'yi en fazla bir kez çağırır, sonucu kaydeder; ham veriyi yalnızca
        bağımlı adımlar için döndürür."""
        if fn in self._called:
            raise RuntimeError(f"{fn} iki kez çağrılmaya çalışıldı")
        self._called.add(fn)
        if self.results:
            self._sleep(PAUSE_SECONDS)
        try:
            data = self.client.call(fn, **params)
        except MoodleAPIError as exc:
            self.results.append(ProbeResult(fn, "error", errorcode=exc.errorcode))
            return None
        except MoodleError as exc:
            self.results.append(ProbeResult(fn, "error", errorcode=exc.errorcode or "transport"))
            return None
        self.results.append(ProbeResult(fn, "ok", count=count(data), warnings=_warnings(data)))
        return data

    def _skip(self, fn: str, reason: str) -> None:
        self.results.append(ProbeResult(fn, "skipped", reason=reason))

    def _has(self, fn: str) -> bool:
        """Site'ta açık ve okuma listesinde mi? Açık ama listede değilse atlandı yazar."""
        if fn not in self.available:
            return False
        if not moodle_functions.is_readable(fn):
            self._skip(fn, NOT_READABLE_REASONS.get(fn, "okuma listesinde değil"))
            return False
        return True

    # -- prob sırası ------------------------------------------------------

    def run(self) -> list[ProbeResult]:
        now = int(self._now())

        course_ids: list[int] = []
        fn = "core_enrol_get_users_courses"
        if self._has(fn):
            data = self._call(fn, lambda d: str(len(d)) if isinstance(d, list) else "1 nesne",
                              userid=self.userid)
            course_ids = _ids(data)
        first = course_ids[:1]

        fn = "core_course_get_contents"
        if self._has(fn):
            if first:
                def count_contents(d: Any) -> str:
                    sections = d if isinstance(d, list) else []
                    modules = sum(len(s.get("modules") or []) for s in sections if isinstance(s, Mapping))
                    return f"{len(sections)} bölüm / {modules} modül"
                self._call(fn, count_contents, courseid=first[0])
            else:
                self._skip(fn, "kurs ID'si yok")

        assign_ids: list[int] = []
        fn = "mod_assign_get_assignments"
        if self._has(fn):
            if course_ids:
                def count_assign(d: Any) -> str:
                    courses = d.get("courses") if isinstance(d, Mapping) else None
                    total = sum(len(c.get("assignments") or []) for c in courses or [] if isinstance(c, Mapping))
                    return f"{total} ödev / {len(courses or [])} kurs"
                data = self._call(fn, count_assign, courseids=course_ids)
                if isinstance(data, Mapping):
                    for c in data.get("courses") or []:
                        if isinstance(c, Mapping):
                            assign_ids.extend(_ids(c.get("assignments")))
            else:
                self._skip(fn, "kurs ID'si yok")

        fn = "mod_assign_get_submission_status"
        if self._has(fn):
            if assign_ids:
                self._call(fn, lambda d: "1 nesne", assignid=assign_ids[0])
            else:
                self._skip(fn, "ödev bulunamadı")

        forum_id: int | None = None
        fn = "mod_forum_get_forums_by_courses"
        if self._has(fn):
            if first:
                data = self._call(fn, lambda d: str(len(d)) if isinstance(d, list) else "1 nesne",
                                  courseids=first)
                if isinstance(data, list):
                    forums = [f for f in data if isinstance(f, Mapping) and "id" in f]
                    news = [f for f in forums if f.get("type") == "news"]
                    pick = (news or forums)[:1]
                    forum_id = int(pick[0]["id"]) if pick else None
            else:
                self._skip(fn, "kurs ID'si yok")

        fn = "mod_forum_get_forum_discussions"
        if self._has(fn):
            if forum_id is not None:
                self._call(fn, lambda d: str(_len(d, "discussions")),
                           forumid=forum_id, page=0, perpage=10)
            else:
                self._skip(fn, "forum bulunamadı")

        self._has("mod_forum_get_discussion_posts")  # okuma listesinde değil → atlandı

        fn = "core_calendar_get_action_events_by_timesort"
        if self._has(fn):
            self._call(fn, lambda d: str(_len(d, "events")), timesortfrom=now, limitnum=10)

        fn = "core_course_get_updates_since"
        if self._has(fn):
            if first:
                self._call(fn, lambda d: str(_len(d, "instances")),
                           courseid=first[0], since=now - WEEK_SECONDS)
            else:
                self._skip(fn, "kurs ID'si yok")

        self._has("core_course_check_updates")  # okuma listesinde değil → atlandı

        for fn, key in (
            ("mod_resource_get_resources_by_courses", "resources"),
            ("mod_folder_get_folders_by_courses", "folders"),
            ("mod_url_get_urls_by_courses", "urls"),
            ("mod_page_get_pages_by_courses", "pages"),
            ("mod_quiz_get_quizzes_by_courses", "quizzes"),
        ):
            if self._has(fn):
                if first:
                    self._call(fn, lambda d, k=key: str(_len(d, k)), courseids=first)
                else:
                    self._skip(fn, "kurs ID'si yok")

        fn = "core_course_get_enrolled_courses_by_timeline_classification"
        if self._has(fn):
            self._call(fn, lambda d: str(_len(d, "courses")), classification="inprogress")

        self._has("core_calendar_get_calendar_upcoming_view")  # okuma listesinde değil → atlandı

        return self.results
