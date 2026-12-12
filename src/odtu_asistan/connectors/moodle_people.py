"""Ders katılımcıları: tam liste (roster), rol sayıları ve öğretim kadrosu.

Karar geçmişi:
- 2026-11-10 (Adım 3): yalnızca kadronun adı tutulur, öğrenciler sayılır.
- 2026-11-10 (Adım 4): Kemal kararı değiştirdi. Moodle'ın öğrenciye zaten
  gösterdiği katılımcı bilgisi (GUI'deki "Katılımcılar" sayfası) lokal depoda
  tutulur ve agent'a açıktır. Alanlar `doctor --people` çıktısına bakılarak
  seçildi (`ROSTER_FIELDS`); tercihler, profil resmi ve kullanıcı adı alınmaz.

`STAFF_ROLES` artık gizlilik kapısı değil, sınıflandırmadır: kadro/öğrenci
ayrımı, `courses.instructor` ve `course_staff` bundan türer. Tanınmayan bir rol
(Bilkent'e özel yeni bir rol) `doctor --roles` çıktısında işaretlenir.
"""

from __future__ import annotations

import html
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from odtu_asistan.connectors.moodle import MoodleClient, MoodleError
from odtu_asistan.text import html_to_text
from odtu_asistan.timeutil import epoch_to_iso

ENROLLED_FN = "core_enrol_get_enrolled_users"

# Sync'in istediği alanlar (Kemal'in onayı, 2026-11-10; `doctor --people`).
# idnumber ve department Bilkent'te yalnızca kullanıcının kendisinde dolu.
# enrolledcourses: kişinin görünen tüm dersleri (benimle ortak olmayanlar da).
ROSTER_FIELDS: tuple[str, ...] = (
    "id", "fullname", "firstname", "lastname", "email", "city", "country", "department",
    "idnumber", "description", "customfields", "groups", "roles", "enrolledcourses",
    "firstaccess", "lastaccess", "lastcourseaccess",
)
ENROLLED_USERFIELDS: Mapping[str, str] = {"name": "userfields", "value": ",".join(ROSTER_FIELDS)}
# doctor --roles: ad bile istenmez.
ROLE_PROBE_USERFIELDS: Mapping[str, str] = {"name": "userfields", "value": "id,roles"}

# Adı saklanan roller. Moodle'ın standart öğretim rolleri + Bilkent'e özel
# asistan rolü. `doctor --roles` (2026-11-10) 5 derste yalnızca editingteacher,
# teacher, ta_editing ve student gördü.
STAFF_ROLES: frozenset[str] = frozenset({"editingteacher", "teacher", "ta_editing", "manager"})
# Ders sahibi gösterilecek rol (courses.instructor).
INSTRUCTOR_ROLE = "editingteacher"
# Bilinen öğrenci rolleri: yalnızca sayılır.
STUDENT_ROLES: frozenset[str] = frozenset({"student", "guest"})

PAUSE_SECONDS = 0.3


def _role_shortnames(user: Mapping[str, Any]) -> list[str]:
    roles = user.get("roles")
    if not isinstance(roles, list):
        return []
    return [str(r["shortname"]) for r in roles if isinstance(r, Mapping) and r.get("shortname")]


def _role_names(user: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for r in user.get("roles") or []:
        if isinstance(r, Mapping) and r.get("shortname"):
            out[str(r["shortname"])] = str(r.get("name") or r["shortname"])
    return out


@dataclass(frozen=True)
class StaffMember:
    fullname: str
    role: str        # kısa ad, ör. editingteacher
    role_name: str   # Moodle'ın gösterdiği ad, ör. "Teacher"


@dataclass(frozen=True)
class PeopleSummary:
    """Bir dersin rol sayıları + kadrosu (`course_staff`, `courses.instructor` için)."""

    role_counts: dict[str, int] = field(default_factory=dict)
    staff: tuple[StaffMember, ...] = ()

    @property
    def instructors(self) -> list[str]:
        return sorted({s.fullname for s in self.staff if s.role == INSTRUCTOR_ROLE})


def summarize_people(users: Iterable[Any]) -> PeopleSummary:
    """Ham katılımcı listesi → rol sayıları + kadro. Bir kişi birden çok rolde sayılabilir."""
    counts: Counter[str] = Counter()
    staff: dict[tuple[str, str], StaffMember] = {}
    for user in users:
        if not isinstance(user, Mapping):
            continue
        roles = _role_shortnames(user)
        if not roles:
            counts["(rolsüz)"] += 1
            continue
        names = _role_names(user)
        for role in set(roles):
            counts[role] += 1
            if role in STAFF_ROLES and user.get("fullname"):
                key = (str(user["fullname"]), role)
                staff[key] = StaffMember(str(user["fullname"]), role, names.get(role, role))
    ordered = tuple(sorted(staff.values(), key=lambda s: (s.role != INSTRUCTOR_ROLE, s.role, s.fullname)))
    return PeopleSummary(role_counts=dict(sorted(counts.items())), staff=ordered)


@dataclass(frozen=True)
class CustomField:
    shortname: str
    name: str
    value: str          # güvenilmez dış içerik


@dataclass(frozen=True)
class OtherCourse:
    external_id: str
    shortname: str
    fullname: str


@dataclass(frozen=True)
class RosterEntry:
    """Bir derste bir katılımcı. Metin alanları güvenilmez dış içeriktir."""

    userid: int
    fullname: str
    firstname: str | None = None
    lastname: str | None = None
    email: str | None = None
    city: str | None = None
    country: str | None = None
    department: str | None = None
    idnumber: str | None = None
    description: str | None = None
    customfields: tuple[CustomField, ...] = ()
    roles: tuple[tuple[str, str], ...] = ()      # (kısa ad, görünen ad)
    groups: tuple[str, ...] = ()
    courses: tuple[OtherCourse, ...] = ()
    firstaccess: str | None = None
    lastaccess: str | None = None
    lastcourseaccess: str | None = None

    @property
    def kind(self) -> str:
        return person_kind(r for r, _ in self.roles)


def _s(value: Any) -> str | None:
    text = html.unescape(str(value)).strip() if value not in (None, "") else ""
    return text or None


def _html(value: Any) -> str | None:
    return html_to_text(str(value)) or None if value else None


def _access(value: Any) -> str | None:
    # Moodle "hiç girmedi" için 0 döner.
    return epoch_to_iso(value) if isinstance(value, int) and value > 0 else None


def parse_user(user: Mapping[str, Any]) -> RosterEntry | None:
    """core_enrol_get_enrolled_users / core_user_get_course_user_profiles nesnesi → RosterEntry."""
    try:
        uid = int(user.get("id") or 0)
    except (TypeError, ValueError):
        return None
    name = _s(user.get("fullname"))
    if not uid or not name:
        return None
    fields = []
    for f in user.get("customfields") or []:
        if isinstance(f, Mapping) and f.get("shortname"):
            value = _s(f.get("displayvalue")) or _s(f.get("value"))
            if value:
                fields.append(CustomField(str(f["shortname"]), _s(f.get("name")) or str(f["shortname"]),
                                          _html(value) or value))
    groups = sorted({g for g in (_s(x.get("name")) for x in user.get("groups") or [] if isinstance(x, Mapping))
                     if g})
    courses = []
    for c in user.get("enrolledcourses") or []:
        if isinstance(c, Mapping) and c.get("id"):
            courses.append(OtherCourse(str(int(c["id"])), _s(c.get("shortname")) or "",
                                       _s(c.get("fullname")) or ""))
    return RosterEntry(
        userid=uid, fullname=name,
        firstname=_s(user.get("firstname")), lastname=_s(user.get("lastname")),
        email=_s(user.get("email")), city=_s(user.get("city")), country=_s(user.get("country")),
        department=_s(user.get("department")), idnumber=_s(user.get("idnumber")),
        description=_html(user.get("description")),
        customfields=tuple(fields),
        roles=tuple(_role_names(user).items()),
        groups=tuple(groups),
        courses=tuple(courses),
        firstaccess=_access(user.get("firstaccess")),
        lastaccess=_access(user.get("lastaccess")),
        lastcourseaccess=_access(user.get("lastcourseaccess")),
    )


def parse_roster(users: Iterable[Any]) -> list[RosterEntry]:
    out: dict[int, RosterEntry] = {}
    for user in users:
        if isinstance(user, Mapping) and (entry := parse_user(user)) is not None:
            out[entry.userid] = entry
    return list(out.values())


def person_kind(roles: Iterable[str]) -> str:
    """Birden çok rolü olan kişi: kadro rolü varsa kadro."""
    kinds = {role_kind(r) for r in roles}
    for k in ("kadro", "öğrenci", "tanınmayan"):
        if k in kinds:
            return k
    return "tanınmayan"


def role_kind(role: str) -> str:
    if role in STAFF_ROLES:
        return "kadro"
    if role in STUDENT_ROLES:
        return "öğrenci"
    return "tanınmayan"


@dataclass(frozen=True)
class RoleCensus:
    label: str                      # ders kodu ya da kısa adı
    counts: dict[str, int] | None   # None = çağrı başarısız
    errorcode: str | None = None


def role_census(client: MoodleClient, courses: list[tuple[int, str]],
                sleep: Callable[[float], None] | None = None) -> list[RoleCensus]:
    """`doctor --roles`: her derste rol kısa adı → kişi sayısı. Ad istenmez, basılmaz."""
    pause = sleep or time.sleep
    out: list[RoleCensus] = []
    for i, (cid, label) in enumerate(courses):
        if i:
            pause(PAUSE_SECONDS)
        try:
            users = client.call(ENROLLED_FN, courseid=cid, options=[dict(ROLE_PROBE_USERFIELDS)])
        except MoodleError as exc:
            out.append(RoleCensus(label, None, exc.errorcode or "transport"))
            continue
        out.append(RoleCensus(label, summarize_people(users if isinstance(users, list) else []).role_counts))
    return out
