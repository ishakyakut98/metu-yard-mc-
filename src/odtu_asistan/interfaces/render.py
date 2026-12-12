"""Görünüm modellerini (services/) terminal metnine çevirir. Hesap yapmaz, yalnızca biçimler.

Dış içerik (başlık, yorum, grup adı) terminale olduğu gibi basılır; kontrol
karakterleri `_clean` ile atılır ki bir başlık terminali bozamasın.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from odtu_asistan import i18n
from odtu_asistan.i18n import t
from odtu_asistan.services.changes import describe_change
from odtu_asistan.services.planning import attendance_warning_text, conflict_text

_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\x1b]")
FEEDBACK_MAX = 160


MAIL_KINDS = ("task", "cancellation", "deadline_change", "exam_info")


def _clean(text: Any) -> str:
    return _CTRL_RE.sub("", str(text or "")).replace("\n", " ").strip()


def _when(local_iso: str | None) -> str:
    if not local_iso:
        return "-"
    dt = datetime.fromisoformat(local_iso)
    return f"{dt:%d.%m %H:%M}"


def _day(local_iso: str | None) -> str:
    if not local_iso:
        return "-"
    dt = datetime.fromisoformat(local_iso)
    return f"{i18n.weekday(dt.weekday(), short=True)} {dt:%d.%m %H:%M}"


_KINDS = ("assignment", "quiz", "exam", "announcement")
_MODULES = ("resource", "file", "folder", "url", "page", "forum", "label", "lti", "bigbluebuttonbn", "book")


def _kind(it: dict[str, Any]) -> str:
    if it.get("kind") == "resource":
        module = it.get("module") or ""
        return t(f"module.{module}") if module in _MODULES else (module or t("module.other"))
    kind = it.get("kind") or ""
    return t(f"kind.{kind}") if kind in _KINDS else kind


def _status(it: dict[str, Any]) -> str:
    if it.get("kind") != "assignment":
        return ""
    if it.get("submitted") is True:
        return t("status.submitted")
    if it.get("status") == "draft":
        return t("status.draft")
    if it.get("status") is None:
        return t("status.unknown")
    return t("status.not_submitted")


def _title(it: dict[str, Any]) -> str:
    title = _clean(it.get("untrusted_title"))
    if it.get("untrusted_folder"):
        title = f"{_clean(it['untrusted_folder'])}/{title}"
    return title


def _grade_line(g: dict[str, Any], *, course: bool) -> str:
    head = f"{g['course']} · " if course and g.get("course") else ""
    grade = g.get("grade") if g.get("graded") else t("grade.none")
    extra = []
    if g.get("range"):
        extra.append(t("grade.range", range=g["range"]))
    if g.get("percentage"):
        extra.append(g["percentage"])
    if g.get("weight"):
        extra.append(t("grade.weight", weight=g["weight"]))
    if g.get("hidden"):
        extra.append(t("grade.hidden"))
    tail = f" ({', '.join(extra)})" if extra else ""
    return f"{head}{_clean(g.get('untrusted_title'))}: {grade}{tail}"


def _feedback(g: dict[str, Any]) -> str | None:
    fb = _clean(g.get("untrusted_feedback"))
    if not fb:
        return None
    return fb if len(fb) <= FEEDBACK_MAX else fb[: FEEDBACK_MAX - 1] + "…"


def render_week(w: dict[str, Any]) -> list[str]:
    days = w["window"]["days"]
    out = [t("week.title", days=days, now=_day(w["now_local"])), ""]

    out.append(t("week.upcoming", n=len(w["upcoming"])))
    for it in w["upcoming"] or []:
        where = f" · {_clean(it['untrusted_location'])}" if it.get("untrusted_location") else ""
        out.append(f"  {_day(it.get('due_local'))}  {it['course']} · {_kind(it)} · {_title(it)}{where}"
                   f" — {t('left', time=it.get('remaining', ''))}{_status(it)}")
    if not w["upcoming"]:
        out.append(f"  {t('none')}")

    if w.get("from_mail"):
        out += ["", t("week.from_mail", n=len(w["from_mail"]))]
        for m in w["from_mail"]:
            when = m["date_from"] if m["date_from"] == m["date_to"] else f"{m['date_from']}–{m['date_to'][5:]}"
            when += f" {m['due_time']}" if m.get("due_time") else ""
            what = t(f"mail.kind.{m['kind']}") if m["kind"] in MAIL_KINDS else m["kind"]
            scope = " (lab)" if m["scope"] == "lab" else ""
            flag = t("mail.conflict") if m.get("conflict") else ""
            out.append(f"  {when}  {m['course']} · {what}{scope} · {_clean(m['untrusted_text'])[:90]}{flag}")

    if w["overdue_unsubmitted"]:
        out += ["", t("week.overdue", n=len(w["overdue_unsubmitted"]))]
        for it in w["overdue_unsubmitted"]:
            out.append(f"  {_day(it.get('due_local'))}  {it['course']} · {_title(it)}"
                       f" — {t('ago_passed', time=it.get('overdue_by', ''))}{_status(it)}")

    out += ["", t("week.new_grades", n=len(w["new_grades"]))]
    for g in w["new_grades"]:
        out.append(f"  {_when(g.get('posted_local'))}  {_grade_line(g, course=True)}")
    if not w["new_grades"]:
        out.append(f"  {t('none')}")

    out += ["", t("week.announcements", n=len(w["announcements"]))]
    for it in w["announcements"]:
        out.append(f"  {_when(it.get('added_local'))}  {it['course']} · {_title(it)}")
    if not w["announcements"]:
        out.append(f"  {t('none')}")

    total = sum(g["count"] for g in w["added"])
    out += ["", t("week.added", n=f"{total}{'+' if w.get('added_truncated') else ''}")]
    for group in w["added"]:
        out.append(f"  {group['course']} ({group['count']})")
        for it in group["items"]:
            out.append(f"    {_when(it.get('added_local'))}  {_kind(it)} · {_title(it)}")
        if group["more"]:
            out.append(f"    {t('week.more', n=group['more'], course=group['course'].replace(' ', ''))}")
    if not w["added"]:
        out.append(f"  {t('none')}")

    for note in w.get("notes", []):
        out += ["", f"! {note}"]
    return out


def _change_lines(groups: list[dict[str, Any]], indent: str = "  ") -> list[str]:
    out: list[str] = []
    for group in groups:
        out.append(f"{indent}{group['course']} ({group['count']})")
        for v in group["items"]:
            mark = "!" if v["important"] else " "
            out.append(f"{indent} {mark} {_when(v.get('at_local'))}  {_clean(describe_change(v))}")
        if group["more"]:
            out.append(f"{indent}   … {group['more']} tane daha")
    return out


def render_changes(d: dict[str, Any]) -> list[str]:
    scope = "görülmemiş " if d["unseen_only"] else ""
    head = (f"Son {d['window']['days']} günün {scope}değişiklikleri: {d['total']} "
            f"(önemli {d['important']})")
    if not d["total"]:
        return [head, "  yok"]
    legend = "! önemli: teslim/sınav tarihi, yeni ödev/duyuru, not, kaldırılan teslim, devamsızlık"
    return [head, *_change_lines(d["groups"]), "", legend]


def render_freshness(fresh: dict[str, Any]) -> list[str]:
    names = {"moodle": "Moodle", "stars": "SAIS", "mail": "Mail"}
    out = []
    for source, f in fresh.items():
        name = names.get(source, source)
        if f.get("login_needed"):
            last = f" (son veri {_when(f['last_sync_local'])})" if f.get("last_sync_local") else ""
            out.append(f"! {name}: giriş gerekli — `odtu sais login`{last}")
        elif f.get("last_sync_local") is None:
            out.append(f"! {name}: {f.get('note', 'henüz okunmadı')}")
        else:
            line = f"{name} verisi: {_when(f['last_sync_local'])} ({f['age_hours']} saat önce)"
            out.append(f"! {line} — eski" if f.get("stale") else line)
    return out


def _block_line(b: dict[str, Any]) -> str:
    spares = [f"{x['start']}–{x['end']}" for x in b.get("slots") or [] if x["spare"]]
    spare = " (yedek saat)" if b["spare_hours"] == b["hours"] else (
        f" (yedek: {', '.join(spares)})" if spares else f" ({b['spare_hours']} saati yedek)" if b["spare_hours"] else "")
    return (f"  {b['start']}–{b['end']}  {b['course']} · {_clean(b['untrusted_room'])} · "
            f"{_clean(b['kind'])}{spare}")


def _academic_line(a: dict[str, Any] | None) -> str | None:
    if not a:
        return None
    parts = [f"CGPA {a['cgpa'] or '?'}"]
    if a.get("standing"):
        parts.append(_clean(a["standing"]))
    if a.get("last_semester"):
        ls = a["last_semester"]
        parts.append(f"son dönem ({ls['semester']}) GPA {ls['gpa'] or '?'}")
    if a.get("last_summer"):
        su = a["last_summer"]
        parts.append(f"yaz okulu ({su['semester']}) GPA {su['gpa'] or '?'}")
    if a.get("class_year"):
        parts.append(f"{a['class_year']}. sınıf")
    return " · ".join(parts)


def render_grades(d: dict[str, Any]) -> list[str]:
    """`odtu grades`: ders ders not kalemleri; Moodle esas, SAIS yalnızca Moodle'da karşılığı yoksa."""
    out = ["Notlar (Moodle esas)" + (" — yalnızca notlananlar" if d["graded_only"] else "")]
    if not d["courses"]:
        return [*out, "  not kalemi yok (`odtu sync`)"]
    for c in d["courses"]:
        total = c["course_total"]
        head = f"{c['course']}  ({c['graded']}/{c['count']} notlandı)"
        if total and total.get("graded"):
            head += f" · Moodle toplamı {total['grade']}" + (f" ({total['percentage']})" if total.get("percentage") else "")
        out += ["", head]
        for it in c["items"]:
            grade = it["grade"] if it["graded"] else "—"
            pct = f" ({it['percentage']})" if it.get("percentage") else ""
            rng = f" / {it['range']}" if it.get("range") and it["graded"] else ""
            src = "  [SAIS]" if it.get("source") == "stars" else ""
            out.append(f"  {_clean(it['untrusted_title'])[:44]:<44} {grade}{rng}{pct}{src}")
        if not c["items"]:
            out.append("  kalem yok")
        if c["stars_shadowed"]:
            out.append(f"  (SAIS'teki {', '.join(_clean(t) for t in c['stars_shadowed'])} Moodle'dakiyle aynı; Moodle'ınki gösterildi)")
    return out


def render_brief(b: dict[str, Any]) -> list[str]:
    """Sıra Kemal'in önceliğidir: dersler, sınavlar, notlar, devam, GPA; sonra Moodle, tazelik."""
    out = [f"Günlük özet — {_day(b['now_local'])}", ""]

    today = b["today"]
    if today["has_schedule"]:
        out.append(f"Bugünkü dersler ({today['day']})")
        out += [_block_line(x) for x in today["blocks"]] or ["  bugün ders yok"]
        out.append("")

    out.append(f"Sınavlar, {b['exam_days']} gün ({len(b['exams'])})")
    out += [_exam_line(it) for it in b["exams"]] or ["  yok"]
    out += [f"  ! {_clean(c)}" for c in b.get("exam_conflicts", [])]

    out += ["", f"Açıklanan notlar ({len(b['announced_grades'])})"]
    out += [f"  {v['course'] or '-'} · {_clean(describe_change(v))}" for v in b["announced_grades"]] or ["  yok"]

    if b.get("attendance") or b["new_absences"]:
        out += ["", "Devam (SAIS)"]
        for a in b.get("attendance", []):
            if a.get("note"):
                out.append(f"  {a['course']}: {a['note']}")
                continue
            out.append(f"  {a['course']}: {a['ratio'] or '?'} · kaçırılan {_num(a['missed_hours'])} saat")
        for v in b["new_absences"]:
            out.append(f"  ! {v['course'] or '-'} · {_clean(describe_change(v))}")
        out += [f"  ! {w}" for w in b.get("attendance_warnings", [])]

    line = _academic_line(b.get("academic"))
    if line:
        out += ["", f"GPA: {line}"]

    out += ["", f"Moodle teslimleri, {b['deadline_days']} gün ({len(b['deadlines'])})"]
    for it in b["deadlines"]:
        out.append(f"  {_day(it.get('due_local'))}  {it['course']} · {_kind(it)} · {_title(it)}"
                   f" — {it.get('remaining', '')} kaldı{_status(it)}")
    if not b["deadlines"]:
        out.append("  yok")
    if b["overdue_unsubmitted"]:
        out += ["", f"Süresi geçmiş, teslim edilmemiş ({len(b['overdue_unsubmitted'])})"]
        for it in b["overdue_unsubmitted"]:
            out.append(f"  {_day(it.get('due_local'))}  {it['course']} · {_title(it)}"
                       f" — {it.get('overdue_by', '')} geçti{_status(it)}")

    mails = b.get("important_mails") or []
    if mails:
        out += ["", f"Önemli mailler, {b.get('mail_days', 2)} gün ({len(mails)})"]
        for m in mails:
            reply = " · yanıt bekliyor" if (m.get("triage") or {}).get("needs_reply") else ""
            course = f"{m['course']} · " if m.get("course") else ""
            out.append(f"  #{m['id']} {course}{_clean(m['untrusted_subject'] or '(konusuz)')}{reply}")

    ch = b["changes"]
    out += ["", f"Diğer değişiklikler ({ch['total']}, önemli {ch['important']})"]
    out += _change_lines(ch["groups"]) if ch["total"] else ["  yok"]

    out += ["", *render_freshness(b["freshness"])]
    return out


def _exam_line(it: dict[str, Any]) -> str:
    end = f"–{datetime.fromisoformat(it['ends_local']):%H:%M}" if it.get("ends_local") else ""
    where = f" · {_clean(it['untrusted_location'])}" if it.get("untrusted_location") else ""
    kind = f" ({it['exam_type']})" if it.get("exam_type") else ""
    left = f" — {it['remaining']} kaldı" if it.get("remaining") and not it.get("overdue") else ""
    return f"  {_day(it.get('due_local'))}{end}  {it['course']} · {_title(it)}{kind}{where}{left}"


def render_exams(d: dict[str, Any]) -> list[str]:
    head = "Sınavlar (geçmiş dahil)" if d["include_past"] else "Yaklaşan sınavlar"
    out = [f"{head} ({d['count']})"]
    for it in d["exams"]:
        out.append(_exam_line(it))
        for line in (it.get("untrusted_details") or "").splitlines():
            if line.startswith(("Başlangıç", "Derslik notu")):
                out.append(f"      {_clean(line)}")
    if not d["exams"]:
        out.append("  yok")
    if d.get("conflicts"):
        out += ["", f"Çakışmalar ve yoğun günler ({len(d['conflicts'])})"]
        for c in d["conflicts"]:
            out.append(f"  ! {_clean(conflict_text(c))}")
            out += [f"      teslim: {x['course']} · {_clean(x['untrusted_title'])} · {_day(x.get('due_local'))}"
                    for x in c["deadlines"]]
    if d.get("note"):
        out += ["", f"! {d['note']}"]
    return out


def _num(x: Any) -> str:
    return "-" if x is None else str(x)


_STATUS_MARK = {"ok": " ", "warning": "!", "critical": "!!", "exceeded": "✗", "unknown": "?"}


def _limit_line(e: dict[str, Any]) -> str:
    scope = {"lecture": "ders", "lab": "lab", "all": "genel"}[e["scope"]]
    rule = (f"en çok {e['value']} saat kaçırma" if e["rule_kind"] == "max_missed_hours"
            else f"en az %{e['value']} devam" + (f" (≈{e['allowed_hours']} saat pay, {e['weeks']} hafta"
                                                 f"{'' if e.get('weeks_source') != 'varsayım' else ' varsayım'})"
                                                 if e.get("allowed_hours") is not None else ""))
    cons = e["consequence"] + (f": {', '.join(e['affected_components'])}" if e["affected_components"] else "")
    if e.get("note"):
        tail = e["note"]
    elif e["over_budget"]:
        tail = f"kaçırılan {e['missed_hours']} saat — pay aşıldı"
    else:
        tail = f"kaçırılan {_num(e['missed_hours'])}, kalan {_num(e['can_still_miss'])} saat"
    return f"    {_STATUS_MARK.get(e['status'], ' '):<2} {scope}: {rule} → {cons} · {tail} [{e['rule_source']}]"


def _condition_text(node: dict[str, Any]) -> str:
    if "ref" in node:
        return str(node["ref"])
    word = {"and": " VE ", "or": " VEYA "}.get(node.get("op"), " ? ")
    return "(" + word.join(_condition_text(t) for t in node.get("terms") or []) + ")"


def render_attendance(d: dict[str, Any]) -> list[str]:
    out = ["Devam (SAIS kayıtları, sınırlar syllabus'tan)"]
    for c in d["courses"]:
        if c["record_count"]:
            out.append(f"  {c['course']}: oran {c['ratio'] or '?'} · {c['sessions']} oturum, "
                       f"{_num(c['hours'])} saat, kaçırılan {_num(c['missed_hours'])} saat")
        else:
            out.append(f"  {c['course']}: {c.get('note') or 'kayıt yok'}")
        out += [_limit_line(e) for e in c.get("limits", [])]
        if c.get("stale_records"):
            out.append(f"    ! {c['note']}")
        for r in c.get("records", []):
            mark = "!" if r["missed"] else " "
            out.append(f"   {mark} {r['date']}  {_clean(r['untrusted_title'])}: "
                       f"{_num(r['attended'])}/{_num(r['hours'])}")
    if not d["courses"]:
        out.append("  veri yok (SAIS henüz okunmadı ya da derslerde devam kaydı yok)")
    if any(c.get("limits") for c in d["courses"]):
        out += ["", d["limit_note"]]
    out += ["", d["note"], *render_freshness({k: v for k, v in d["freshness"].items() if k == "stars"})]
    return out


def render_schedule(d: dict[str, Any]) -> list[str]:
    out = [f"Ders programı — {d['day']}" if d["day"] else "Haftalık ders programı"]
    current = None
    for b in d["blocks"]:
        if b["day"] != current and not d["day"]:
            current = b["day"]
            out += ["", current]
        out.append(_block_line(b))
    if not d["blocks"]:
        out.append("  ders yok" if d["day"] else "  program yok (SAIS henüz okunmadı)")
    return out


def render_course(c: dict[str, Any]) -> list[str]:
    info = c["course"]
    out = [f"{info['label']} — {_clean(info['name'])}"]

    if c["staff"]:
        out.append("Kadro")
        for s in c["staff"]:
            roles = ", ".join(_clean(r["role_name"]) for r in s["roles"])
            out.append(f"  {_clean(s['name'])} ({roles})")
    else:
        out.append("Kadro: bilinmiyor (henüz sync edilmedi)")

    counts = c["people"]["role_counts"]
    if counts:
        students = counts.get("student", 0)
        others = ", ".join(f"{r} {n}" for r, n in counts.items() if r != "student")
        out.append(f"Katılımcılar: {students} öğrenci" + (f" · {others}" if others else ""))
    if c["untrusted_my_groups"]:
        out.append(f"Grubum: {', '.join(_clean(g) for g in c['untrusted_my_groups'])}")

    out += ["", "Notlar"]
    for g in c["grades"]:
        out.append(f"  {_grade_line(g, course=False)}")
        if fb := _feedback(g):
            out.append(f"    yorum: {fb}")
    if c["course_total"]:
        out.append(f"  = {_grade_line(c['course_total'], course=False)}")
    if not c["grades"] and not c["course_total"]:
        out.append("  not defterinde kalem yok")

    up = c["upcoming"]
    out += ["", f"Yaklaşanlar ({up['days']} gün)"]
    for it in up["items"]:
        out.append(f"  {_day(it.get('due_local'))}  {_kind(it)} · {_title(it)}"
                   f" — {it.get('remaining', '')} kaldı{_status(it)}")
    for m in up.get("mail_items") or []:
        flag = " ⚠ Moodle'daki tarihle çelişiyor" if m.get("conflict") else ""
        when = m["date_from"] + (f" {m['due_time']}" if m.get("due_time") else "")
        out.append(f"  {when}  mail · {_clean(m['untrusted_text'])[:70]}{flag}")
    if not up["items"] and not up.get("mail_items"):
        out.append("  yok")

    rec = c["recently_added"]
    out += ["", f"Son eklenenler ({rec['days']} gün)"]
    for it in rec["items"]:
        out.append(f"  {_when(it.get('added_local'))}  {_kind(it)} · {_title(it)}")
    if not rec["items"]:
        out.append("  yok")
    if rec["truncated"]:
        out.append("  … daha fazlası var")

    if c["item_counts"]:
        parts = ", ".join(f"{t(f'module.{k}') if k in _MODULES else t(f'kind.{k}') if k in _KINDS else k} {n}"
                          for k, n in c["item_counts"].items())
        out += ["", f"Derste toplam: {parts}"]
    return out


def render_features(f: dict[str, Any]) -> list[str]:
    out = ["Komutlar"]
    width = max(len(c["name"]) for c in f["commands"])
    out += [f"  {c['name'].ljust(width)}  {c['description']}" for c in f["commands"]]
    out += ["", "`odtu ask` ile modelin kullanabildiği tool'lar"]
    width = max(len(t["name"]) for t in f["tools"])
    out += [f"  {t['name'].ljust(width)}  {t['description']}" for t in f["tools"]]
    out += ["", "Veri kaynakları"]
    for src in f["data_sources"]:
        out.append(f"  {src['source']} ({src['status']}): {', '.join(src['data'])}")
    out += ["", "Sınırlar"] + [f"  - {x}" for x in f["limits"]]
    return out


# -- katılımcılar ve arama (Adım 4) --------------------------------------------------

_KIND_LABEL = {"kadro": "kadro", "öğrenci": "öğrenci", "tanınmayan": "diğer"}


def _membership(m: dict[str, Any]) -> str:
    parts = [m["course"], ", ".join(_clean(r) for r in m["roles"]) or _KIND_LABEL.get(m["kind"], m["kind"])]
    if m["untrusted_groups"]:
        parts.append("grup: " + ", ".join(_clean(g) for g in m["untrusted_groups"]))
    return " · ".join(parts)


def _person_line(p: dict[str, Any], *, with_courses: bool) -> str:
    me = " (ben)" if p.get("me") else ""
    line = f"  [{p['id']}] {_clean(p['name'])}{me}"
    if p.get("email"):
        line += f" <{_clean(p['email'])}>"
    if with_courses and p["courses"]:
        line += " — " + " | ".join(_membership(m) for m in p["courses"])
    elif p["courses"]:
        groups = sorted({_clean(g) for m in p["courses"] for g in m["untrusted_groups"]})
        if groups:
            line += f" — grup: {', '.join(groups)}"
    return line


def render_people(d: dict[str, Any]) -> list[str]:
    scope = [x for x in (d["course"], d["kind"], f"'{d['query']}'" if d["query"] else None) if x]
    head = f"Katılımcılar ({' · '.join(scope)})" if scope else "Katılımcılar"
    out = [f"{head}: {d['total']} kişi" + (f", ilk {d['count']} gösteriliyor" if d["truncated"] else "")]
    with_courses = d["course"] is None
    current = None
    for p in d["people"]:
        if p["kind"] != current:
            current = p["kind"]
            out.append(_KIND_LABEL.get(current, current).capitalize())
        out.append(_person_line(p, with_courses=with_courses))
    if not d["people"]:
        out.append("  kimse bulunamadı")
    out += ["", d["note"]]
    if d.get("roster_refreshed_local"):
        out.append(f"Liste {_when(d['roster_refreshed_local'])} tarihinde alındı.")
    return out


def render_person(d: dict[str, Any]) -> list[str]:
    p = d["person"]
    out = [f"{_clean(p['name'])}{' (ben)' if p.get('me') else ''}  [id {p['id']}]"]
    for label, key in (("e-posta", "email"), ("şehir", "city"), ("ülke", "country"),
                       ("bölüm", "department"), ("numara", "idnumber")):
        if p.get(key):
            out.append(f"  {label}: {_clean(p[key])}")
    for f in p["untrusted_custom_fields"]:
        out.append(f"  {_clean(f['name'])}: {_clean(f['value'])}")
    out.append(f"  son erişim: {_when(p['last_access_local'])}")
    if p["untrusted_description"]:
        out += ["  profil açıklaması:"] + [f"    {_clean(ln)}" for ln in p["untrusted_description"].splitlines() if ln]
    out += ["", "Ortak dersler"]
    for m in p["courses"]:
        acc = f" · derse son erişim {_when(m['last_course_access_local'])}" if m["last_course_access_local"] else ""
        out.append(f"  {_membership(m)}{acc}")
    if p["other_courses"]:
        out += ["", f"Diğer dersleri ({len(p['other_courses'])})"]
        out += [f"  {_clean(c['shortname'])} — {_clean(c['untrusted_name'])}" for c in p["other_courses"]]
    live = p["live_profile"]
    out.append("")
    if live:
        status = {True: "çevrimiçi", False: "çevrimdışı", None: "bilinmiyor"}[live["online"]]
        out.append(f"Canlı profil ({_when(live['refreshed_local'])}): {status}"
                   + (f" · saat dilimi {live['timezone']}" if live["timezone"] else "")
                   + (" · hesap askıda" if live["suspended"] else ""))
        if live["profile_url"]:
            out.append(f"  {live['profile_url']}")
    out.append(f"Liste {_when(p['roster_refreshed_local'])} tarihinde alındı"
               + ("." if live else "; şimdi tazelemek için --refresh."))
    return out


def render_search(d: dict[str, Any]) -> list[str]:
    items, people = d["items"], d["people"]
    out = [f"'{_clean(d['query'])}'" + (f" · {d['course']}" if d["course"] else "")
           + f": {items['total']} kayıt, {people['total']} kişi"]
    if items["items"]:
        out.append("Kayıtlar")
        for it in items["items"]:
            out.append(f"  [{it['id']}] {it['course']} · {_kind(it)} · {_title(it)}")
            if it.get("untrusted_snippet"):
                out.append(f"      {_clean(it['untrusted_snippet'])}")
        if items["truncated"]:
            out.append("  … daha fazlası var; kelimeyi daraltın")
    if people["people"]:
        out.append("Kişiler")
        out += [_person_line(p, with_courses=True) for p in people["people"]]
    out += ["", d["note"]]
    return out


# -- indirme ve teslim ------------------------------------------------------------------

_REASON_TR = {"already_exists": "zaten var"}


def render_download(d: dict[str, Any]) -> list[str]:
    lines = [f"{d['course']} · {_clean(d['untrusted_title'])} → {d['folder']}"]
    for s in d["saved"]:
        lines.append(f"  ✓ {s['path']} ({s['size']})")
    for s in d["skipped"]:
        lines.append(f"  - {s['path']} ({_REASON_TR.get(s['reason'], s['reason'])})")
    for f in d["failed"]:
        lines.append(f"  ✗ {_clean(f['untrusted_filename'])} [{f['error']}]")
    if d.get("not_attempted"):
        lines.append(f"  ! {d['not_attempted']} dosya tek seferlik sınır yüzünden indirilmedi")
    if not (d["saved"] or d["skipped"] or d["failed"]):
        lines.append("  (dosya yok)")
    return lines


def _due_text(v: dict[str, Any]) -> str:
    if not v.get("due_local"):
        return "yok"
    when = _day(v["due_local"])
    if v.get("remaining"):
        return f"{when} ({v['remaining']} kaldı)"
    return f"{when} (süresi {v.get('overdue_by')} önce geçti; geç teslim sayılır)"


_STATUS_TR = {"new": "teslim yok", "draft": "taslak", "submitted": "teslim edildi", "reopened": "yeniden açıldı"}


def render_plan(v: dict[str, Any]) -> list[str]:
    lines = ["Ödev teslimi — onayınız gerekiyor",
             f"  Ders:       {v['course']}",
             f"  Ödev:       {_clean(v['untrusted_title'])}",
             f"  Son tarih:  {_due_text(v)}",
             f"  Durum:      {_STATUS_TR.get(v['status'], v['status'])}",
             "  Yüklenecek dosyalar:"]
    for f in v["new_files"]:
        lines.append(f"    {f['path']}")
        lines.append(f"      {f['size']} · sha256 {f['sha256'][:16]}…")
    if v["existing"]:
        lines.append("  Teslimde şu an olan dosyalar:")
        for e in v["existing"]:
            lines.append(f"    {_clean(e['untrusted_filename'])} ({e['size']})")
    types = v["accepted_types"]
    if v["types_unverified"]:
        types += f" (doğrulanamadı: {', '.join(v['types_unverified'])}; Moodle kontrol eder)"
    lines.append(f"  Kabul edilen türler: {types}")
    if v["team"]:
        lines.append("  ! Grup teslimi: bu dosyalar grubunuzun ortak teslimi olur.")
    if v["drafts"]:
        lines.append("  Kaydedince taslak olur; notlandırmaya göndermek için ayrıca onay sorulacak.")
    else:
        lines.append("  ! Bu ödevde taslak yok: kaydedince doğrudan TESLİM EDİLMİŞ olur.")
    return lines


def render_outcome(v: dict[str, Any]) -> list[str]:
    mark = {"submitted": "✓", "draft_saved": "!", "saved": "!", "cancelled": "-"}[v["outcome"]]
    status = _STATUS_TR.get(v["moodle_status"] or "", v["moodle_status"] or "-")
    lines = [f"{mark} {v['note']}",
             f"  {v['course']} · {_clean(v['untrusted_title'])} · Moodle durumu: {status}"]
    for f in v["files_on_moodle"]:
        lines.append(f"    {_clean(f['untrusted_filename'])} ({f['size']})")
    if v["replaced"]:
        lines.append(f"  Kaldırılan eski dosyalar: {', '.join(_clean(n) for n in v['replaced'])}")
    return lines


def render_finalise(v: dict[str, Any]) -> list[str]:
    lines = [f"Notlandırmaya gönderme — {v['course']} · {_clean(v['untrusted_title'])}",
             "  Gönderildikten sonra dosyaları yalnızca hoca geri açabilir."]
    if v.get("untrusted_statement"):
        lines.append("  Teslim beyanı (onaylarsanız kabul etmiş olursunuz):")
        lines.append(f"    {_clean(v['untrusted_statement'])}")
    return lines


def render_academic(d: dict[str, Any]) -> list[str]:
    line = _academic_line(d.get("summary"))
    out = [f"GPA/CGPA (SAIS) — {line}" if line else "GPA/CGPA (SAIS)"]
    if d["summary"] and d["summary"].get("current_semester"):
        out.append(f"  sürmekte olan dönem: {d['summary']['current_semester']}")
    out += ["", "  Dönem               GPA    CGPA   Kredi  Durum"]
    for s in d["semesters"]:
        gpa = s["gpa"] or ("sürüyor" if s["in_progress"] else "-")
        out.append(f"  {s['semester']:<18}  {gpa:<5}  {s['cumgpa'] or '-':<5}  {_num(s['credits']):<5}  "
                   f"{_clean(s['standing']) or ''}")
    if not d["semesters"]:
        out.append("  yok")
    if d.get("rank"):
        out += ["", f"  Bölüm sıralaması: {d['rank']['rank']} / {d['rank']['of']}"]
    for m in (d.get("minor") or {}).get("programs", []):
        gpa = f"{m['gpa']:.2f}" if m["gpa"] is not None else "-"
        out += ["", f"  Yandal ({_clean(m['program'])}): GPA {gpa} · {_num(m['credits'])} kredi (ana GPA'ya girmez)"]
        out += [f"    {_clean(c)}" for c in m["courses"]]
    if "letters" in d:
        current = None
        for r in d["letters"]:
            if r["semester"] != current:
                current = r["semester"]
                out += ["", current]
            rep = f" (tekrar: {_clean(r['repeating'])})" if r.get("repeating") else ""
            out.append(f"  {r['code']:<9} {r['letter'] or '—':<3} {_num(r['credits'])} kr  "
                       f"{_clean(r['untrusted_name'])}{rep}")
    out += ["", d["note"], *render_freshness({k: v for k, v in d["freshness"].items() if k == "stars"})]
    return out


def render_overview(d: dict[str, Any]) -> list[str]:
    """`odtu stars`: GPA, bugün/yarın dersleri, sınavlar, devam."""
    line = _academic_line(d.get("academic"))
    out = [f"SAIS — {line}" if line else "SAIS — GPA henüz okunmadı", ""]
    for key in ("today", "tomorrow"):
        part = d[key]
        label = "Bugün" if key == "today" else "Yarın"
        out.append(f"{label} ({part['day']})")
        out += [_block_line(b) for b in part["blocks"]] or ["  ders yok"]
        out.append("")
    out.append(f"Yaklaşan sınavlar ({d['exams_total']})")
    out += [_exam_line(it) for it in d["exams"]] or ["  yok"]
    out += ["", "Devam"]
    for c in d["attendance"]:
        out.append(f"  {c['course']}: {c['ratio'] or '?'} · {c['sessions']} oturum, kaçırılan "
                   f"{_num(c['missed_hours'])} saat")
    if not d["attendance"]:
        out.append("  veri yok")
    out += ["", *render_freshness({k: v for k, v in d["freshness"].items() if k == "stars"})]
    return out


def render_grade(g: dict[str, Any]) -> list[str]:
    out = [f"{g['course']} — not durumu (ağırlıklar: {_clean(g['weights_source'])}; toplam {_num(g['weights_total'])})"]
    for c in g["components"]:
        count = f" ×{c['count']}" if c["count"] > 1 else ""
        if c["score"] is None:
            score = "— (birden çok kalem: ortalamayı --set ile gir)" if c.get("multi") else "—"
        else:
            part = f", {c['done_fraction']:.0%} girildi" if 0 < c["done_fraction"] < 1 else ""
            score = f"%{c['score']:g} → {c['points']:g} puan{part}"
        src = f"  ({_clean(c['untrusted_source'])})" if c["untrusted_source"] else ""
        name = _clean(c["untrusted_name"])
        name = name if len(name) <= 46 else name[:45] + "…"
        idx = f"[{c['index']}]"
        conf = "  ? düşük güven" if c.get("match_confidence") == "low" else ""
        out.append(f"  {idx:>4} {name:<46} {_num(c['weight']):>4}{count}  {score}{src}{conf}")
        for m in c.get("matched_items") or []:
            if not m["graded"]:
                out.append(f"       ↳ öneri: {_clean(m['untrusted_title'])} (id {m['grade_id']}, henüz notsuz)")
    if g.get("unmatched_items"):
        out.append("  Bileşene bağlanmayan notlar: " + ", ".join(
            f"{_clean(u['untrusted_title'])} (id {u['grade_id']})" for u in g["unmatched_items"])
            + " — `--map N=ID`")
    if not g["components"]:
        out.append("  ağırlık yok: `odtu grade DERS --from-moodle` Moodle syllabus'ından okur, "
                   "`--weight AD=YÜZDE` elle girer; SAIS syllabus'ı `odtu sais sync` ile gelir")
        return out
    avg = f" · girilenlerin ortalaması %{g['average_so_far']:g}" if g["average_so_far"] is not None else ""
    out += ["", f"Toplanan {g['earned']:g} / {_num(g['graded_weight'])} puan{avg} · kalan ağırlık "
                f"{_num(g['remaining_weight'])} (final {_num(g['final_weight'])})"]
    out.append("Hedef (100 üzerinden toplam" + ("; harfler syllabus'taki tablodan" if g.get("letter_scale") else "")
               + "):")
    for pl in g["plans"]:
        rest = pl["needed_avg_rest"]
        if pl.get("already_secured"):
            line = "şimdiden garanti"
        elif pl.get("unreachable"):
            line = "kalanların hepsinden 100 alsan da yetmez — tutturulamaz"
        elif rest is None:
            line = "kalan değerlendirme yok"
        else:
            line = f"kalanlardan ortalama %{rest:g}"
        fin = pl["needed_final_if_rest_at_avg"]
        if fin is not None and not pl.get("already_secured") and not pl.get("unreachable"):
            line += (" · diğerleri şimdiki ortalamanla gelirse finalden "
                     + ("%100'ün üstü gerekir" if pl.get("final_above_100") else f"%{fin:g}"))
        label = f"{pl['letter']} ({pl['target']:g})" if pl.get("letter") else f"{pl['target']:g}"
        out.append(f"  {label}: {line}")
    if len(g.get("final_components") or []) > 1:
        out.append("Final bileşenleri: " + ", ".join(f"{_clean(f['untrusted_name'])} {_num(f['weight'])}"
                                                    for f in g["final_components"]))
    for w in g.get("warnings") or []:
        out.append(f"! {w}")
    fz = g["fz"]
    if fz.get("untrusted_rule") or fz.get("attendance") or fz.get("points_rules"):
        out += ["", "FZ (finale girme şartı)"]
        if fz.get("untrusted_rule"):
            out.append(f"  kural: {_clean(fz['untrusted_rule'])}")
        for p in fz.get("points_rules") or []:
            when = "final ödevinden önce" if p["before"] == "final_assignment" else "finalden önce"
            if p["kind"] == "min_average":
                cur = "—" if p["current_average"] is None else f"%{p['current_average']:g}"
                mark = "✓" if p["status"] == "met" else "!"
                out.append(f"  {mark} {when} ortalama en az %{p['threshold']}: şu an {cur} [{p['rule_source']}]")
                continue
            mark = {"met": "✓", "pending": "!", "unreachable": "✗"}[p["status"]]
            comps = f" ({', '.join(p['components'])})" if p["components"] else ""
            avg = (f", notlanmışların ortalaması %{p['current_average']:g}"
                   if p.get("current_average") is not None else "")
            out.append(f"  {mark} {when} {p['threshold']}/{p['out_of']}{comps}: şu an {p['current_points']:g}, "
                       f"kalan en çok {p['remaining_before_deadline']:g}{avg} "
                       f"[{p.get('basis_label') or p['basis']}, {p['rule_source']}]")
        if fz.get("points_rules"):
            pass
        elif "points_needed" in fz:
            mark = "✓" if fz["points_ok"] else "!"
            out.append(f"  {mark} final öncesi toplanan {fz['prefinal_points']:g} puan; gereken "
                       f"{fz['points_needed']:g} (/{fz['points_out_of']:g})")
        else:
            out.append(f"  final öncesi toplanan {fz['prefinal_points']:g} puan "
                       "(kuralın not kısmını metne göre kontrol et)")
        if fz.get("attendance"):
            a = fz["attendance"]
            out.append(f"  {'!' if a['warn'] else '✓'} devam: {attendance_warning_text(a).split(': ', 1)[1]}")
        if fz.get("condition"):
            terms = ", ".join(f"{k}={v['status']}" for k, v in fz["terms"].items())
            out.append(f"  FZ koşulu: {_condition_text(fz['condition'])} → {fz['status']} ({terms})")
    out += ["", g["note"]]
    return out
