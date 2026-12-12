"""SAIS görünümleri: sınavlar, devam, haftalık program. CLI ve tool'lar aynı sözlükleri kullanır.

Oranlar SAIS'in kendi hesapladığı değerlerdir; kod yalnızca saat sayar (kaçırılan
saat = oturum saati − katılınan), model hiçbir şey hesaplamaz (mimari kural 6).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from odtu_asistan.services import common
from odtu_asistan.services.common import envelope, item_view
from odtu_asistan.services.gpa import credit_summary
from odtu_asistan.store import read
from odtu_asistan import i18n
from odtu_asistan.store.repo import Store
from odtu_asistan.timeutil import to_iso

WEEKDAYS_TR = i18n.WEEKDAYS["tr"]   # girdi ayrıştırma (parse_day); çıktıdaki gün adı i18n.weekday
_DAY_ALIASES = {
    **{d.lower(): i for i, d in enumerate(WEEKDAYS_TR)},
    **{d: i for i, d in enumerate(("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"))},
    **{d: i for i, d in enumerate(("pzt", "sal", "çar", "per", "cum", "cmt", "paz"))},
    "carsamba": 2, "persembe": 3, "sali": 1,
}


def parse_day(text: str, now: datetime, tz: str) -> int | None:
    """'bugün', 'yarın', 'pazartesi', 'monday', 'pzt' → 0..6. Tanınmazsa None."""
    t = text.strip().lower()
    today = now.astimezone(ZoneInfo(tz)).weekday()
    if t in ("bugün", "bugun", "today"):
        return today
    if t in ("yarın", "yarin", "tomorrow"):
        return (today + 1) % 7
    return _DAY_ALIASES.get(t)


def _exam_view(row: Any, now: datetime, tz: str) -> dict[str, Any]:
    v = item_view(row, now, tz)
    v["exam_type"] = (row["module"] or "").capitalize() or None
    if row["body"]:
        v["untrusted_details"] = row["body"]
    return v


def build_exams(store: Store, now: datetime, tz: str, *, days: int | None = None,
                include_past: bool = False, course_id: int | None = None) -> dict[str, Any]:
    since = to_iso(now - timedelta(days=365)) if include_past else to_iso(now)
    until = to_iso(now + timedelta(days=days)) if days else None
    rows = read.exams(store.conn, since, until, course_id)
    from odtu_asistan.services.planning import CONFLICT_DAYS, exam_conflicts

    body: dict[str, Any] = {"count": len(rows), "exams": [_exam_view(r, now, tz) for r in rows],
                            "window_days": days, "include_past": include_past,
                            "conflicts": exam_conflicts(store, now, tz, days=days or CONFLICT_DAYS)}
    if not rows and read.freshness(store.conn, "stars").last_ok_at is None:
        body["note"] = "SAIS henüz okunmadı; sınavlar SAIS'ten gelir (`odtu sais sync`)."
    return envelope(store, now, tz, **body)


def hours_value(x: float | None) -> float | int | None:
    if x is None:
        return None
    return int(x) if float(x).is_integer() else round(float(x), 2)


STALE_WEEKS = 2   # programda ders varken bu kadar haftadır yeni yoklama yoksa kayıt eski sayılır
SEMESTER_WEEKS_DEFAULT = 14
ATTENDANCE_NOTE = "Oran SAIS'in gösterdiği değerdir; kaçırılan saat kayıtlardan sayılır."
ATTENDANCE_LIMIT_NOTE = ("Sınırlar birleşik syllabus'tan (Moodle esas, yoksa SAIS; `rule_source`). Saat sınırı "
                         "('en çok N saat') doğrudan kullanılır; yüzde sınırı haftalık program saati × syllabus'taki "
                         f"hafta sayısıyla (bulunamazsa {SEMESTER_WEEKS_DEFAULT} hafta varsayımı, `weeks_source`) "
                         "saate çevrilir. Ders ve lab ayrı satırdır.")
ATTENDANCE_STATUS_NOTE = ("status: ok | warning (iki haftalık dersten az pay ya da SAIS oranı şu an sınırın altında) | "
                        "critical (bir haftalık dersten az pay) | exceeded (pay bitti) | unknown (o kapsamda yoklama "
                        "kaydı yok ya da kural yok; reason). Ders geneli bilinen satırların en kötüsüdür; bilinen ve "
                        "bilinmeyen satırlar karışıksa has_unknown_scopes: true. below_now: SAIS'in şimdiki "
                        "oranı yüzde sınırının altında (dönem sonu değil); over_budget: kaçırılan saat dönem payını "
                        "aştı.")



def build_attendance(store: Store, now: datetime, tz: str, course_id: int | None = None) -> dict[str, Any]:
    """Ders başına SAIS devamı + birleşik syllabus'tan sınırlar (ders ve lab ayrı).

    Kaydı hiç olmayan ama programda olan dersler de listelenir (`record_count: 0`); kural yine gösterilir.
    """
    from odtu_asistan.services.planning import (
        SEMESTER_WEEKS,
        attendance_limits,
        course_attendance_limits,
        rollup_status,
        weekly_hours,
    )

    primary = {a["course"]: a for a in attendance_limits(store)}
    with_records = {int(s["course_id"]): s for s in read.attendance_summaries(store.conn)}
    weekly = weekly_hours(store)
    ids = set(with_records) | set(weekly) | {int(r["course_id"]) for r in store.conn.execute(
        "SELECT course_id FROM attendance_summary")}
    courses = {int(r["id"]): r for r in store.conn.execute("SELECT id, code, name FROM courses")}
    today = now.astimezone(ZoneInfo(tz)).date()
    summaries = []
    for cid in sorted(ids, key=lambda i: (courses[i]["code"] or courses[i]["name"] or "") if i in courses else ""):
        if cid not in courses or (course_id is not None and cid != course_id):
            continue
        label = courses[cid]["code"] or courses[cid]["name"]
        s = with_records.get(cid)
        rows = read.attendance(store.conn, cid)
        summ = store.conn.execute("SELECT ratio_text, ratio FROM attendance_summary WHERE course_id = ?",
                                  (cid,)).fetchone()
        limits = course_attendance_limits(store, cid, summ["ratio"] if summ else None)
        status, unknown_scopes = rollup_status(limits)
        entry: dict[str, Any] = {
            "course": label, "ratio": summ["ratio_text"] if summ else None,
            "sessions": s["sessions"] if s else 0, "record_count": len(rows),
            "hours": hours_value(s["hours"]) if s else 0, "missed_hours": hours_value(s["missed"]) if s else 0,
            "limits": limits,
            "status": status, "has_unknown_scopes": unknown_scopes,
            "rule_source": sorted({e["rule_source"] for e in limits}) or None,
        }
        unrecorded = [r for r in rows if r["attended"] is None or r["hours"] is None]
        if unrecorded:
            rec = [r for r in rows if r["attended"] is not None and r["hours"] is not None]
            rec_hours = sum(float(r["hours"]) for r in rec)
            entry["unrecorded_sessions"] = len(unrecorded)
            entry["unrecorded_hours"] = hours_value(sum(float(r["hours"] or 0) for r in unrecorded))
            entry["ratio_recorded"] = (f"{100 * sum(float(r['attended']) for r in rec) / rec_hours:.2f}%"
                                       if rec_hours else None)
            entry["unrecorded_note"] = (f"{len(unrecorded)} oturumun yoklaması işlenmemiş (SAIS'te boş); "
                                        "kaçırılmış sayılmadı. SAIS'in oranı bu saatleri devamsız sayar, "
                                        "ratio_recorded yalnızca işlenmiş oturumlardandır.")
        if not limits:
            entry["reason"] = ("syllabus'ta devam kuralı bulunamadı" + ("" if rows else " ve SAIS'te yoklama yok"))
        elif status == "unknown":
            entry["reason"] = "SAIS'te bu dersin (ya da kuralın kapsamının) yoklaması yok; kaçırılan saat bilinmiyor"
        if not rows:
            entry["note"] = "SAIS'te yoklama girilmemiş"
        else:
            last = max(r["date"] for r in rows if r["date"]) if any(r["date"] for r in rows) else None
            entry["last_record_date"] = last
            if last and weekly.get(cid):
                gap = (today - datetime.fromisoformat(last).date()).days
                entry["stale_records"] = gap >= STALE_WEEKS * 7
                if entry["stale_records"]:
                    entry["note"] = (f"programda ders olduğu hâlde {gap // 7} haftadır yeni yoklama yok "
                                     f"(son kayıt {last}); oran ve kaçırılan saat eksik olabilir")
            else:
                entry["stale_records"] = False
        if course_id is not None:
            entry["records"] = [{"untrusted_title": r["title"], "date": r["date"],
                                 "attended": hours_value(r["attended"]), "hours": hours_value(r["hours"]),
                                 "missed": bool(r["hours"] is not None and r["attended"] is not None
                                                and r["attended"] < r["hours"]),
                                 **({"unrecorded": True} if r["attended"] is None else {})} for r in rows]
        if label in primary:
            entry["limit"] = {k: v for k, v in primary[label].items() if k != "limits"}
        summaries.append(entry)
    body: dict[str, Any] = {
        "courses": summaries,
        "note": ATTENDANCE_NOTE,
        "limit_note": ATTENDANCE_LIMIT_NOTE,
        "status_note": ATTENDANCE_STATUS_NOTE,
    }
    return envelope(store, now, tz, **body)


def merged_blocks(rows: list[Any]) -> list[dict[str, Any]]:
    """Ardışık saat dilimlerini (aynı gün, ders, derslik, tür) tek bloğa birleştirir."""
    out: list[dict[str, Any]] = []
    for r in rows:
        prev = out[-1] if out else None
        same = (prev and prev["weekday"] == r["weekday"] and prev["course"] == (r["course_code"] or "?")
                and prev["untrusted_room"] == r["room"] and prev["kind"] == r["kind"]
                and _gap_minutes(prev["end"], r["start"]) <= 15)
        slot = {"start": r["start"], "end": r["end_"], "spare": bool(r["spare"])}
        if same:
            prev["end"] = r["end_"]
            prev["hours"] += 1
            prev["spare_hours"] += int(r["spare"])
            prev["slots"].append(slot)
            continue
        # slots: SAIS'in saat saat gösterdiği dilimler ve "(Spare Hour)" işareti aynen (madde 17).
        out.append({"weekday": r["weekday"], "day": i18n.weekday(r["weekday"]), "start": r["start"],
                    "end": r["end_"], "course": r["course_code"] or "?", "section": r["section"],
                    "untrusted_room": r["room"], "kind": r["kind"], "hours": 1, "spare_hours": int(r["spare"]),
                    "slots": [slot]})
    return out


def _gap_minutes(end: str, start: str) -> int:
    eh, em = (int(x) for x in end.split(":"))
    sh, sm = (int(x) for x in start.split(":"))
    return (sh * 60 + sm) - (eh * 60 + em)


def build_schedule(store: Store, now: datetime, tz: str, weekday: int | None = None) -> dict[str, Any]:
    rows = read.schedule(store.conn, weekday)
    blocks = merged_blocks(sorted(rows, key=lambda r: (r["weekday"], r["course_code"] or "", r["start"])))
    blocks.sort(key=lambda b: (b["weekday"], b["start"], b["course"]))
    cancelled = _mark_cancellations(store, blocks, now, tz)
    note = "'(Spare Hour)' SAIS'te yedek saat olarak işaretli dilimlerdir."
    if cancelled:
        note += (" cancelled=true: önümüzdeki 7 gündeki o ders/lab, hocanın mailine göre yapılmayacak "
                 "(cancelled_date, cancel_mail_id; ayrıntı read_mail).")
    body: dict[str, Any] = {"day": i18n.weekday(weekday) if weekday is not None else None, "blocks": blocks,
                            "note": note}
    return envelope(store, now, tz, **body)


def _mark_cancellations(store: Store, blocks: list[dict[str, Any]], now: datetime, tz: str) -> int:
    """Her bloğun önümüzdeki 7 gündeki tarihine düşen mail iptalini işaretler (madde 16)."""
    from odtu_asistan.services.mail_tasks import local_today, mail_items

    today = local_today(now, tz)
    cancels = mail_items(store.conn, today, today + timedelta(days=6), kind="cancellation")
    marked = 0
    for b in blocks:
        when = today + timedelta(days=(b["weekday"] - today.weekday()) % 7)
        scope = "lab" if "lab" in (b["kind"] or "").lower() else "lecture"
        for c in cancels:
            if c["course"] == b["course"] and c["scope"] in (scope, "all") \
                    and c["date_from"] <= when.isoformat() <= c["date_to"]:
                b.update(cancelled=True, cancelled_date=when.isoformat(), cancel_mail_id=c["mail_id"])
                marked += 1
                break
    return marked


# -- GPA / CGPA -------------------------------------------------------------------------------

def _semester_view(r: Any) -> dict[str, Any]:
    return {"semester": r["semester"], "gpa": r["gpa_text"], "cumgpa": r["cumgpa_text"],
            "standing": r["standing"], "credits": hours_value(r["credits"]),
            "in_progress": r["gpa_text"] is None}


def _is_summer(semester: str) -> bool:
    return semester.strip().casefold().endswith("summer")


def academic_summary(store: Store, tz: str) -> dict[str, Any] | None:
    """CGPA ve son tamamlanan dönem; SAIS hiç okunmadıysa None. Değerler SAIS'in gösterdiği gibidir.

    "Son dönem" son tamamlanan güz/bahar dönemidir; yaz okulu ondan sonra geldiyse
    `last_summer` olarak ayrıca verilir (yalnızca yaz okulu varsa son dönem odur).
    """
    st = read.academic_status(store.conn)
    sems = read.semesters(store.conn)
    if st is None and not sems:
        return None
    done = [s for s in sems if s["gpa_text"]]  # en yeni önce
    latest = done[0] if done else None
    last = next((s for s in done if not _is_summer(s["semester"])), latest)
    summer = latest if latest is not None and latest is not last else None
    return {
        "cgpa": st["cgpa_text"] if st else (latest["cumgpa_text"] if latest else None),
        "standing": st["standing"] if st else None,
        "class_year": st["class_year"] if st else None,
        "curriculum_semester": st["curriculum_semester"] if st else None,
        "last_semester": _semester_view(last) if last else None,
        "last_summer": _semester_view(summer) if summer else None,
        "current_semester": sems[0]["semester"] if sems and sems[0]["gpa_text"] is None else None,
    }


def build_academic(store: Store, now: datetime, tz: str, *, letters: bool = False,
                   semester: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "summary": academic_summary(store, tz),
        "semesters": [_semester_view(r) for r in read.semesters(store.conn)],
        "note": ("GPA/CGPA SAIS'in gösterdiği değerlerdir. Kredi soruları için `credits` (kodla sayıldı) "
                 "kullan; semesters[].credits'i toplama."),
    }
    credits = credit_summary(store.conn)
    if credits is not None:
        body["credits"] = credits
    from odtu_asistan.services.gpa import minor_summary

    minor = minor_summary(store.conn)
    if minor is not None:
        body["minor"] = minor
    prof = read.academic_profile(store.conn)
    if prof is not None and prof["rank"]:
        body["rank"] = {"rank": prof["rank"], "of": prof["rank_of"],
                        "note": "SAIS transkriptindeki son bölüm sıralaması (dönem sonu)."}
    if letters or semester:
        rows = read.letters(store.conn, semester)
        body["letters"] = [{"semester": r["semester"], "code": r["code"], "untrusted_name": r["name"],
                            "letter": r["letter"], "credits": hours_value(r["credits"]),
                            "repeating": r["repeating"]} for r in rows]
    profile = profile_view(store, now, tz)
    if profile is not None:
        body["profile"] = profile
    if body["summary"] is None:
        body["note"] = "SAIS henüz okunmadı; GPA/CGPA SAIS'ten gelir (`odtu sais sync`)."
    return envelope(store, now, tz, **body)


def day_blocks(store: Store, weekday: int) -> list[dict[str, Any]]:
    rows = read.schedule(store.conn, weekday)
    blocks = merged_blocks(sorted(rows, key=lambda r: (r["course_code"] or "", r["start"])))
    return sorted(blocks, key=lambda b: (b["start"], b["course"]))


def build_overview(store: Store, now: datetime, tz: str) -> dict[str, Any]:
    """`odtu stars`: Kemal'in SAIS öncelikleri sırasıyla."""
    today = now.astimezone(ZoneInfo(tz)).weekday()
    exams = build_exams(store, now, tz, days=21)
    att = build_attendance(store, now, tz)
    return envelope(store, now, tz,
                    academic=academic_summary(store, tz),
                    today={"day": i18n.weekday(today), "blocks": day_blocks(store, today)},
                    tomorrow={"day": i18n.weekday((today + 1) % 7), "blocks": day_blocks(store, (today + 1) % 7)},
                    exams=exams["exams"][:6], exams_total=exams["count"],
                    attendance=att["courses"])


# -- sayfa haritası: akademik profil, müfredat, syllabus -----------------------------------------

def _loads(text: str | None) -> Any:
    return json.loads(text) if text else None


def profile_view(store: Store, now: datetime, tz: str) -> dict[str, Any] | None:
    """Bilgi kartı (akademik alanlar), ders yükü sınırları, çekilme hakları, müfredat ilerlemesi."""
    p = read.academic_profile(store.conn)
    if p is None:
        return None
    withdraw = None
    if p["withdraw_limit"] is not None:
        local_now = now.astimezone(ZoneInfo(tz)).strftime("%Y-%m-%dT%H:%M")
        start, deadline = p["withdraw_start"], p["withdraw_deadline"]
        withdraw = {"limit": p["withdraw_limit"], "used": p["withdraw_used"], "remaining": p["withdraw_remaining"],
                    "period_start_local": start, "deadline_local": deadline,
                    "period_open": bool(start and deadline and start <= local_now <= deadline)}
    return {
        "advisor": {"untrusted_name": p["advisor_name"], "email": p["advisor_email"]} if p["advisor_name"] else None,
        "course_load": {"nominal_credits": p["nominal_credit_load"], "min_courses": p["course_load_min"],
                        "max_courses": p["course_load_max"]},
        "cohort": p["cohort"], "agpa": p["agpa"],
        "rank": f"{p['rank']}/{p['rank_of']}" if p["rank"] is not None else None,
        "scholarship": p["scholarship"],
        "withdrawal": withdraw,
        "curriculum_progress": _loads(p["curriculum_counts"]),
        "info_card_read_at": common.local_time(read.page_fetched_at(store.conn, "info_card"), tz),
    }


def build_curriculum(store: Store, now: datetime, tz: str, *, status: str | None = None) -> dict[str, Any]:
    rows = read.curriculum_items(store.conn)
    items = []
    for r in rows:
        if status and r["status"].lower() != status.lower():
            continue
        entry: dict[str, Any] = {"year": r["year"], "term": r["term"], "code": r["code"],
                                 "untrusted_name": r["name"], "elective": r["code"] is None, "status": r["status"],
                                 "grade": r["grade"], "credits": hours_value(r["credits_known"]),
                                 "credits_source": r["credits_source"], "semester": r["semester"]}
        if r["credits_source"] == "course_credits" and not r["credits_uniform"]:
            entry["credits_typical"] = True   # seçmeli yuvasının tipik kredisi; seçilecek derse göre değişebilir
        if r["taken_instead"]:
            entry["untrusted_taken_instead"] = r["taken_instead"]
        attempts = _loads(r["attempts"])
        if attempts:
            entry["earlier_attempts"] = attempts
        items.append(entry)
    p = read.academic_profile(store.conn)
    body: dict[str, Any] = {
        "program": p["curriculum_program"] if p else None,
        "counts": _loads(p["curriculum_counts"]) if p else None,
        "status_filter": status, "items": items,
        "elective_sets": [{"untrusted_name": s["name"], "required": s["required"], "set_code": s["set_code"]}
                          for s in read.elective_sets(store.conn)],
        "read_at": common.local_time(read.page_fetched_at(store.conn, "curriculum"), tz),
        "note": ("Durumlar SAIS müfredat sayfasının gösterdiğidir: Successful (tamamlandı), Not graded "
                 "(şu an alınıyor), Not taken (alınmadı). Seçmeli satırlarında code boştur."),
    }
    if not rows:
        body["note"] = "Müfredat henüz okunmadı; SAIS sync'i günde bir kez okur (`odtu sais sync`)."
    return envelope(store, now, tz, **body)


def build_syllabus(store: Store, course: read.CourseRef, now: datetime, tz: str) -> dict[str, Any]:
    """Birleşik syllabus: kurallar ve ağırlıklar Moodle syllabus'ı esas alınarak (yoksa SAIS).

    Üst düzey alanlar birleşik görünümdür (her kayıtta `source`); `syllabus` SAIS sayfasının
    kendisidir (koordinatör, ön koşul, haftalık konular) — geriye uyum için aynı biçimde kalır.
    """
    from odtu_asistan.services.syllabus_rules import unified_for

    u = unified_for(store.conn, course.id, tz).view()
    row, weights = read.syllabus(store.conn, course.id)
    stars_block = None
    if row is not None:
        total = sum(w["weight"] or 0 for w in weights)
        stars_block = {
            "semester": row["semester"], "section": row["section"],
            "untrusted_coordinator": row["coordinator"], "untrusted_instructors": _loads(row["instructors"]),
            "untrusted_prerequisites": row["prerequisites"],
            "untrusted_final_requirement": row["final_requirement"],
            "assessments": [{"untrusted_type": w["type"], "untrusted_label": w["label"], "count": w["count"],
                             "weight": hours_value(w["weight"])} for w in weights],
            "weights_total": hours_value(total),
            "untrusted_weekly_topics": _loads(row["weekly"]),
            "read_at": common.local_time(row["fetched_at"], tz)}
    weights_total = sum(a["weight"] for a in u["assessments"])
    if not u["assessments"] and not u["attendance_rules"] and not u["points_rules"] and stars_block is None:
        note = ("Bu dersin syllabus'ı henüz okunmadı: Moodle syllabus dosyası sync'te ayrıştırılır "
                "(başlığında syllabus/outline geçen dosya), SAIS syllabus'ı dönemde bir kez okunur.")
    else:
        note = ("Kurallar ve ağırlıklar Moodle syllabus'ı esas alınarak birleştirilmiştir (hocanın dosyası); "
                "Moodle'da yoksa SAIS kullanılır. Her kaydın kaynağı `source` alanında, iki kaynak çeliştiğinde "
                "ikisi de `conflicts`'te. Not/devam hesabı için calc_needed_grade ve get_attendance kullan; "
                "hesaplamayı tahminle yapma.")
    return envelope(store, now, tz, course=course.label, **u, weights_total=hours_value(weights_total),
                    syllabus=stars_block, note=note)
