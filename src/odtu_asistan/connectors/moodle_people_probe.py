"""`odtu doctor --people`: katılımcı, profil ve arama yanıtlarının yalnızca şekli.

Adım 4'ün kapısı: roster'da hangi alanların saklanacağı bu çıktıya bakılarak
seçilir (`moodle_people.ROSTER_FIELDS`). Kurallar `doctor --shapes` ile aynı:
anahtar adı, tür ve bulunma oranı basılır; hiçbir değer basılmaz, saklanmaz ya
da loglanmaz. Kişi id'leri yalnızca sonraki çağrıya parametre olarak geçer.

Katılımcı alanları rol türüne göre ayrı kovalarda toplanır (kadro / öğrenci /
ben), çünkü Moodle e-posta gibi alanları role göre gizleyip gösterebilir.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from odtu_asistan.connectors.moodle import MoodleClient, MoodleError
from odtu_asistan.connectors.moodle_people import ENROLLED_FN, STAFF_ROLES
from odtu_asistan.connectors.moodle_shapes import Shape
from odtu_asistan.store.repo import extract_course_code

PAUSE_SECONDS = 0.3
SEARCH_USERS_PERPAGE = 5

PROBE_FUNCTIONS: tuple[str, ...] = (
    ENROLLED_FN,
    "core_user_get_course_user_profiles",
    "core_message_get_member_info",
    "core_enrol_search_users",
    "core_search_get_search_areas_list",
    "core_search_get_results",
)


def _kind(user: Mapping[str, Any], self_id: int) -> str:
    if int(user.get("id") or 0) == self_id:
        return "ben"
    roles = user.get("roles")
    shortnames = {str(r.get("shortname")) for r in roles if isinstance(r, Mapping)} if isinstance(roles, list) else set()
    return "kadro" if shortnames & STAFF_ROLES else "öğrenci"


@dataclass
class Section:
    """Bir fonksiyonun çağrı sayıları ve kova başına birleşik şekil."""

    function: str
    calls: int = 0
    errors: Counter[str] = field(default_factory=Counter)
    skipped: str | None = None
    buckets: dict[str, Shape] = field(default_factory=dict)
    bucket_counts: Counter[str] = field(default_factory=Counter)

    def add(self, bucket: str, value: Any) -> None:
        self.buckets.setdefault(bucket, Shape()).add(value)
        self.bucket_counts[bucket] += 1

    def render(self) -> Iterator[str]:
        if self.skipped:
            yield f"{self.function}  (atlandı: {self.skipped})"
            return
        ok = self.calls - sum(self.errors.values())
        head = f"{self.function}  ({self.calls} çağrı, {ok} başarılı"
        if self.errors:
            head += ", hatalar: " + ", ".join(f"{c}×{n}" for c, n in sorted(self.errors.items()))
        yield head + ")"
        for bucket in sorted(self.buckets):
            shape = self.buckets[bucket]
            yield f"  [{bucket}] {self.bucket_counts[bucket]} nesne: {shape.describe()}"
            yield from shape.render(2)


class PeopleProbe:
    def __init__(
        self,
        client: MoodleClient,
        userid: int,
        available: frozenset[str],
        *,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.client = client
        self.userid = userid
        self.available = available
        self._sleep = sleep or time.sleep
        self._requests = 0
        self.sections: dict[str, Section] = {fn: Section(fn) for fn in PROBE_FUNCTIONS}

    def _raw(self, fn: str, **params: Any) -> Any | None:
        if self._requests:
            self._sleep(PAUSE_SECONDS)
        self._requests += 1
        return self.client.call(fn, **params)

    def _call(self, fn: str, **params: Any) -> Any | None:
        sec = self.sections[fn]
        if fn not in self.available:
            sec.skipped = "token'da yok"
            return None
        sec.calls += 1
        try:
            return self._raw(fn, **params)
        except MoodleError as exc:
            sec.errors[exc.errorcode or "transport"] += 1
            return None

    def run(self) -> list[Section]:
        try:
            courses = self._raw("core_enrol_get_users_courses", userid=self.userid)
        except MoodleError:
            courses = None
        course_rows = [c for c in courses or [] if isinstance(c, Mapping) and "id" in c]
        course_ids = [int(c["id"]) for c in course_rows]

        # 1) Tüm dersler, userfields seçeneği yok → Moodle'ın verdiği bütün alanlar.
        staff_pick: tuple[int, int] | None = None     # (userid, courseid)
        student_pick: tuple[int, int] | None = None
        for cid in course_ids:
            users = self._call(ENROLLED_FN, courseid=cid)
            for u in users if isinstance(users, list) else []:
                if not isinstance(u, Mapping):
                    continue
                kind = _kind(u, self.userid)
                self.sections[ENROLLED_FN].add(kind, u)
                uid = int(u.get("id") or 0)
                if kind == "kadro" and staff_pick is None and uid:
                    staff_pick = (uid, cid)
                elif kind == "öğrenci" and student_pick is None and uid:
                    student_pick = (uid, cid)

        if not course_ids:
            return list(self.sections.values())
        first = course_ids[0]

        # 2) Tek kişi profili: ben + bir kadro + bir öğrenci, tek istekte.
        targets = [("ben", (self.userid, first))]
        if staff_pick:
            targets.append(("kadro", staff_pick))
        if student_pick:
            targets.append(("öğrenci", student_pick))
        fn = "core_user_get_course_user_profiles"
        data = self._call(fn, userlist=[{"userid": u, "courseid": c} for _, (u, c) in targets])
        for profile in data if isinstance(data, list) else []:
            if isinstance(profile, Mapping):
                pid = int(profile.get("id") or 0)
                bucket = next((k for k, (u, _) in targets if u == pid), "?")
                self.sections[fn].add(bucket, profile)

        # 3) Mesajlaşma üye bilgisi: yalnızca bir kadro üyesi.
        if staff_pick:
            fn = "core_message_get_member_info"
            data = self._call(fn, referenceuserid=self.userid, userids=[staff_pick[0]])
            for m in data if isinstance(data, list) else []:
                self.sections[fn].add("kadro", m)

        # 4) Katılımcı arama (web'deki katılımcı arama kutusu).
        fn = "core_enrol_search_users"
        data = self._call(fn, courseid=first, search="a", searchanywhere=True, page=0,
                          perpage=SEARCH_USERS_PERPAGE)
        for u in data if isinstance(data, list) else []:
            if isinstance(u, Mapping):
                self.sections[fn].add(_kind(u, self.userid), u)

        # 5) Genel arama: önce alan listesi, sonra derslerimle sınırlı sabit bir sorgu.
        fn = "core_search_get_search_areas_list"
        data = self._call(fn)
        if data is not None:
            self.sections[fn].add("yanıt", data)
        c0 = course_rows[0]
        query = extract_course_code(str(c0.get("shortname") or ""), str(c0.get("fullname") or "")) \
            or str(c0.get("shortname") or "") or "ders"
        fn = "core_search_get_results"
        data = self._call(fn, query=query, filters={"courseids": course_ids}, page=0)
        if data is not None:
            self.sections[fn].add("yanıt", data)

        return list(self.sections.values())

    @property
    def request_count(self) -> int:
        return self._requests
