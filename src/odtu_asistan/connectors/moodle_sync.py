"""Moodle sync: önce okuma (fetch), sonra tek işlemde store'a yazma (apply).

İstek bütçesi (Kemal'in onayı, 2026-11-10):
  tek  core_enrol_get_users_courses
  ders başına  core_course_get_contents
  tek  mod_assign_get_assignments          (tüm dersler)
  ödev başına  mod_assign_get_submission_status — yalnızca son tarihi gelecekte
               ya da son 14 günde geçmiş ödevler
  tek  mod_forum_get_forums_by_courses     (tüm dersler)
  duyuru forumu başına  mod_forum_get_forum_discussions
  tek  mod_quiz_get_quizzes_by_courses     (tüm dersler)
  ders başına  gradereport_user_get_grade_items           (Adım 3)
  ders başına  core_enrol_get_enrolled_users  — yalnızca kadrosu 24 saatten eski dersler
  tek  core_group_get_course_user_groups      — yalnızca yukarıdaki çağrı yapıldıysa
  (+ yalnızca ilk sync'te bir kez core_webservice_get_site_info: userid, ad, kullanıcı adı)
  + içerik indeksi: yeni/değişmiş küçük dosyalar pluginfile ile (çalışma başına en çok
    moodle_index.MAX_FILES_PER_RUN dosya; değişmeyen dosya yeniden indirilmez)

5 derste olağan sync ~19 istek, günün ilk sync'i ~25 (Kemal'in onayı, 2026-11-10).
core_completion_get_activities_completion_status bilerek yok: Bilkent'te 5 dersin
hiçbirinde tamamlanma takibi açık değil (doctor --shapes, 2026-11-10).

Katılımcı yanıtı iki yoldan geçer: `summarize_people` (rol sayıları, kadro,
courses.instructor) ve `parse_roster` (Adım 4: tam liste, `ROSTER_FIELDS`).
İkisi de aynı tek istekten gelir; bütçe değişmedi.

Silinme çağrı bazındadır: bir kaydın removed_at'i yalnızca o kaydı getiren çağrı
başarılıysa ve kayıt yanıtta yoksa yazılır.

Yanıt alanları Bilkent Moodle 5.1.7 `doctor --shapes` çıktısına (2026-11-10)
ve duyuru/quiz için Moodle 5.1 kaynağına (MOODLE_501_STABLE) göre yazıldı.
"""

from __future__ import annotations

import html
import json
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from odtu_asistan.connectors.base import SyncContext, SyncResult
from odtu_asistan.connectors.moodle import MoodleClient, MoodleError
from odtu_asistan.connectors.moodle_index import (
    SINCE_META,
    FileTarget,
    Identity,
    index_files,
    record_mentions,
)
from odtu_asistan.connectors.moodle_people import (
    ENROLLED_FN,
    ENROLLED_USERFIELDS,
    PeopleSummary,
    RosterEntry,
    parse_roster,
    summarize_people,
)
from odtu_asistan.store.repo import (
    GradeRecord,
    ItemRecord,
    MemberRecord,
    PersonRecord,
    StaffRow,
    Store,
    extract_course_code,
)
from odtu_asistan.text import html_to_text
from odtu_asistan.timeutil import epoch_to_iso, from_iso, to_iso

SOURCE = "moodle"
SYNCED_MODULES_META = "moodle_synced_modules"   # şimdiye dek senkronize edilmiş modül türleri (madde 18)
PAUSE_SECONDS = 0.3
STATUS_LOOKBACK = timedelta(days=14)
DISCUSSIONS_PER_PAGE = 100
USERID_META = "moodle_userid"
FULLNAME_META = "moodle_fullname"
USERNAME_META = "moodle_username"
PEOPLE_REFRESH = timedelta(hours=24)
COURSE_TOTAL_TITLE = "Ders toplamı"

# İçerikten item üretilmeyen modüller:
# - assign, quiz, forum: kendi toplu çağrılarıyla gelir (tekrar olmasın).
# - subsection: Moodle 5 alt bölümü; yalnızca kap. İçindeki modüller
#   get_contents'te ayrı bir bölüm (component=mod_subsection) olarak zaten gelir.
SKIP_CONTENT_MODULES = {"assign", "quiz", "forum", "subsection"}


@dataclass
class Fetched:
    """Ham yanıtlar. None = çağrı başarısız (kapsamına dokunulmaz)."""

    courses: list[Mapping[str, Any]] | None = None
    contents: dict[int, list[Any] | None] = field(default_factory=dict)
    assignments: Mapping[str, Any] | None = None
    statuses: dict[int, str | None] = field(default_factory=dict)
    submitted_times: dict[int, str | None] = field(default_factory=dict)   # ödev id → teslim zamanı (ISO)
    forums: list[Any] | None = None
    # forum id → (tartışmalar ya da None, liste tam mı)
    discussions: dict[int, tuple[list[Any] | None, bool]] = field(default_factory=dict)
    quizzes: Mapping[str, Any] | None = None
    # ders id → not kalemleri listesi (None = çağrı başarısız)
    grades: dict[int, list[Any] | None] = field(default_factory=dict)
    # ders id → katılımcı özeti ve tam liste (None = çağrı başarısız)
    people: dict[int, PeopleSummary | None] = field(default_factory=dict)
    rosters: dict[int, list[RosterEntry]] = field(default_factory=dict)
    # None = grup çağrısı yapılmadı ya da başarısız
    groups: list[Any] | None = None
    errors: list[str] = field(default_factory=list)
    requests: int = 0


class MoodleFetcher:
    def __init__(self, client: MoodleClient, store: Store, now_epoch: float,
                 sleep: Callable[[float], None] | None = None) -> None:
        self.client = client
        self.store = store
        self.now_epoch = now_epoch
        self._sleep = sleep or time.sleep
        self.out = Fetched()

    def _call(self, fn: str, label: str = "", **params: Any) -> Any | None:
        if self.out.requests:
            self._sleep(PAUSE_SECONDS)
        self.out.requests += 1
        try:
            return self.client.call(fn, **params)
        except MoodleError as exc:
            self.out.errors.append(f"{fn}{label}:{exc.errorcode or 'transport'}")
            return None

    def _userid(self) -> int | None:
        cached = self.store.get_meta(USERID_META)
        # Ad/kullanıcı adı 0013'ten önce tutulmuyordu: eski kurulumda bir kez daha sorulur.
        if cached and self.store.get_meta(FULLNAME_META) is not None:
            return int(cached)
        info = self._call("core_webservice_get_site_info")
        if not isinstance(info, Mapping) or not info.get("userid"):
            return int(cached) if cached else None
        userid = int(info["userid"])
        self.store.set_meta(USERID_META, str(userid))
        self.store.set_meta(FULLNAME_META, str(info.get("fullname") or ""))
        self.store.set_meta(USERNAME_META, str(info.get("username") or ""))
        return userid

    def run(self) -> Fetched:
        out = self.out
        userid = self._userid()
        if userid is None:
            return out

        courses = self._call("core_enrol_get_users_courses", userid=userid)
        if not isinstance(courses, list):
            if courses is not None:
                out.errors.append("core_enrol_get_users_courses:unexpected")
            return out
        out.courses = [c for c in courses if isinstance(c, Mapping) and "id" in c]
        course_ids = [int(c["id"]) for c in out.courses]
        if not course_ids:
            return out

        for cid in course_ids:
            data = self._call("core_course_get_contents", f"[{cid}]", courseid=cid)
            out.contents[cid] = data if isinstance(data, list) else None

        data = self._call("mod_assign_get_assignments", courseids=course_ids)
        out.assignments = data if isinstance(data, Mapping) else None
        for aid in self._status_targets(out.assignments):
            st = self._call("mod_assign_get_submission_status", f"[{aid}]", assignid=aid)
            out.statuses[aid] = _submission_status(st)
            out.submitted_times[aid] = _submission_time(st)

        data = self._call("mod_forum_get_forums_by_courses", courseids=course_ids)
        out.forums = data if isinstance(data, list) else None
        for forum in out.forums or []:
            if isinstance(forum, Mapping) and forum.get("type") == "news" and "id" in forum:
                fid = int(forum["id"])
                d = self._call("mod_forum_get_forum_discussions", f"[{fid}]",
                               forumid=fid, page=0, perpage=DISCUSSIONS_PER_PAGE)
                discs = d.get("discussions") if isinstance(d, Mapping) else None
                if isinstance(discs, list):
                    # Sayfa doluysa daha eski duyurular görülmedi: silinme yazılmaz.
                    out.discussions[fid] = (discs, len(discs) < DISCUSSIONS_PER_PAGE)
                else:
                    out.discussions[fid] = (None, False)

        data = self._call("mod_quiz_get_quizzes_by_courses", courseids=course_ids)
        out.quizzes = data if isinstance(data, Mapping) else None

        for cid in course_ids:
            data = self._call("gradereport_user_get_grade_items", f"[{cid}]", courseid=cid, userid=userid)
            out.grades[cid] = _grade_items(data)

        due = [cid for cid in course_ids if self._people_due(cid)]
        for cid in due:
            users = self._call(ENROLLED_FN, f"[{cid}]", courseid=cid, options=[dict(ENROLLED_USERFIELDS)])
            out.people[cid] = summarize_people(users) if isinstance(users, list) else None
            if isinstance(users, list):
                out.rosters[cid] = parse_roster(users)
        if due:
            data = self._call("core_group_get_course_user_groups", courseid=0, userid=userid)
            groups = data.get("groups") if isinstance(data, Mapping) else None
            out.groups = groups if isinstance(groups, list) else None
        return out

    def _people_due(self, moodle_course_id: int) -> bool:
        """Kadro bilgisi hiç alınmadıysa, roster'ı boşsa (0003 öncesi sync) ya da 24 saatten eskiyse."""
        course_id = self.store.course_id_for(SOURCE, str(moodle_course_id))
        fetched = self.store.people_fetched_at(SOURCE, course_id) if course_id is not None else None
        if course_id is None or fetched is None or not self.store.course_has_members(course_id):
            return True
        return self.now_epoch - from_iso(fetched).timestamp() >= PEOPLE_REFRESH.total_seconds()

    def _status_targets(self, data: Mapping[str, Any] | None) -> list[int]:
        """Son tarihi gelecekte ya da son 14 günde geçmiş ödevler."""
        lookback = STATUS_LOOKBACK.total_seconds()
        targets = []
        for a in _iter_assignments(data):
            due = int(a.get("duedate") or 0)
            if due > 0 and due >= self.now_epoch - lookback:
                targets.append(int(a["id"]))
        return targets


def _iter_assignments(data: Mapping[str, Any] | None):
    for c in (data or {}).get("courses") or []:
        if isinstance(c, Mapping):
            for a in c.get("assignments") or []:
                if isinstance(a, Mapping) and "id" in a:
                    yield a


def _submission(data: Any) -> Mapping[str, Any] | None:
    """Bireysel teslim; yoksa ya da teslim edilmemişse grup teslimi (takım ödevleri teamsubmission'dadır)."""
    if not isinstance(data, Mapping):
        return None
    last = data.get("lastattempt") or {}
    if not isinstance(last, Mapping):
        return None
    sub = last.get("submission")
    team = last.get("teamsubmission")
    if isinstance(team, Mapping) and team.get("status") == "submitted" and (
            not isinstance(sub, Mapping) or sub.get("status") != "submitted"):
        return team
    return sub if isinstance(sub, Mapping) else (team if isinstance(team, Mapping) else None)


def _submission_status(data: Any) -> str | None:
    sub = _submission(data)
    if sub is not None and sub.get("status"):
        return str(sub["status"])  # new | draft | submitted | reopened
    return None


def _submission_time(data: Any) -> str | None:
    """Teslim edilmiş ödevde submission.timemodified (son değişiklik = teslim anı)."""
    sub = _submission(data)
    if sub is None or sub.get("status") != "submitted":
        return None
    return epoch_to_iso(sub.get("timemodified"))


def _grade_items(data: Any) -> list[Any] | None:
    """gradereport_user_get_grade_items → kalem listesi. Biçim beklenmedikse None."""
    if not isinstance(data, Mapping):
        return None
    users = data.get("usergrades")
    if not isinstance(users, list):
        return None
    items: list[Any] = []
    for u in users:
        if isinstance(u, Mapping) and isinstance(u.get("gradeitems"), list):
            items.extend(i for i in u["gradeitems"] if isinstance(i, Mapping) and "id" in i)
    return items


def _float(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _str_or_none(value: Any) -> str | None:
    """Kısa Moodle metni (PARAM_NOTAGS): HTML varlıkları açılır ('0&ndash;100' → '0–100')."""
    text = html.unescape(str(value)).strip() if value is not None else ""
    return text or None


def _text(value: Any) -> str:
    return html_to_text(str(value)) if value else ""


def _min_epoch(values: list[Any]) -> str | None:
    epochs = [int(v) for v in values if isinstance(v, int) and v > 0]
    return epoch_to_iso(min(epochs)) if epochs else None


def person_record(e: RosterEntry) -> PersonRecord:
    return PersonRecord(
        external_id=str(e.userid), fullname=e.fullname, firstname=e.firstname, lastname=e.lastname,
        email=e.email, city=e.city, country=e.country, department=e.department, idnumber=e.idnumber,
        description=e.description,
        customfields=tuple((f.shortname, f.name, f.value) for f in e.customfields),
        courses=tuple((c.external_id, c.shortname, c.fullname) for c in e.courses),
        firstaccess=e.firstaccess, lastaccess=e.lastaccess,
    )


def member_record(e: RosterEntry) -> MemberRecord:
    return MemberRecord(person=person_record(e), kind=e.kind, roles=e.roles, groups=e.groups,
                        lastcourseaccess=e.lastcourseaccess)


class Applier:
    """Fetched → store. Tek işlem içinde çalışır."""

    def __init__(self, store: Store, base_url: str, now: str, baseline_source: bool) -> None:
        self.store = store
        self.base = base_url.rstrip("/")
        self.now = now
        self.baseline_source = baseline_source
        self.course_map: dict[int, int] = {}       # moodle course id → course_id
        self.course_label: dict[int, str] = {}     # course_id → kısa ad
        self.new_course: set[int] = set()
        self.synced_modules: set[str] | None = None   # depodaki/meta'daki bilinen modül türleri (tembel)
        self.new_modules: set[str] = set()            # bu sync'te ilk kez görülen türler: baseline
        self.counts: Counter[str] = Counter()
        self.file_targets: list[FileTarget] = []
        # Gövdesi yeni gelen/değişen kayıtlar (bölüm özeti, label, duyuru…): kişisel eşleşme için.
        self.new_bodies: list[tuple[int, int | None, str]] = []
        # Bölüm özetleri 0013 ile gelmeye başladı: ilk geldikleri sync onların baseline'ıdır
        # (yoksa mevcut kurulumda her bölüm "yeni" diye değişiklik listesine düşer).
        self.sections_baseline = store.get_meta(SINCE_META) is None

    def _module_is_new(self, module: str | None) -> bool:
        """Bu modül türü (ör. 'section') ilk kez senkronize ediliyor mu (madde 18): öyleyse o türün kayıtları
        baseline'dır, "yeni eklendi" olayı üretmez. Bilinen türler meta'da; meta yoksa depodaki türlerden kurulur."""
        if not module:
            return False
        if self.synced_modules is None:
            raw = self.store.get_meta(SYNCED_MODULES_META)
            if raw:
                self.synced_modules = set(json.loads(raw))
            else:
                self.synced_modules = {r[0] for r in self.store.conn.execute(
                    "SELECT DISTINCT module FROM items WHERE source = ? AND module IS NOT NULL", (SOURCE,))}
        if module in self.synced_modules:
            return False
        self.new_modules.add(module)
        return True

    def _upsert(self, rec: ItemRecord, *, baseline: bool = False) -> None:
        baseline = (baseline or self.baseline_source or (rec.course_id in self.new_course)
                    or rec.module in self.new_modules or self._module_is_new(rec.module))
        outcome = self.store.upsert_item(rec, self.now, baseline=baseline)
        self.counts[outcome] += 1
        if not baseline and rec.body and outcome in ("new", "updated", "restored"):
            item_id = self.store.item_id(rec.source, rec.external_id)
            if item_id is not None:
                self.new_bodies.append((item_id, rec.course_id, rec.body))

    def _remove(self, **kw: Any) -> None:
        self.counts["removed"] += self.store.mark_removed(SOURCE, self.now, **kw)

    def apply(self, f: Fetched) -> None:
        if f.courses is None:
            return
        for c in f.courses:
            mid = int(c["id"])
            short = str(c.get("shortname") or "")
            full = str(c.get("fullname") or short)
            code = extract_course_code(short, full)
            cid = self.store.upsert_course_alias(SOURCE, str(mid), full, code, full)
            self.course_map[mid] = cid
            self.course_label[cid] = code or short or str(mid)
            # Daha önce hiç kaydı olmayan ders (ör. dönem ortasında eklenen) kendi baseline'ıdır.
            if not self.store.course_has_items(SOURCE, cid):
                self.new_course.add(cid)
        self.counts["removed"] += self.store.mark_removed_outside_courses(
            SOURCE, self.now, self.course_map.values())

        for mid, sections in f.contents.items():
            if sections is not None:
                self._apply_contents(self.course_map[mid], sections)
        if f.assignments is not None:
            self._apply_assignments(f.assignments, f.statuses, f.submitted_times)
        if f.quizzes is not None:
            self._apply_quizzes(f.quizzes)
        if f.forums is not None:
            self._apply_announcements(f.forums, f.discussions)

        self.counts["grades_removed"] += self.store.mark_grades_removed_outside_courses(
            SOURCE, self.now, self.course_map.values())
        for mid, items in f.grades.items():
            if items is not None:
                self._apply_grades(self.course_map[mid], items)
        for mid, summary in f.people.items():
            if summary is not None:
                self._apply_people(self.course_map[mid], summary, f.rosters.get(mid, []))
        if f.groups is not None:
            self._apply_groups(f.groups)
        if self.synced_modules is not None or self.new_modules:
            known = (self.synced_modules or set()) | self.new_modules
            self.store.set_meta(SYNCED_MODULES_META, json.dumps(sorted(known)))

    # -- notlar ------------------------------------------------------------------

    def _apply_grades(self, course_id: int, items: list[Any]) -> None:
        # Dersin ilk not sync'i kendi baseline'ıdır: eski notlar "yeni girildi" sayılmaz.
        baseline = self.baseline_source or not self.store.course_has_grades(SOURCE, course_id)
        seen: set[str] = set()
        for g in items:
            ext = f"gradeitem:{int(g['id'])}"
            item_type = _str_or_none(g.get("itemtype"))
            title = _text(g.get("itemname")) or (COURSE_TOTAL_TITLE if item_type == "course" else ext)
            outcome = self.store.upsert_grade(GradeRecord(
                source=SOURCE, external_id=ext, course_id=course_id, title=title,
                item_type=item_type, module=_str_or_none(g.get("itemmodule")),
                grade_raw=_float(g.get("graderaw")),
                grade_text=_str_or_none(g.get("gradeformatted")),
                range_text=_str_or_none(g.get("rangeformatted")),
                percentage_text=_str_or_none(g.get("percentageformatted")),
                weight_text=_str_or_none(g.get("weightformatted")),
                feedback=_text(g.get("feedback")) or None,
                hidden=bool(g.get("gradeishidden") or g.get("gradehiddenbydate")),
                graded_at=epoch_to_iso(g.get("gradedategraded")),
            ), self.now, baseline=baseline)
            self.counts[f"grades_{outcome}"] += 1
            seen.add(ext)
        self.counts["grades_removed"] += self.store.mark_grades_removed(
            SOURCE, self.now, course_id=course_id, seen=seen)

    # -- kadro ve gruplar ------------------------------------------------------------

    def _apply_people(self, course_id: int, summary: PeopleSummary, roster: list[RosterEntry]) -> None:
        instructors = summary.instructors
        self.store.replace_course_people(
            SOURCE, course_id, self.now, role_counts=summary.role_counts,
            staff=[StaffRow(s.fullname, s.role, s.role_name) for s in summary.staff],
            instructor=", ".join(instructors) or None,
        )
        self.counts["members"] += self.store.replace_course_members(
            SOURCE, course_id, self.now, [member_record(e) for e in roster])
        self.counts["people_refreshed"] += 1

    def _apply_groups(self, groups: list[Any]) -> None:
        by_course: dict[int, list[str]] = defaultdict(list)
        for g in groups:
            if not isinstance(g, Mapping):
                continue
            course_id = self.course_map.get(int(g.get("courseid") or 0))
            name = _text(g.get("name"))
            if course_id is not None and name:
                by_course[course_id].append(name)
        # Grup çağrısı tüm derslerimi kapsar: listede olmayan dersin grubu yok demektir.
        for course_id in self.course_map.values():
            self.store.replace_course_groups(SOURCE, course_id, by_course.get(course_id, []))

    # -- ders içeriği ----------------------------------------------------------

    def _apply_contents(self, course_id: int, sections: list[Any]) -> None:
        seen: set[str] = set()
        for section in sections:
            if not isinstance(section, Mapping):
                continue
            self._apply_section(course_id, section, seen)
            for mod in section.get("modules") or []:
                if not isinstance(mod, Mapping) or "id" not in mod:
                    continue
                modname = str(mod.get("modname") or "")
                if modname in SKIP_CONTENT_MODULES or mod.get("uservisible") is False:
                    continue
                cmid = int(mod["id"])
                ext = f"cm:{cmid}"
                files = [x for x in mod.get("contents") or [] if isinstance(x, Mapping)]
                self._upsert(ItemRecord(
                    source=SOURCE, external_id=ext, kind="resource", module=modname,
                    course_id=course_id, title=_text(mod.get("name")) or modname,
                    body=_text(mod.get("description")) or None, url=mod.get("url"),
                    source_created_at=_min_epoch([x.get("timecreated") for x in files]),
                ))
                seen.add(ext)
                if modname == "resource":
                    main = next((x for x in files if x.get("type", "file") == "file"), None)
                    if main is not None:
                        self._file_target(ext, course_id, main)
                if modname == "folder":
                    for x in files:
                        if x.get("type") != "file" or not x.get("filename"):
                            continue
                        path = str(x.get("filepath") or "/")
                        fext = f"{ext}:file:{path}{x['filename']}"
                        shown = (path.strip("/") + "/" if path.strip("/") else "") + str(x["filename"])
                        self._upsert(ItemRecord(
                            source=SOURCE, external_id=fext, kind="resource", module="file",
                            course_id=course_id, parent_external_id=ext, title=shown,
                            url=mod.get("url"), source_created_at=epoch_to_iso(x.get("timecreated")),
                        ))
                        seen.add(fext)
                        self._file_target(fext, course_id, x)
        self._remove(kind="resource", course_id=course_id, seen=seen)

    def _apply_section(self, course_id: int, section: Mapping[str, Any], seen: set[str]) -> None:
        """Bölüm özeti (hocalar planı/duyuruyu çoğu zaman buraya yazar): boş değilse tek kayıt."""
        if "id" not in section or section.get("uservisible") is False:
            return
        summary = _text(section.get("summary"))
        if not summary:
            return
        sid = int(section["id"])
        number = section.get("section")
        ext = f"section:{sid}"
        self._upsert(ItemRecord(
            source=SOURCE, external_id=ext, kind="resource", module="section", course_id=course_id,
            title=_text(section.get("name")) or (f"Bölüm {number}" if number is not None else "Bölüm"),
            body=summary, url=f"{self.base}/course/section.php?id={sid}",
        ), baseline=self.sections_baseline)
        seen.add(ext)

    def _file_target(self, external_id: str, course_id: int, x: Mapping[str, Any]) -> None:
        """İçeriği aranacak dosya: adresi ve parmak izi sync'in zaten aldığı yanıttan gelir."""
        if x.get("isexternalfile") or not x.get("fileurl") or not x.get("filename"):
            return
        size = x.get("filesize")
        self.file_targets.append(FileTarget(
            external_id=external_id, course_id=course_id, fileurl=str(x["fileurl"]),
            filename=str(x["filename"]), size=int(size) if isinstance(size, int) else None,
            timemodified=int(x.get("timemodified") or 0),
        ))

    # -- ödevler ----------------------------------------------------------------

    def _apply_assignments(self, data: Mapping[str, Any], statuses: dict[int, str | None],
                           submitted_times: dict[int, str | None] | None = None) -> None:
        seen: set[str] = set()
        for a in _iter_assignments(data):
            course_id = self.course_map.get(int(a.get("course") or 0))
            if course_id is None:
                continue
            aid = int(a["id"])
            ext = f"assign:{aid}"
            self._upsert(ItemRecord(
                source=SOURCE, external_id=ext, kind="assignment", module="assign",
                course_id=course_id, title=_text(a.get("name")) or f"assign {aid}",
                due_at=epoch_to_iso(a.get("duedate")),
                opens_at=epoch_to_iso(a.get("allowsubmissionsfromdate")),
                body=_text(a.get("intro")) or None,
                url=f"{self.base}/mod/assign/view.php?id={a.get('cmid')}" if a.get("cmid") else None,
                status=statuses.get(aid),
                submitted_at=(submitted_times or {}).get(aid),
            ))
            seen.add(ext)
        for course_id in self.course_map.values():
            self._remove(kind="assignment", course_id=course_id, seen=seen)

    # -- quizler -----------------------------------------------------------------

    def _apply_quizzes(self, data: Mapping[str, Any]) -> None:
        seen: set[str] = set()
        for q in data.get("quizzes") or []:
            if not isinstance(q, Mapping) or "id" not in q:
                continue
            course_id = self.course_map.get(int(q.get("course") or 0))
            if course_id is None:
                continue
            ext = f"quiz:{int(q['id'])}"
            cm = q.get("coursemodule")
            self._upsert(ItemRecord(
                source=SOURCE, external_id=ext, kind="quiz", module="quiz", course_id=course_id,
                title=_text(q.get("name")) or ext,
                # timeopen/timeclose Moodle'da opsiyonel; 0 = kısıt yok.
                due_at=epoch_to_iso(q.get("timeclose")), opens_at=epoch_to_iso(q.get("timeopen")),
                body=_text(q.get("intro")) or None,
                url=f"{self.base}/mod/quiz/view.php?id={cm}" if cm else None,
            ))
            seen.add(ext)
        for course_id in self.course_map.values():
            self._remove(kind="quiz", course_id=course_id, seen=seen)

    # -- duyurular ------------------------------------------------------------------

    def _apply_announcements(self, forums: list[Any],
                             discussions: dict[int, tuple[list[Any] | None, bool]]) -> None:
        news_by_course: dict[int, set[int]] = defaultdict(set)
        for forum in forums:
            if not isinstance(forum, Mapping) or forum.get("type") != "news" or "id" not in forum:
                continue
            course_id = self.course_map.get(int(forum.get("course") or 0))
            if course_id is None:
                continue
            fid = int(forum["id"])
            news_by_course[course_id].add(fid)
            discs, complete = discussions.get(fid, (None, False))
            if discs is None:
                continue  # bu forumun çağrısı başarısız: kayıtlarına dokunulmaz
            prefix = f"forum:{fid}:"
            seen: set[str] = set()
            for d in discs:
                if not isinstance(d, Mapping):
                    continue
                did = d.get("discussion") or d.get("id")  # 'id' gönderi, 'discussion' tartışma kimliği
                if not did:
                    continue
                ext = f"{prefix}discussion:{int(did)}"
                self._upsert(ItemRecord(
                    source=SOURCE, external_id=ext, kind="announcement", module="forum",
                    course_id=course_id, title=_text(d.get("subject") or d.get("name")) or ext,
                    body=_text(d.get("message")) or None,
                    url=f"{self.base}/mod/forum/discuss.php?d={int(did)}",
                    source_created_at=epoch_to_iso(d.get("created")),
                ))
                seen.add(ext)
            if complete:
                self._remove(kind="announcement", course_id=course_id, external_prefix=prefix, seen=seen)

        # Forum listesi başarılı ve bir duyuru forumu artık listede yoksa onun duyuruları da düşer.
        for course_id in self.course_map.values():
            current = news_by_course.get(course_id, set())
            for fid in self.store.announcement_forum_ids(SOURCE, course_id):
                if fid not in current:
                    self._remove(kind="announcement", course_id=course_id,
                                 external_prefix=f"forum:{fid}:", seen=())


def identity(store: Store, ctx: SyncContext) -> Identity:
    """Config/SAIS kimliği + Moodle'daki kullanıcı adı (Bilkent'te öğrenci no) ve tam ad."""
    return Identity.build([*ctx.me_ids, store.get_meta(USERNAME_META)],
                          [*ctx.me_names, store.get_meta(FULLNAME_META)])


def run_sync(client: MoodleClient, ctx: SyncContext, base_url: str,
             sleep: Callable[[float], None] | None = None) -> SyncResult:
    store = ctx.store
    started = ctx.clock()
    baseline = not store.has_successful_run(SOURCE)
    run_id = store.start_run(SOURCE, to_iso(started), baseline=baseline)

    try:
        fetched = MoodleFetcher(client, store, started.timestamp(), sleep=sleep).run()
        applier = Applier(store, base_url, to_iso(started), baseline)
        with store.transaction():
            applier.apply(fetched)
    except Exception as exc:
        # Beklenmeyen hata: kaydı kapat, yalnızca tür adını yaz (içerik/gizli bilgi yok).
        store.finish_run(run_id, to_iso(ctx.clock()), ok=False, errors=[f"internal:{type(exc).__name__}"],
                         counts={}, requests=0)
        raise
    me = identity(store, ctx)
    now = to_iso(started)
    with store.transaction():
        for item_id, course_id, body in applier.new_bodies:
            applier.counts["mentions"] += record_mentions(store, now, me, item_id, course_id, body)
    # Dosya içerikleri: her dosya ayrı yazılır (uzun sürebilir; tek büyük işlem açılmaz).
    index_errors: list[str] = []
    requests = fetched.requests
    try:
        stats = index_files(client, store, applier.file_targets, now, me=me, baseline=baseline, sleep=sleep)
    except Exception as exc:  # noqa: BLE001 — indeks hatası sync'in geri kalanını bozmasın
        index_errors.append(f"index:{type(exc).__name__}")
    else:
        requests += stats.requests
        applier.counts["files_indexed"] += stats.indexed
        applier.counts["files_pending"] += stats.pending
        applier.counts["mentions"] += stats.mentions
        # İndirme hatası tek dosyanın sorunu: sync başarısız sayılmaz, sonraki sync yeniden dener.
    if ctx.after_index is not None:
        try:
            with store.transaction():
                for k, v in ctx.after_index(store, now, baseline).items():
                    applier.counts[k] += v
        except Exception as exc:  # noqa: BLE001 — syllabus ayrıştırma sync'i bozmasın
            index_errors.append(f"syllabus:{type(exc).__name__}")
    ok = fetched.courses is not None and not fetched.errors
    result = SyncResult(
        source=SOURCE, ok=ok, baseline=baseline, requests=requests,
        counts=dict(applier.counts), errors=list(fetched.errors) + index_errors,
        per_course=store.active_counts_by_course(SOURCE, applier.course_label),
    )
    store.finish_run(run_id, to_iso(ctx.clock()), ok=ok, errors=result.errors,
                     counts=result.counts, requests=result.requests)
    return result
