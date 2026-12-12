"""Öğrenci bilgi sistemi → store yazıcısı (`_Applier`).

ODTÜ sürümünde SAIS connector'ı (connectors/sais.py) bu yazıcıyı kullanır; SAIS'e özgü okuma
(StarsConnector) kaldırıldı. Aşağıdaki not Bilkent sürümünden kalan tasarım notudur.

SAIS connector: izinli sayfaları okur, ayrıştırır, store'a yazar.

- Dönemin ders listesi (courses.php) her sync'te okunur: ders adı, şube, hoca, kredi, tür.
- Müfredat, bilgi kartı (yalnızca akademik alanlar) ve çekilme hakları günde bir kez okunur
  (`DAILY_PAGES`); syllabus (değerlendirme ağırlıkları, FZ kuralı) ders başına dönemde bir kez.
  Syllabus okunamazsa sync hatası sayılmaz, bir sonraki sync'te yeniden denenir.

- Sınavlar → items (kind = 'exam', source = 'stars'); başlangıç = kartlardaki gerçek
  başlangıç saati (yoksa ayrılan bloğun başı), bitiş = bloğun sonu, derslik = location.
- Notlar → grades (source = 'stars'). Devam → attendance + SAIS'in kendi devam oranı.
- Program → schedule (her sync'te baştan). Ders adı ve şubesi SAIS'ten (kanonik).
- Kaynağın ilk başarılı sync'i ve yeni görülen bir ders baseline'dır (değişiklik yazılmaz).
- Bir sayfa okunamaz ya da ayrıştırılamazsa yalnızca o kısım atlanır; o kısmın kayıtları
  silinmiş sayılmaz. Oturum bitmişse hiçbir şey yazılmaz ve hata `session_expired` olur.

Model çağırmaz, bildirim göndermez (mimari §4.2).
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from datetime import datetime, timedelta
from types import SimpleNamespace
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from odtu_asistan.grade_match import shadowed_ids
from odtu_asistan.connectors.stars_parse import (
    AcademicStatus,
    AttendancePage,
    Curriculum,
    InfoCard,
    SemesterCourses,
    Syllabus,
    WithdrawInfo,
    ExamCard,
    ExamRow,
    GradesPage,
    SemesterRecord,
    SlotRow,
    StarsCourse,
    parse_attendance,
    parse_curriculum,
    parse_elective_set,
    parse_exam_cards,
    parse_finals,
    parse_grades,
    parse_info_card,
    parse_schedule,
    parse_semester_courses,
    parse_syllabus,
    parse_transcript,
    parse_user_info,
    parse_withdraw_info,
)
from odtu_asistan.store.repo import (
    AttendanceRecord,
    GradeRecord,
    ItemRecord,
    ScheduleSlot,
    Store,
)
from odtu_asistan.timeutil import to_iso

log = logging.getLogger(__name__)

SOURCE = "stars"
# Kemal'in SAIS öncelikleri: GPA/CGPA, devam, sınav tarihleri, haftalık program (+ not kayıtları).
SYNC_PAGES = ("courses", "user_info", "transcript", "exams_finals", "exams", "grades", "attendance",
              "schedule_weekly")
# Seyrek değişen sayfalar: son başarılı okumadan bu kadar zaman geçmediyse istenmez.
DAILY_PAGES = ("curriculum", "info_card", "withdraw_info")
DAILY_MAX_AGE = timedelta(hours=20)
CREDIT_RETRY_AFTER = timedelta(days=30)  # bulunamayan ders/set kredisi bu kadar sonra yeniden denenir
_PARSERS = {"courses": parse_semester_courses, "user_info": parse_user_info, "transcript": parse_transcript,
            "exams_finals": parse_finals, "exams": parse_exam_cards, "grades": parse_grades,
            "attendance": parse_attendance, "schedule_weekly": parse_schedule, "curriculum": parse_curriculum,
            "info_card": parse_info_card, "withdraw_info": parse_withdraw_info, "syllabus": parse_syllabus,
            "elective_set": parse_elective_set}
_SYLLABUS_PATH_RE = re.compile(r"^/syllabus/view/([A-Z]{2,5})/(\d{3}[A-Z]?)/(\d{4}[123])\?section=(\d{1,3})$")


def local_iso(date: str, hhmm: str | None, tz: str) -> str:
    """'2026-12-16', '17:45' (yerel) → UTC ISO. Saat yoksa günün başı."""
    h, m = (int(x) for x in (hhmm or "00:00").split(":"))
    y, mo, d = (int(x) for x in date.split("-"))
    return to_iso(datetime(y, mo, d, h, m, tzinfo=ZoneInfo(tz)))


def _stale(fetched_at: str | None, now: datetime) -> bool:
    if fetched_at is None:
        return True
    return now - datetime.fromisoformat(fetched_at.replace("Z", "+00:00")) >= DAILY_MAX_AGE


def _dedupe(seen: Counter[str], key: str) -> str:
    seen[key] += 1
    return key if seen[key] == 1 else f"{key}#{seen[key]}"


def _stored_curriculum(store: Store) -> Any:
    """`_remaining_credits` için depodaki müfredat (yalnız kullandığı alanlar); hiç okunmadıysa None."""
    conn = store.conn
    items = [SimpleNamespace(status=r["status"], code=r["code"], name=r["name"]) for r in conn.execute(
        "SELECT status, code, name FROM curriculum_items WHERE source = ? ORDER BY ord", (SOURCE,))]
    sets = [SimpleNamespace(name=r["name"], set_code=r["set_code"]) for r in conn.execute(
        "SELECT name, set_code FROM elective_sets WHERE source = ?", (SOURCE,))]
    return SimpleNamespace(items=items, elective_sets=sets) if items else None


def _semester_code(offering: SemesterCourses | None) -> str | None:
    """Bu dönemin kodu (YYYYT), derslerin syllabus linklerinden."""
    for c in offering.courses if offering else ():
        m = _SYLLABUS_PATH_RE.match(c.syllabus_path or "")
        if m:
            return m.group(3)
    return None


def _recent_semesters(code: str, n: int) -> list[str]:
    """`code` ve ondan önceki dönemler: 20261 → 20261, 20253, 20252, 20251 (T: 1 güz, 2 bahar, 3 yaz)."""
    year, term = int(code[:4]), int(code[4])
    out = []
    for _ in range(n):
        out.append(f"{year}{term}")
        year, term = (year - 1, 3) if term == 1 else (year, term - 1)
    return out


def syllabus_filename(dept: str, number: str, semester_code: str) -> str:
    return f"{dept}-{number}-{semester_code}.html"


def _save_page(path: Path, page: Any) -> None:
    """Sayfayı kullanıcının açabileceği biçimde yazar: göreli linkler SAIS'e gitsin diye <base> eklenir,
    script'ler çıkarılır (yerelde çalışmasın). Kullanıcının kendi verisi: dizin 0700, dosya 0600."""
    html = re.sub(r"<script\b[\s\S]*?</script>", "", page.text, flags=re.I)
    base = f'<base href="{page.final_url}">'
    html, n = re.subn(r"<head([^>]*)>", lambda m: f"<head{m.group(1)}>{base}", html, count=1, flags=re.I)
    if not n:
        html = base + html
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(html, encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)


class _Applier:
    def __init__(self, store: Store, now: str, baseline: bool, tz: str, base_url: str) -> None:
        self.store = store
        self.now = now
        self.baseline = baseline
        self.tz = tz
        self.base = base_url
        self.course_ids: dict[str, int] = {}
        self.counts: Counter[str] = Counter()

    # -- dersler ----------------------------------------------------------------------

    def _courses(self, parsed: dict[str, Any]) -> None:
        names: dict[str, str] = {}
        sections: dict[str, str] = {}
        offering: SemesterCourses | None = parsed.get("courses")
        for o in offering.courses if offering else ():
            names[o.code] = o.name           # dönemin ders listesi kanonik kaynaktır
            sections[o.code] = f"{o.section:03d}"
        for page in (parsed.get("grades"), parsed.get("attendance")):
            for c in getattr(page, "courses", []) or []:
                assert isinstance(c, StarsCourse)
                names.setdefault(c.code, c.name)
        for card in parsed.get("exams") or []:
            names.setdefault(card.code, card.course_name)
        for row in [*(parsed.get("exams_finals") or []), *(parsed.get("schedule_weekly") or [])]:
            if row.section:
                sections.setdefault(row.code, row.section)
            names.setdefault(row.code, "")
        for code in sorted(names):
            name = names[code] or code
            cid = self.store.upsert_course_alias(SOURCE, code, f"{code} {names[code]}".strip(), code, name)
            self.store.set_course_details(cid, name=names[code] or None, section=sections.get(code))
            self.course_ids[code] = cid
        self.counts["courses"] = len(self.course_ids)
        for o in offering.courses if offering else ():
            self.store.set_course_offering(
                self.course_ids[o.code], section=f"{o.section:03d}", instructor=", ".join(o.instructors) or None,
                semester=offering.semester, credits=o.credits, ects=o.ects, course_type=o.course_type,
                withdrawn=o.withdrawn)

    def apply(self, parsed: dict[str, Any]) -> None:
        self._courses(parsed)
        if "exams_finals" in parsed:
            self._exams(parsed["exams_finals"], parsed.get("exams") or [])
        if "grades" in parsed:
            self._grades(parsed["grades"])
        if "attendance" in parsed:
            self._attendance(parsed["attendance"])
        if "schedule_weekly" in parsed:
            self._schedule(parsed["schedule_weekly"])
        if "user_info" in parsed:
            self._status(parsed["user_info"])
        if "transcript" in parsed:
            self._transcript(parsed["transcript"])
        if "curriculum" in parsed:
            self._curriculum(parsed["curriculum"])
        for key, (credits, uniform, origin) in (parsed.get("credits") or {}).items():
            self.store.set_course_credit(SOURCE, key, credits, uniform=uniform, origin=origin, now=self.now)
            self.counts["course_credits"] += credits is not None
        if "info_card" in parsed:
            self._info_card(parsed["info_card"])
        if "withdraw_info" in parsed:
            self._withdraw(parsed["withdraw_info"])
        for name in DAILY_PAGES:
            if name in parsed:
                self.store.mark_page_fetched(SOURCE, name, self.now)
        offering: SemesterCourses | None = parsed.get("courses")
        for code, syl in (parsed.get("syllabi") or {}).items():
            self._syllabus(self.course_ids[code], syl, offering.semester if offering else syl.semester)

    # -- sınavlar -----------------------------------------------------------------------

    def _exams(self, rows: list[ExamRow], cards: list[ExamCard]) -> None:
        by_key = {(c.code, c.name, c.date): c for c in cards}
        fresh_course = {cid for code, cid in self.course_ids.items()
                        if not self.store.course_has_items(SOURCE, cid)}
        seen: Counter[str] = Counter()
        ids = []
        for r in rows:
            card = by_key.get((r.code, r.name, r.date))
            start = card.start if card and card.start else r.block_start
            body = [f"Tür: {r.type}", f"Ayrılan blok: {r.block_start} - {r.block_end}"]
            if r.session:
                body.append(f"Oturum: {r.session}")
            if card and card.start and card.start != r.block_start:
                body.append(f"Başlangıç: {card.start}")
            note = card.rooms_note if card else None
            if note and r.rooms and note.endswith(r.rooms):
                note = note[: -len(r.rooms)].strip()  # "Will be announced by the instructor CE-104" → not
            if note and note != r.rooms:
                body.append(f"Derslik notu: {note}")
            cid = self.course_ids[r.code]
            ext = _dedupe(seen, f"exam:{r.code}:{r.name}")
            ids.append(ext)
            rec = ItemRecord(source=SOURCE, external_id=ext, kind="exam", title=r.name, course_id=cid,
                             module=r.type.lower(), due_at=local_iso(r.date, start, self.tz),
                             ends_at=local_iso(r.date, r.block_end, self.tz), location=r.rooms,
                             body="\n".join(body), url=self.base)
            outcome = self.store.upsert_item(rec, self.now, baseline=self.baseline or cid in fresh_course)
            self.counts[f"exams_{outcome}"] += 1
        self.counts["exams_removed"] += self.store.mark_removed(SOURCE, self.now, kind="exam", seen=ids)

    # -- notlar ---------------------------------------------------------------------------

    def _grades(self, page: GradesPage) -> None:
        listed = {c.code for c in page.courses}
        fresh = {code for code in listed if not self.store.course_has_grades(SOURCE, self.course_ids[code])}
        seen: Counter[str] = Counter()
        per_course: dict[str, list[str]] = {code: [] for code in listed}
        for r in page.rows:
            cid = self.course_ids[r.code]
            ext = _dedupe(seen, f"grade:{r.code}:{r.category or ''}:{r.title}:{r.date or ''}")
            per_course.setdefault(r.code, []).append(ext)
            rec = GradeRecord(source=SOURCE, external_id=ext, course_id=cid, title=r.title,
                              item_type=r.type or r.category, grade_raw=r.grade_raw, grade_text=r.grade_text,
                              range_text=f"0–{r.max_text}" if r.max_text else None, feedback=r.comment,
                              graded_at=local_iso(r.date, None, self.tz) if r.date else None)
            # Moodle'da aynı not varsa (grade_match) SAIS kopyası için not olayı yazılmaz (madde 1).
            outcome = self.store.upsert_grade(rec, self.now, baseline=self.baseline or r.code in fresh,
                                              record_event=not self._shadowed(rec))
            self.counts[f"grades_{outcome}"] += 1
        for code, ids in per_course.items():
            if code in self.course_ids:
                self.counts["grades_removed"] += self.store.mark_grades_removed(
                    SOURCE, self.now, course_id=self.course_ids[code], seen=ids)

    def _shadowed(self, rec: GradeRecord) -> bool:
        if not rec.has_grade:
            return False
        rows = [dict(r) for r in self.store.conn.execute(
            """SELECT id, source, title, item_type, grade_raw, grade_text, range_text, feedback FROM grades
               WHERE course_id = ? AND removed_at IS NULL AND (source = 'moodle' OR
                     (source = 'stars' AND external_id != ?))""", (rec.course_id, rec.external_id))]
        rows.append({"id": -1, "source": "stars", "title": rec.title, "item_type": rec.item_type,
                     "grade_raw": rec.grade_raw, "grade_text": rec.grade_text, "range_text": rec.range_text,
                     "feedback": rec.feedback})
        return -1 in shadowed_ids(rows)

    # -- devam -------------------------------------------------------------------------------

    def _attendance(self, page: AttendancePage) -> None:
        listed = {c.code for c in page.courses}
        fresh = {code for code in listed if not self.store.course_has_attendance(SOURCE, self.course_ids[code])}
        seen: Counter[str] = Counter()
        per_course: dict[str, list[str]] = {code: [] for code in listed}
        for r in page.rows:
            cid = self.course_ids[r.code]
            ext = _dedupe(seen, f"{r.code}:{r.date}:{r.title}")
            per_course.setdefault(r.code, []).append(ext)
            rec = AttendanceRecord(source=SOURCE, external_id=ext, course_id=cid, title=r.title, date=r.date,
                                   attended=r.attended, hours=r.hours)
            outcome = self.store.upsert_attendance(rec, self.now, baseline=self.baseline or r.code in fresh)
            self.counts[f"attendance_{outcome}"] += 1
        for code, ids in per_course.items():
            self.store.mark_attendance_removed(SOURCE, self.now, course_id=self.course_ids[code], seen=ids)
            ratio = page.ratios.get(code)
            self.store.set_attendance_summary(SOURCE, self.course_ids[code], ratio[0] if ratio else None,
                                              ratio[1] if ratio else None, self.now)

    # -- program ------------------------------------------------------------------------------

    def _schedule(self, rows: list[SlotRow]) -> None:
        self.counts["schedule_slots"] = self.store.replace_schedule(SOURCE, [
            ScheduleSlot(course_id=self.course_ids.get(r.code), weekday=r.weekday, start=r.start, end=r.end,
                         room=r.room, kind=r.kind, spare=r.spare, section=r.section) for r in rows])

    # -- akademik durum -------------------------------------------------------------------------

    def _status(self, st: AcademicStatus) -> None:
        self.store.set_academic_status(
            SOURCE, self.now, cgpa_text=st.cgpa_text, cgpa=st.cgpa, standing=st.standing,
            class_year=st.class_year, curriculum_semester=st.curriculum_semester,
            registration_semester=st.registration_semester)
        self.counts["academic_status"] = 1

    def _transcript(self, semesters: list[SemesterRecord]) -> None:
        # Baseline tablo başına: transkript ilk kez okunduğunda geçmiş dönemler "yeni not" sayılmaz.
        sem_baseline = self.baseline or not self.store.has_semester_records(SOURCE)
        letter_baseline = self.baseline or not self.store.has_letter_grades(SOURCE)
        seen = []
        for sem in semesters:
            outcome = self.store.upsert_semester(
                SOURCE, self.now, semester=sem.semester, order=sem.order, gpa_text=sem.gpa_text, gpa=sem.gpa,
                cumgpa_text=sem.cumgpa_text, cumgpa=sem.cumgpa, standing=sem.standing, credits=sem.credits,
                points=sem.points, total_credits=sem.total_credits, total_points=sem.total_points,
                baseline=sem_baseline)
            self.counts[f"semesters_{outcome}"] += 1
            for c in sem.courses:
                cid = self.course_ids.get(c.code) or self.store.course_id_for(SOURCE, c.code)
                outcome = self.store.upsert_letter(
                    SOURCE, self.now, semester=sem.semester, code=c.code, name=c.name, course_id=cid,
                    letter=c.letter, credits=c.credits, points=c.points, repeating=c.repeating,
                    baseline=letter_baseline)
                self.counts[f"letters_{outcome}"] += 1
                seen.append(f"{sem.semester}:{c.code}")
        self.store.mark_letters_removed(SOURCE, self.now, seen)

    # -- sayfa haritası: müfredat, bilgi kartı, çekilme, syllabus -------------------------------

    def _curriculum(self, cur: Curriculum) -> None:
        items = [{"year": i.year, "term": i.term, "code": i.code, "name": i.name, "status": i.status,
                  "grade": i.grade, "credits": i.credits, "semester": i.semester, "taken_instead": i.taken_instead,
                  "attempts": [a.__dict__ for a in i.earlier_attempts]} for i in cur.items]
        self.counts["curriculum_items"] = self.store.replace_curriculum(
            SOURCE, items, [(s.name, s.required, s.set_code) for s in cur.elective_sets])
        self.store.set_academic_profile(
            SOURCE, nominal_credit_load=cur.nominal_credit_load, course_load_min=cur.min_course_load,
            course_load_max=cur.max_course_load, curriculum_program=cur.program, curriculum_counts=cur.counts)

    def _info_card(self, card: InfoCard) -> None:
        # Bilgi kartının yük sınırları müfredattakiyle aynıdır; hangisi okunduysa o yazılır.
        self.store.set_academic_profile(
            SOURCE, advisor_name=card.advisor_name, advisor_email=card.advisor_email,
            nominal_credit_load=card.nominal_credit_load, course_load_min=card.course_load_min,
            course_load_max=card.course_load_max, cohort=card.cohort, agpa=card.agpa, rank=card.rank,
            rank_of=card.rank_of, scholarship=card.scholarship)
        self.counts["academic_profile"] = 1

    def _withdraw(self, w: WithdrawInfo) -> None:
        self.store.set_academic_profile(
            SOURCE, withdraw_limit=w.limit, withdraw_used=w.used, withdraw_remaining=w.remaining,
            withdraw_start=w.period_start, withdraw_deadline=w.deadline)
        self.counts["withdraw_info"] = 1

    def _syllabus(self, course_id: int, syl: Syllabus, semester: str | None) -> None:
        self.counts["syllabus_assessments"] += self.store.replace_syllabus(
            SOURCE, course_id, self.now, semester=semester, section=syl.section, coordinator=syl.coordinator,
            instructors=list(syl.instructors), prerequisites=syl.prerequisites,
            final_requirement=syl.final_requirement, weekly=list(syl.weekly),
            assessments=[(a.type, a.label, a.count, a.weight) for a in syl.assessments])
        self.counts["syllabi"] += 1
