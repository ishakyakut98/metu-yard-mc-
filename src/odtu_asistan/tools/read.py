"""M1 READ tool'ları.

Adım 2: list_upcoming, list_course_updates, get_item.
Adım 3: list_grades, list_recent_grades, get_course_overview, get_week, list_features.
Adım 4: search_people, get_person, refresh_person (kural 2a), search_local → tools/people.py.
Dosyalar: download_files (kural 2a), submit_assignment (WRITE, onaylı) → tools/files.py.
M2: list_changes, sync_status; SAIS: get_exams, get_attendance, get_schedule.

Hepsi yalnızca lokal depoyu okur (kural 2). Kalan süreyi ve yerel saati kod
hesaplar (kural 6); her sonuç verinin tazeliğini taşır (kural 7). Dış içerik
`untrusted_` önekli alanlarda döner (kural 4). Görünüm modelleri `services/`
altında; CLI aynı modelleri basar.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from odtu_asistan.harness.tools import Level, Registry, Tool, ToolContext, ToolError
from odtu_asistan.services import common
from odtu_asistan.services.changes import build_changes
from odtu_asistan.services.common import humanize
from odtu_asistan.services.course import build_course
from odtu_asistan.services.features import build_features
from odtu_asistan.services.gpa import GpaError, project_gpa
from odtu_asistan.services.grades import NOTE as grades_note
from odtu_asistan.services.grades import course_grades
from odtu_asistan.services.mail_tasks import local_today, mail_block, resolve_mail_items
from odtu_asistan.services.planning import TargetError, build_grade_plan
from odtu_asistan.services.stars import (
    build_academic,
    build_attendance,
    build_curriculum,
    build_exams,
    build_schedule,
    build_syllabus,
    parse_day,
)
from odtu_asistan.services.week import build_week
from odtu_asistan.store import read
from odtu_asistan.timeutil import to_iso

SOURCE = common.SOURCE
STALE_AFTER = common.STALE_AFTER
BODY_MAX = 4000
DEFAULT_DAYS = 7
MAX_DAYS = 60


def freshness_info(ctx: ToolContext, now: datetime) -> dict[str, Any]:
    return common.freshness_info(ctx.store, now, ctx.tz)


def _envelope(ctx: ToolContext, now: datetime, **body: Any) -> dict[str, Any]:
    return common.envelope(ctx.store, now, ctx.tz, **body)


def _item(row: Any, now: datetime, tz: str) -> dict[str, Any]:
    return common.item_view(row, now, tz)


_local = common.local_time


def _course(ctx: ToolContext, text: str) -> read.CourseRef | None:
    if not text.strip():
        return None
    try:
        return read.resolve_course(ctx.store.conn, text)
    except read.CourseLookupError as exc:
        msg = ("bu adla eşleşen ders yok" if exc.code == "not_found"
               else "birden çok ders eşleşti; birini seçin")
        raise ToolError(f"course_{exc.code}", msg, courses=exc.candidates) from None


# -- argüman modelleri -------------------------------------------------------------

class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _CourseArg(_Args):
    course: str = Field("", description="Ders kodu ya da adı, ör. 'CTIS 365'. Boş: tüm dersler.")

    @field_validator("course", mode="before")
    @classmethod
    def _none_is_all(cls, v: Any) -> Any:
        return "" if v is None else v


class UpcomingArgs(_CourseArg):
    days: int = Field(DEFAULT_DAYS, ge=1, le=MAX_DAYS, description="Şu andan kaç gün ileriye bakılsın.")
    include_hidden: bool = Field(False, description=(
        "true: daha yeni bir mailin geçersiz kıldığı ya da Moodle kaydına katılan mail kayıtlarını da "
        "hidden_mail_item_list'te döndür."))


class CourseUpdatesArgs(_CourseArg):
    days: int = Field(DEFAULT_DAYS, ge=1, le=MAX_DAYS, description="Son kaç güne bakılsın.")


class GetItemArgs(_Args):
    id: int = Field(ge=1, description="Diğer tool'ların döndürdüğü kayıt id'si.")


class RequiredCourseArg(_Args):
    course: str = Field(min_length=1, description="Ders kodu ya da adı, ör. 'CTIS 365'.")


class RecentGradesArgs(_CourseArg):
    days: int = Field(DEFAULT_DAYS, ge=1, le=MAX_DAYS, description="Son kaç günde girilen notlar.")


class WeekArgs(_Args):
    days_each_side: int | None = Field(None, ge=1, le=MAX_DAYS, description=(
        f"Bugünden HER İKİ YÖNE kaç gün: yaklaşanlar için ileri, yeni not/duyuru için geri (varsayılan "
        f"{DEFAULT_DAYS}). 7 = geçen 7 gün + gelecek 7 gün."))
    days: int | None = Field(None, ge=1, le=MAX_DAYS, description="Eski ad; days_each_side ile aynı.")


class NoArgs(_Args):
    pass


class ExamsArgs(_CourseArg):
    days: int = Field(60, ge=1, le=365, description="Şu andan kaç gün ileriye bakılsın.")
    include_past: bool = Field(False, description="Geçmiş sınavlar da (son bir yıl).")


class AcademicArgs(_Args):
    letters: bool = Field(False, description="Dönem dönem harf notları da dönsün.")
    semester: str = Field("", description="Yalnızca bu dönemin harf notları, ör. '2025-2026 Spring'.")


class CurriculumArgs(_Args):
    status: str = Field("", description="Yalnızca bu durumdakiler: 'Successful', 'Not graded' (şu an alınan), "
                                        "'Not taken'. Boş: hepsi.")


class ProjectGpaArgs(_Args):
    letters: dict[str, str] = Field(default_factory=dict,
                                    description="Ders kodu → senaryo harfi, ör. {\"CTIS 365\": \"B+\"}.")
    default_letter: str = Field("", max_length=2,
                                description="Listede olmayan bu dönem derslerinin harfi, ör. 'A' (hepsinden A).")
    include_remaining: bool = Field(False, description=("Müfredatta kalan (henüz alınmamış) dersleri ve seçmeli "
                                                        "yuvalarını da ekle: 'mezun olurken', 'kalan dönemler' için."))
    remaining_letter: str = Field("", max_length=2, description="Kalan derslerin harfi; boşsa default_letter.")
    assumed_credits: float = Field(3.0, gt=0, le=10, description="Kredisi bilinmeyen kalan ders için varsayılan kredi.")
    credits: dict[str, float] = Field(default_factory=dict,
                                      description="Kalan bir dersin kredisi biliniyorsa, ör. {\"CTIS 411\": 4}.")


class ScheduleArgs(_Args):
    day: str = Field("", description="Gün: 'bugün', 'yarın', 'pazartesi', 'monday' … Boş: tüm hafta.")


class ChangesArgs(_CourseArg):
    days: int = Field(DEFAULT_DAYS, ge=1, le=MAX_DAYS, description="Son kaç günün değişiklikleri.")
    unseen_only: bool = Field(False, description="Yalnızca kullanıcının henüz görmediği değişiklikler.")


class MarkSeenArgs(_Args):
    ids: list[int] = Field(default_factory=list, max_length=500,
                           description="Görüldü işaretlenecek değişikliklerin id'leri (list_changes'teki 'id').")
    until: str | None = Field(None, description=(
        "Bu andan (dahil) önce yakalanan bütün görülmemiş değişiklikleri işaretle; ISO tarih/saat, ör. "
        "'2026-11-28T18:00' (yerel saat) ya da list_changes'teki 'at_local'."))

    @model_validator(mode="after")
    def _one(self) -> MarkSeenArgs:
        if not self.ids and not self.until:
            raise ValueError("ids ya da until verilmeli")
        return self


class GradeArgs(_Args):
    course: str = Field(min_length=1, description="Ders kodu ya da adı, ör. 'CTIS 365'.")
    targets: list[float | str] = Field(default_factory=list, max_length=10, description=(
        "Hedefler: 100 üzerinden yüzde ya da harf (syllabus'ta harf tablosu varsa), ör. ['B+', 75]. Boş: harf "
        "tablosu biliniyorsa geçer harflerin alt sınırları, yoksa 50, 60, 70, 80, 90."))

    @field_validator("targets")
    @classmethod
    def _in_range(cls, v: list[float | str]) -> list[float | str]:
        for t in v:
            if isinstance(t, str):
                if not re.fullmatch(r"\s*(?:[A-Fa-f][+-]?|F/FX|FX|FZ|\d+(?:[.,]\d+)?)\s*", t):
                    raise ValueError(f"hedef harf (ör. 'B+') ya da 0–100 sayı olmalı: {t!r}")
                if t.strip()[0].isdigit() and not 0 <= float(t.replace(",", ".")) <= 100:
                    raise ValueError("hedefler 0–100 arası olmalı")
            elif not 0 <= t <= 100:
                raise ValueError("hedefler 0–100 arası olmalı")
        return v


# -- handler'lar -------------------------------------------------------------------------

def calc_needed_grade(ctx: ToolContext, args: GradeArgs) -> dict[str, Any]:
    course = _course(ctx, args.course)
    assert course is not None  # min_length=1
    try:
        plan = build_grade_plan(ctx.store, course, tuple(args.targets) or None)
    except TargetError as exc:
        raise ToolError(exc.code, exc.message, **exc.extra) from None
    if not plan["components"]:
        raise ToolError("no_weights", f"{course.label} için ağırlık yok: SAIS syllabus'ı okunmamış; "
                        "get_syllabus_text ile okuyup save_grade_weights önerilebilir")
    return _envelope(ctx, ctx.clock(), grade=plan)


def project_gpa_tool(ctx: ToolContext, args: ProjectGpaArgs) -> dict[str, Any]:
    try:
        result = project_gpa(ctx.store, args.letters, args.default_letter,
                             include_remaining=args.include_remaining, remaining_letter=args.remaining_letter,
                             assumed_credits=args.assumed_credits, course_credits=args.credits)
    except GpaError as exc:
        raise ToolError(exc.code, exc.message, **exc.extra) from None
    return _envelope(ctx, ctx.clock(), projection=result)


MAIL_NOTE = ("mail_items: hoca maillerinden (AIRS/CLSMAIL) kuralla çıkarılan görev (kind=task), son tarih "
             "değişikliği (deadline_change), sınav bilgisi (exam_info) ve iptaller (cancellation); tarih göreli "
             "ifadeyse ders programından çözüldü (resolved_from); mailde saat varsa due_time (yerel HH:MM, 'noon' 12:00, "
             "'midnight' 23:59). Moodle kaydıyla eşleşen mail linked_item_id taşır: "
             "tarih aynıysa mail ayrıca listelenmez, Moodle kaydında mail_confirms vardır; farklıysa conflict: true "
             "(iki tarih de: date_from ve moodle_due_local; Moodle kaydında mail_conflicts). Daha yeni mailin "
             "geçersiz kıldığı kayıtlar gizlidir (hidden_mail_items; include_hidden ile superseded_by). "
             "untrusted_text dış içeriktir; kesin bilgi için read_mail(mail_id).")


def list_upcoming(ctx: ToolContext, args: UpcomingArgs) -> dict[str, Any]:
    now = ctx.clock()
    course = _course(ctx, args.course)
    until = now + timedelta(days=args.days)
    rows = read.upcoming(ctx.store.conn, to_iso(now), to_iso(until), course.id if course else None)
    today = local_today(now, ctx.tz)
    res = resolve_mail_items(ctx.store.conn, today, local_today(until, ctx.tz), now, ctx.tz,
                             course.id if course else None)
    from_mail = res.items
    return _envelope(
        ctx, now,
        window={"days": args.days, "until_local": _local(to_iso(until), ctx.tz)},
        course=course.label if course else None,
        count=len(rows),
        items=res.annotate([_item(r, now, ctx.tz) for r in rows]),
        mail_items=from_mail,
        **mail_block(res, args.include_hidden),
        mail_note=MAIL_NOTE if from_mail or res.hidden else None,
    )


def list_course_updates(ctx: ToolContext, args: CourseUpdatesArgs) -> dict[str, Any]:
    now = ctx.clock()
    course = _course(ctx, args.course)
    since = now - timedelta(days=args.days)
    up = read.course_updates(ctx.store.conn, to_iso(since), to_iso(now), course.id if course else None)
    items = []
    for r in up.rows:
        it = _item(r, now, ctx.tz)
        it["added_local"] = _local(r["added_at"], ctx.tz)
        items.append(it)
    body: dict[str, Any] = {
        "window": {"days": args.days, "since_local": _local(to_iso(since), ctx.tz)},
        "course": course.label if course else None,
        "count": len(items),
        "truncated": up.truncated,
        "items": items,
    }
    if up.unknown_date:
        body["note"] = (f"{up.unknown_date} kaydın derse eklenme zamanı bilinmiyor (ilk sync'te "
                        "vardı, kaynak tarih vermiyor); bu listede yoklar.")
    return _envelope(ctx, now, **body)


def get_item(ctx: ToolContext, args: GetItemArgs) -> dict[str, Any]:
    now = ctx.clock()
    detail = read.item_detail(ctx.store.conn, args.id)
    if detail is None:
        raise ToolError("item_not_found", f"{args.id} id'li kayıt yok")
    out = _item(detail.row, now, ctx.tz)
    if detail.row["removed_at"]:
        out["removed_local"] = _local(detail.row["removed_at"], ctx.tz)
    body = detail.body or ""
    out["untrusted_body"] = body[:BODY_MAX] or None
    out["body_truncated"] = len(body) > BODY_MAX
    if (detail.row["module"] or "") in ("file", "resource"):
        out["file"] = read.file_meta(ctx.store.conn, args.id)
    if detail.children_total:
        out["files"] = [{"id": c["id"], "untrusted_title": c["title"],
                         "added_local": _local(c["source_created_at"], ctx.tz)} for c in detail.children]
        out["files_total"] = detail.children_total
    return _envelope(ctx, now, item=out)


def list_grades(ctx: ToolContext, args: RequiredCourseArg) -> dict[str, Any]:
    now = ctx.clock()
    course = _course(ctx, args.course)
    assert course is not None  # min_length=1
    body: dict[str, Any] = course_grades(ctx.store, course, ctx.tz)
    body["note"] = (grades_note if body["count"] or body["course_total"]
                    else "Bu ders için Moodle ya da SAIS'te not kalemi yok ya da henüz sync edilmedi.")
    return _envelope(ctx, now, **body)


def list_recent_grades(ctx: ToolContext, args: RecentGradesArgs) -> dict[str, Any]:
    now = ctx.clock()
    course = _course(ctx, args.course)
    since = now - timedelta(days=args.days)
    rows = read.recent_grades(ctx.store.conn, to_iso(since), to_iso(now), course.id if course else None)
    return _envelope(
        ctx, now,
        window={"days": args.days, "since_local": _local(to_iso(since), ctx.tz)},
        course=course.label if course else None,
        count=len(rows),
        items=[common.grade_view(r, ctx.tz) for r in rows],
    )


def get_course_overview(ctx: ToolContext, args: RequiredCourseArg) -> dict[str, Any]:
    course = _course(ctx, args.course)
    assert course is not None
    return build_course(ctx.store, course, ctx.clock(), ctx.tz)


def get_week(ctx: ToolContext, args: WeekArgs) -> dict[str, Any]:
    return build_week(ctx.store, ctx.clock(), ctx.tz, args.days_each_side or args.days or DEFAULT_DAYS)


def mark_changes_seen(ctx: ToolContext, args: MarkSeenArgs) -> dict[str, Any]:
    """Değişiklikleri 'görüldü' işaretler (madde 13): yalnızca lokal bayrak, onay gerekmez. CLI'nın
    `odtu changes` sonrası attığı damgayla aynı (Store.mark_changes_seen)."""
    now = ctx.clock()
    marked = 0
    with ctx.store.transaction():
        if args.ids:
            marked += ctx.store.mark_changes_seen(args.ids, to_iso(now))
        if args.until:
            try:
                until = datetime.fromisoformat(args.until)
            except ValueError:
                raise ToolError("invalid_arguments", f"until ISO tarih/saat olmalı: {args.until!r}") from None
            if until.tzinfo is None:
                until = until.replace(tzinfo=ZoneInfo(ctx.tz))
            marked += ctx.store.mark_changes_seen_until(to_iso(until), to_iso(now))
    left = ctx.store.conn.execute("SELECT COUNT(*) FROM changes WHERE seen_at IS NULL").fetchone()[0]
    return _envelope(ctx, now, marked=marked, unseen_left=int(left))


def list_changes(ctx: ToolContext, args: ChangesArgs) -> dict[str, Any]:
    # Okuma tool'u depoya yazmaz; görüldü damgası için mark_changes_seen (ya da terminalde `odtu changes`).
    now = ctx.clock()
    course = _course(ctx, args.course)
    data = build_changes(ctx.store, now, ctx.tz, days=args.days, unseen_only=args.unseen_only,
                         course_id=course.id if course else None, per_course=20)
    data.pop("ids", None)
    return _envelope(ctx, now, course=course.label if course else None, **data)


def get_exams(ctx: ToolContext, args: ExamsArgs) -> dict[str, Any]:
    course = _course(ctx, args.course)
    return build_exams(ctx.store, ctx.clock(), ctx.tz, days=None if args.include_past else args.days,
                       include_past=args.include_past, course_id=course.id if course else None)


def get_attendance(ctx: ToolContext, args: _CourseArg) -> dict[str, Any]:
    course = _course(ctx, args.course)
    return build_attendance(ctx.store, ctx.clock(), ctx.tz, course.id if course else None)


def get_academic_status(ctx: ToolContext, args: AcademicArgs) -> dict[str, Any]:
    return build_academic(ctx.store, ctx.clock(), ctx.tz, letters=args.letters,
                          semester=args.semester.strip() or None)


def get_curriculum(ctx: ToolContext, args: CurriculumArgs) -> dict[str, Any]:
    status = args.status.strip() or None
    if status and status.lower() not in ("successful", "not graded", "not taken"):
        raise ToolError("bad_status", "status 'Successful', 'Not graded' ya da 'Not taken' olmalı")
    return build_curriculum(ctx.store, ctx.clock(), ctx.tz, status=status)


def get_syllabus(ctx: ToolContext, args: RequiredCourseArg) -> dict[str, Any]:
    course = _course(ctx, args.course)
    assert course is not None  # min_length=1
    return build_syllabus(ctx.store, course, ctx.clock(), ctx.tz)


def get_schedule(ctx: ToolContext, args: ScheduleArgs) -> dict[str, Any]:
    now = ctx.clock()
    weekday = None
    if args.day.strip():
        weekday = parse_day(args.day, now, ctx.tz)
        if weekday is None:
            raise ToolError("bad_day", "gün anlaşılamadı; 'bugün', 'yarın' ya da gün adı verin")
    return build_schedule(ctx.store, now, ctx.tz, weekday)


def sync_status(ctx: ToolContext, args: NoArgs) -> dict[str, Any]:
    now = ctx.clock()
    runs = read.last_runs(ctx.store.conn)
    last = {}
    for source, r in sorted(runs.items()):
        last[source] = {"started_local": _local(r["started_at"], ctx.tz),
                        "finished_local": _local(r["finished_at"], ctx.tz),
                        "ok": None if r["ok"] is None else bool(r["ok"]),
                        "baseline": bool(r["baseline"]),
                        "error_codes": r["error"]}
    idx = read.file_index_state(ctx.store.conn)
    from odtu_asistan.extract import ocr_available

    return _envelope(ctx, now, last_runs=last,
                     file_index={"indexed": idx.indexed, "unreadable": idx.unreadable, "pending": idx.pending,
                                 "unreadable_files": read.unreadable_files(ctx.store.conn),
                                 "ocr_available": ocr_available()},
                     course_sources=read.course_sources(ctx.store.conn))


TOOLS = (
    Tool(
        name="list_upcoming",
        description=("Son tarihi yaklaşan ödev ve quizleri listeler (şu andan itibaren `days` gün). "
                     "Her kayıtta yerel saatle son tarih, kalan süre ve teslim durumu vardır. overdue yalnızca son "
                     "tarih geçmiş VE teslim edilmemişse true'dur; teslim edilmiş ödevde submitted_late (teslim "
                     "son tarihten sonra mı; zaman bilinmiyorsa null) vardır. mail_items: hoca "
                     "maillerinden (AIRS/CLSMAIL) çıkarılan görevler (kind=task, ör. 'bir sonraki derse laptop "
                     "getir') ve ders/lab iptalleri (kind=cancellation), source=mail; göreli tarihler ders "
                     "programından çözülür (resolved_from)."),
        params=UpcomingArgs, handler=list_upcoming, level=Level.READ,
    ),
    Tool(
        name="list_course_updates",
        description=("Son `days` günde derslere eklenen dosya, klasör, bağlantı, ödev, quiz ve "
                     "duyuruları en yeniden eskiye listeler."),
        params=CourseUpdatesArgs, handler=list_course_updates, level=Level.READ,
    ),
    Tool(
        name="get_item",
        description=("Tek bir kaydın ayrıntısı: ödev açıklaması, duyuru metni, klasördeki dosyalar. Dosya "
                     "kayıtlarında `file`: ad, tür, boyut, klasör yolu, Moodle açıklaması ve indekslenmiş metnin kısa "
                     "önizlemesi. id diğer tool'ların çıktısından alınır."),
        params=GetItemArgs, handler=get_item, level=Level.READ,
    ),
    Tool(
        name="list_grades",
        description=("Bir dersin notları: Moodle not defteri (notu, aralığı, yüzdesi, ağırlığı, hocanın "
                     "yorumu, ders toplamı) ve Moodle'da karşılığı olmayan SAIS notları; her kalemde 'source'. "
                     "Moodle esastır: aynı not iki yerde varsa (tür+numara, SAIS açıklaması↔Moodle başlığı, aynı "
                     "aralık/değer skoruyla eşleşir) SAIS'inki gizlenir: stars_shadowed (başlıklar) ve "
                     "stars_shadowed_items (shadowed_by: Moodle kaleminin id'si, match_score, match_reasons). "
                     "Emin olunamayan eşleşmeler gizlenmez, match_suggestions'da uyarıyla döner. "
                     "Değerler kaynağın gösterdiği gibidir (grade '4,5', range '0–5'); yanında sayısal grade_value, "
                     "range_min, range_max."),
        params=RequiredCourseArg, handler=list_grades, level=Level.READ,
    ),
    Tool(
        name="list_recent_grades",
        description=("Son `days` günde girilen (görünür hale gelen) notlar, en yeniden eskiye. Moodle'daki aynı notun "
                     "SAIS kopyası listelenmez."),
        params=RecentGradesArgs, handler=list_recent_grades, level=Level.READ,
    ),
    Tool(
        name="get_course_overview",
        description=("Bir dersin tam özeti: hoca ve asistanlar, katılımcı sayıları, grubum, notlar, "
                     "yaklaşan teslimler ve son eklenenler."),
        params=RequiredCourseArg, handler=get_course_overview, level=Level.READ,
    ),
    Tool(
        name="get_week",
        description=("Haftalık özet: yaklaşan teslim/quizler, süresi geçmiş teslim edilmemiş ödevler, "
                     "yeni notlar, yeni duyurular, derslere eklenenler ve hoca maillerinden görev/iptaller "
                     "(from_mail, source=mail). Pencere bugünden her iki yöne days_each_side gün. course_sources: "
                     "hangi ders hangi kaynakta (Moodle/SAIS) ve neden. 'Bu hafta ne var' için en iyisi."),
        params=WeekArgs, handler=get_week, level=Level.READ,
    ),
    Tool(
        name="list_changes",
        description=("Sync'lerin yakaladığı değişiklikler, derse göre: yeni ödev/quiz/duyuru/dosya, "
                     "son tarihi değişen (eski ve yeni tarih), kaldırılan, girilen ya da değişen not. "
                     "'important' alanı kullanıcının bir şey yapması gerekebilecekleri işaretler: son tarih "
                     "değişikliği ancak en az 30 dk öne çekildiyse ya da en az 24 saat değiştiyse önemlidir (küçük "
                     "kaymalar kayıtlıdır, important=false); duplicate_of: Moodle'daki aynı notun SAIS kopyası. "
                     "'Son bakıştan beri ne değişti' için unseen_only=true."),
        params=ChangesArgs, handler=list_changes, level=Level.READ,
    ),
    Tool(
        name="mark_changes_seen",
        description=("Değişiklikleri 'görüldü' işaretler (lokal bayrak; Moodle/SAIS/maile dokunmaz, onay gerekmez): "
                     "ids (list_changes'teki id'ler) ya da until (bu ana kadar yakalanan bütün görülmemişler). "
                     "Kullanıcıya değişiklikleri gösterdikten sonra çağır; sonra list_changes(unseen_only=true) "
                     "onları döndürmez. Sonuç: marked, unseen_left."),
        params=MarkSeenArgs, handler=mark_changes_seen, level=Level.DRAFT,
    ),
    Tool(
        name="get_academic_status",
        description=("SAIS akademik durumu: CGPA, standing, sınıf, dönem dönem GPA/CGPA ve krediler; "
                     "letters=true ile harf notları (dönem, ders, harf, kredi). 'profile' altında danışman, ders yükü "
                     "sınırları, AGPA ve sıralama, burs, çekilme (withdraw) hakları ve son tarihi, müfredat "
                     "ilerleme sayıları. Değerler SAIS'in gösterdiği gibidir; GPA'yı kendin hesaplama, "
                     "'şu harfleri alsam' senaryoları için project_gpa kullan."),
        params=AcademicArgs, handler=get_academic_status, level=Level.READ,
    ),
    Tool(
        name="get_curriculum",
        description=("SAIS müfredatı: bölüm programındaki her ders (yıl, dönem, kod, durum, harf, kredi), "
                     "seçmeli yuvaları ve onları karşılayan ders, tekrar alınanların eski denemeleri, "
                     "seçmeli grupları ve 'kaç ders kaldı' sayıları. 'Mezuniyete ne kaldı' için. Kredi project_gpa ile "
                     "aynı kaynaktandır: credits_source curriculum (müfredat satırı) | course_credits (SAIS ders "
                     "kredisi; seçmeli yuvasında credits_typical) | null."),
        params=CurriculumArgs, handler=get_curriculum, level=Level.READ,
    ),
    Tool(
        name="get_syllabus",
        description=("Bir dersin birleşik syllabus'ı: değerlendirme kalemleri ve ağırlıkları, devam kuralları "
                     "(ders/lab ayrı; yüzde ya da en çok kaçırılabilecek saat; sonucu FZ/bileşen sıfır/finale "
                     "giremez), FZ puan eşikleri. Kurallar ve ağırlıklar Moodle syllabus'ı (hocanın dosyası, sync'te "
                     "ayrıştırılır) esas alınarak birleştirilmiştir, yoksa SAIS; her kaydın kaynağı `source`'ta, "
                     "çelişkiler `conflicts` alanında. letter_scale: syllabus'taki harf tablosu [{letter, min, max}] "
                     "(boundary_rule: explicit | unknown — unknown ise sınır puanı alt sınırın harfine dahil "
                     "sayılır); fz_condition: FZ koşul ağacı. `syllabus` alanı SAIS sayfası (koordinatör, önkoşul, "
                     "haftalık konular)."),
        params=RequiredCourseArg, handler=get_syllabus, level=Level.READ,
    ),
    Tool(
        name="calc_needed_grade",
        description=("Not hesabı (`odtu grade` ile aynı): birleşik syllabus ağırlıkları (Moodle esas, yoksa "
                     "SAIS; `weights_source`/`rule_source`) ve bulunan notlarla bileşen bileşen puan, toplanan "
                     "puan, kalan ağırlık, her hedef için kalanlardan gereken ortalama (needed_avg_rest) ve "
                     "finalden gereken not (needed_final_if_rest_at_avg); 0–100'e kesilir, already_secured / "
                     "unreachable / final_above_100 bayrakları. Hesap Moodle 'Ders toplamı' ile yalnızca Moodle "
                     "kaynaklı bileşenler üzerinden doğrulanır (`course_total_check`: matches, detail, ±0.5 tolerans, "
                     "weighting_differs = Moodle not defteri ağırlıkları syllabus'tan farklı, hata değil; "
                     "karşılaştırılamıyorsa null ve `course_total_check_reason`). FZ: fz.points_rules her eşiği değerlendirir (threshold, "
                     "measure accumulated_points|average_of_graded|both, current_points, current_average, "
                     "remaining_before_deadline, status, basis = yapılan hesap). fz.condition FZ'nin hata cinsinden "
                     "mantık ağacıdır ({op: and|or|unknown, terms} / {ref: 'attendance:<scope>[:<kind>]' | "
                     "'points:<n>'}); fz.terms her terimin durumu, fz.status ok|pending|at_risk|failed|unknown "
                     "(bilinmeyen terim sonucu değiştirebiliyorsa unknown). Her bileşende match_confidence "
                     "(manual|high|medium|low), match_reason ve matched_items (notlu ya da notsuz bağlanan kalemler; "
                     "notsuzlar öneridir); bileşene bağlanmayan notlar unmatched_items. Eşleştirme yanlışsa "
                     "set_grade_mapping. Sayıları aynen aktar, kendin hesaplama; "
                     "not eşleştirmesi başlıktan tahmindir, 'note' ve 'warnings'i söyle."),
        params=GradeArgs, handler=calc_needed_grade, level=Level.READ,
    ),
    Tool(
        name="project_gpa",
        description=("GPA/CGPA senaryosu: bu dönemin dersleri verilen harflerle biterse dönem GPA'sı ve CGPA "
                     "kaç olur ('hepsinden A alsam', 'CTIS 365'ten C alsam'); include_remaining=true ile müfredatta "
                     "kalan tüm dersler de (ör. remaining_letter='A') eklenir: 'kalan dönemler', 'mezun olurken "
                     "ortalamam'. Hesabı kod yapar (SAIS toplamları, Bilkent harf puanları, tekrar alınan derste "
                     "eski not çıkar). Harf verilmeyen ders için default_letter; eksikse hata ders listesini "
                     "döner. Sonuçtaki varsayımları (credits_assumed, excluded_no_gpa) kullanıcıya söyle; "
                     "sayıları aynen aktar, kendin hesaplama."),
        params=ProjectGpaArgs, handler=project_gpa_tool, level=Level.READ,
    ),
    Tool(
        name="get_exams",
        description=("SAIS sınav takvimi: sınav adı, türü (Quiz/Midterm/Final/Other), başlangıç "
                     "(due_local, gerçek başlangıç saati), bitiş (ends_local), derslik (untrusted_location), "
                     "kalan süre. Varsayılan önümüzdeki 60 gün; include_past=true geçmişi de verir."),
        params=ExamsArgs, handler=get_exams, level=Level.READ,
    ),
    Tool(
        name="get_attendance",
        description=("Devam durumu: SAIS kayıtları (oran, oturum, toplam/kaçırılan saat) + birleşik syllabus'tan "
                     "sınırlar (`limits`: ders ve lab ayrı; saat sınırı doğrudan, yüzde sınırı syllabus'taki hafta "
                     "sayısıyla saate çevrilir; her satırda `rule_source` moodle|stars). Tek karar alanı `status`: "
                     "ok|warning|critical|exceeded|unknown (unknown: o kapsamda yoklama kaydı ya da kural yok; `reason`). "
                     "Ders geneli bilinen satırların en kötüsü; karışıksa `has_unknown_scopes: true`. Kaydı olmayan "
                     "dersler `record_count: 0` ile, eski kayıtlar "
                     "`stale_records` ile işaretli. Ders verilirse her oturumun kaydı. `limit` DEPRECATED (bir sürüm "
                     "daha döner): bağlayıcı limits[] satırının kopyasıdır, limits[] kullan. Sayıları aynen aktar."),
        params=_CourseArg, handler=get_attendance, level=Level.READ,
    ),
    Tool(
        name="get_schedule",
        description=("SAIS haftalık ders programı: gün, saat aralığı, ders, derslik, tür (ders/lab) ve bloğun saat "
                     "saat dilimleri (slots: start, end, spare — SAIS'in '(Spare Hour)' işareti aynen). "
                     "day ile tek gün ('bugün', 'yarın', 'salı'). Önümüzdeki 7 gün içinde hocanın mailiyle iptal "
                     "edilen blok cancelled=true (cancelled_date, cancel_mail_id) taşır."),
        params=ScheduleArgs, handler=get_schedule, level=Level.READ,
    ),
    Tool(
        name="sync_status",
        description=("Her veri kaynağının (Moodle, SAIS) son sync zamanı, başarılı olup olmadığı, "
                     "hata kodları ve verinin eski olup olmadığı. course_sources: her ders hangi kaynakta "
                     "(moodle/stars/schedule) ve neden (ör. Moodle sayfası yok, 0 kredi). file_index: indekslenen/"
                     "okunamayan/bekleyen dosya sayıları, unreadable_files (ad, ders, reason: image_only | no_text | "
                     "unsupported | too_large | error) ve ocr_available. 'Veri güncel mi' için."),
        params=NoArgs, handler=sync_status, level=Level.READ,
    ),
)


def build_registry(ceiling: Level = Level.READ) -> Registry:
    from odtu_asistan.tools import (  # bu modülün argüman modellerini kullanırlar
        files,
        mail,
        people,
        syllabus,
    )

    reg = Registry(ceiling=ceiling)
    for tool in (*TOOLS, *people.TOOLS, *files.TOOLS, *syllabus.TOOLS, *mail.TOOLS):
        reg.register(tool)

    # Yetenek listesi registry'nin kendisinden üretilir: yeni tool eklenince kendiliğinden güncel.
    def list_features(ctx: ToolContext, args: NoArgs) -> dict[str, Any]:
        # Bu istemcinin gerçekten çağırabildiği tool'lar: MCP'de sunucunun listesi, CLI/ajan için registry.
        live = {t.name for t in reg.visible() if t.live}
        tools = ctx.feature_tools if ctx.feature_tools is not None else reg.visible()
        return {"now_local": common.envelope(ctx.store, ctx.clock(), ctx.tz)["now_local"],
                "client": ctx.client, **build_features(tools, live=live, stars_auto_login=ctx.stars_auto_login)}

    reg.register(Tool(
        name="list_features",
        description=("Asistanın neler yapabildiği: bu istemcide çağrılabilen tool'lar (koddaki tanımlardan "
                     "üretilir), CLI komutları, veri kaynakları ve sınırlar."),
        params=NoArgs, handler=list_features, level=Level.READ,
    ))
    return reg
