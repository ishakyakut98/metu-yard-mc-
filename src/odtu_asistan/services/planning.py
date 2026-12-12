"""Planlama yardımcıları (M4'ün ilk parçası): not hesabı, devam sınırı, sınav çakışması, takvim.

Hepsi yalnızca lokal depodan okur. Buradaki sayılar SAIS'in ya da hocanın değil, bizim
hesabımızdır; her çıktı bunu ve varsayımlarını (ör. dönem 14 hafta) açıkça söyler.

FZ kuralı syllabus'ta serbest metindir. Yalnızca anlamı açık iki kalıp makineyle okunur:
devam yüzdesi ("attendance below 70%", "miss more than 50%") ve "N points (out of M)".
Gerisi metin olarak gösterilir; karar kullanıcının.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from odtu_asistan import grade_match
from odtu_asistan.services.common import item_view
from odtu_asistan import i18n
from odtu_asistan.services.stars import SEMESTER_WEEKS_DEFAULT, day_blocks, hours_value
from odtu_asistan.services.syllabus_rules import parse_attendance, parse_points
from odtu_asistan.store import read
from odtu_asistan.store.repo import Store
from odtu_asistan.timeutil import from_iso, to_iso

SEMESTER_WEEKS = SEMESTER_WEEKS_DEFAULT   # Bilkent dönemi ~14 ders haftası (varsayım; çıktıda söylenir)
DEFAULT_TARGETS = (50, 60, 70, 80, 90)
GRADE_PLAN_NOTE = ("Bu hesap bizim: birleşik syllabus ağırlıkları (Moodle esas) ve bulunan notlarla. Not eşleştirmesi "
                 "tahmindir (başlık, tür/numara, Moodle aralığı, syllabus haftalık konuları; her bileşende "
                 "match_confidence/match_reason); yanlışsa `odtu grade DERS --map N=NOT_ID[:ORAN]` ile bağla ya da "
                 "`--set N=PUAN` ile gir. Gereken değerler "
                 "0–100'e kesilir: already_secured hedef zaten tuttu, unreachable kalanların hepsinden 100 alsan da "
                 "yetmez, final_above_100 diğerleri şimdiki ortalamada kalırsa finalden 100'ün üstü gerekir.")
CONFLICT_DAYS = 21


# -- FZ kuralı ------------------------------------------------------------------------------------

@dataclass(frozen=True)
class FzRule:
    """Eski tek-satır görünüm (SAIS metni). Yeni kod `syllabus_rules.unified_for` kullanır."""
    text: str | None
    min_attendance: float | None   # yüzde; ör. 70.0
    points_needed: float | None    # finalden önce toplanması gereken puan
    points_out_of: float | None


def parse_fz(text: str | None) -> FzRule:
    t = text or ""
    pct = next((r.value for r in parse_attendance(t) if r.kind == "min_percent"), None)
    pts = next((p for p in parse_points(t) if p.kind == "points" and re.search(r"(?i)out\s+of", p.raw_text)), None)
    return FzRule(text or None, pct, pts.threshold if pts else None, pts.out_of if pts else None)


# -- devam sınırı ----------------------------------------------------------------------------------

def _is_lab(text: str | None) -> bool:
    return bool(re.search(r"(?i)\blab", text or ""))


def weekly_hours(store: Store, scope: str = "all") -> dict[int, int]:
    """Programdaki (yedek olmayan) saat sayısı, ders başına. scope: lecture | lab | all (SAIS `kind`'ına göre)."""
    out: dict[int, int] = defaultdict(int)
    for r in store.conn.execute("SELECT course_id, kind FROM schedule WHERE spare = 0 AND course_id IS NOT NULL"):
        lab = _is_lab(r["kind"])
        if scope == "all" or (scope == "lab") == lab:
            out[int(r["course_id"])] += 1
    return dict(out)


ATTENDANCE_DECIMALS = 1   # kalan pay (can_still_miss) tek ondalıkla; `limit` ve `limits[]` aynı değeri taşır
_SEVERITY = ("ok", "warning", "critical", "exceeded")
STATUSES = (*_SEVERITY, "unknown")   # unknown: o kapsamda devam verisi yok (madde 3)


def rollup_status(limits: list[dict[str, Any]]) -> tuple[str, bool]:
    """Dersin genel devam durumu: bilinen satırların en kötüsü; hiç bilinen yoksa unknown.
    İkinci değer `has_unknown_scopes`: bilinen ve bilinmeyen satırlar karışık mı."""
    known = [e["status"] for e in limits if e["status"] != "unknown"]
    if not known:
        return "unknown", False
    return max(known, key=_SEVERITY.index), len(known) < len(limits)


def _status(left: float | None, wk: int | None, below: bool) -> str:
    """Tek karar alanı. exceeded: pay bitti (kalan < 0); critical: bir haftalık dersten az pay kaldı;
    warning: iki haftalıktan az pay ya da SAIS oranı şu an sınırın altında; ok: diğerleri."""
    if left is not None and left < 0:
        return "exceeded"
    if left is not None and wk and left < wk:
        return "critical"
    if below or (left is not None and wk and left < 2 * wk):
        return "warning"
    return "ok"


def _scope_records(rows: list[Any], scope: str, has_lab_rule: bool) -> list[Any]:
    """SAIS kayıtları kapsama: başlığında "lab" geçenler lab; ayrı lab kuralı varsa geri kalanı derstir."""
    if scope == "lab":
        return [r for r in rows if _is_lab(r["title"])]
    if scope == "lecture" or has_lab_rule:
        return [r for r in rows if not _is_lab(r["title"])]
    return rows


def course_attendance_limits(store: Store, course_id: int, ratio: float | None = None) -> list[dict[str, Any]]:
    """Dersin birleşik syllabus'taki her devam kuralı için sınır ve kalan pay.

    - max_missed_hours: sınır doğrudan saattir (hafta varsayımı yok).
    - min_percent: izin = (1 − yüzde) × haftalık saat × hafta; hafta syllabus'taki haftalık programdan,
      yoksa SEMESTER_WEEKS varsayımı (çıktıda `weeks_source`).
    """
    from odtu_asistan.services.syllabus_rules import unified_for

    u = unified_for(store.conn, course_id)
    if not u.attendance_rules:
        return []
    rows = read.attendance(store.conn, course_id)
    # SAIS'te "/ 2" gibi boş hücre: hoca o dersin yoklamasını işlemedi. Kaçırılmış sayılmaz; SAIS'in
    # oranı bu saatleri devamsız saydığı için oran da yalnızca işlenmiş kayıtlardan yeniden hesaplanır.
    recorded_rows = [r for r in rows if r["attended"] is not None and r["hours"] is not None]
    if len(recorded_rows) < len(rows):
        rec_hours = sum(float(r["hours"]) for r in recorded_rows)
        ratio = 100 * sum(float(r["attended"]) for r in recorded_rows) / rec_hours if rec_hours else None
    has_lab_rule = any(r.scope == "lab" for r, _ in u.attendance_rules)
    weeks = u.weeks or SEMESTER_WEEKS
    weeks_source = u.weeks_source or "varsayım"
    out = []
    for rule, source in u.attendance_rules:
        scoped = _scope_records(rows, rule.scope, has_lab_rule)
        recs = [r for r in scoped if r["attended"] is not None and r["hours"] is not None]
        unrecorded = [r for r in scoped if r["attended"] is None or r["hours"] is None]
        wk = weekly_hours(store, rule.scope if has_lab_rule or rule.scope != "all" else "all").get(course_id)
        missed = sum(max(0.0, float(r["hours"]) - float(r["attended"])) for r in recs) if recs else None
        if rule.kind == "max_missed_hours":
            allowed: float | None = rule.value
        else:
            allowed = wk * weeks * (1 - rule.value / 100) if wk else None
        left = None if allowed is None or missed is None else allowed - missed
        below = (rule.kind == "min_percent" and rule.scope != "lab" and ratio is not None and ratio < rule.value)
        entry: dict[str, Any] = {
            "scope": rule.scope, "rule_kind": rule.kind, "value": hours_value(rule.value),
            "consequence": rule.consequence,
            "affected_components": list(rule.affected_components),
            "rule_source": source,
            "allowed_hours": None if allowed is None else hours_value(round(allowed, 2)),
            "missed_hours": None if missed is None else hours_value(missed),
            "can_still_miss": None if left is None else hours_value(max(0.0, round(left, ATTENDANCE_DECIMALS))),
            "weekly_hours": wk,
            "records": len(recs),
            "over_budget": left is not None and left < 0,
            "below_now": below,
            "status": _status(left, wk, below),
        }
        if unrecorded:
            entry["unrecorded_sessions"] = len(unrecorded)
            entry["unrecorded_hours"] = hours_value(sum(float(r["hours"] or 0) for r in unrecorded))
        if rule.kind == "min_percent":
            entry["weeks"] = weeks
            entry["weeks_source"] = weeks_source
        if not recs:
            entry["status"] = "unknown"   # kaçırılan saat bilinmiyor: "ok" demek yanlış güven verir
            entry["note"] = (f"{'lab' if rule.scope == 'lab' else 'ders'} devamı SAIS'te kayıtlı değil; "
                             f"sınır: {_limit_text(entry)}")
        out.append(entry)
    # Aynı kapsamda saat sınırı varsa bütçeyi o belirler (syllabus'ın kendi çevirisi); yüzde kuralı
    # bilgi olarak kalır, şimdiki oran uyarısı (below_now) yine geçerlidir.
    hour_scopes = {e["scope"] for e in out if e["rule_kind"] == "max_missed_hours"}
    for e in out:
        e["binding"] = not (e["rule_kind"] == "min_percent" and e["scope"] in hour_scopes)
        if not e["binding"] and e["status"] != "unknown":
            e["status"] = "warning" if e["below_now"] else "ok"
            e["note"] = e.get("note") or "aynı kapsamda saat sınırı var; kalan payı o belirler"
    return out


def _limit_text(e: dict[str, Any]) -> str:
    if e["rule_kind"] == "max_missed_hours":
        return f"en çok {e['value']} saat kaçırma"
    allowed = f" (≈{e['allowed_hours']} saat)" if e.get("allowed_hours") is not None else ""
    return f"en az %{e['value']} devam{allowed}"


def _worst(limits: list[dict[str, Any]]) -> dict[str, Any]:
    """Kapsam için bağlayıcı kural: en az pay bırakan (eşitse en ciddi durum)."""
    def key(e: dict[str, Any]) -> tuple[float, int]:
        left = e["can_still_miss"] if e["can_still_miss"] is not None else float("inf")
        if e["over_budget"]:
            left = -1
        return (left, -STATUSES.index(e["status"]))
    return min(limits, key=key)


def attendance_limits(store: Store) -> list[dict[str, Any]]:
    """Devam kuralı ya da kaydı bilinen dersler: ders başına bağlayıcı (ders/genel kapsamlı) sınır.

    Geriye uyumlu alanlar (min_attendance, can_still_miss, over_budget, below_now, warn) + `status`
    (ok | warning | critical | exceeded | unknown; `rollup_status`), `has_unknown_scopes`, `limits` (her
    kapsam/kural ayrı; lab dahil) ve `rule_source`. Kaydı olmayan derste durum `unknown`'dır.
    """
    out = []
    summaries = {int(s["course_id"]): s for s in store.conn.execute(
        """SELECT s.course_id, s.ratio_text, s.ratio, c.code AS course_code, c.name AS course_name
           FROM attendance_summary s JOIN courses c ON c.id = s.course_id""")}
    for cid in sorted(summaries, key=lambda i: summaries[i]["course_code"] or ""):
        s = summaries[cid]
        limits = course_attendance_limits(store, cid, s["ratio"])
        if not limits:
            continue
        main = [e for e in limits if e["scope"] != "lab" and e["records"]]
        status, unknown_scopes = rollup_status(limits)
        top = _worst([e for e in main if e["binding"]] or main) if main else None
        pct = next((e["value"] for e in limits if e["scope"] != "lab" and e["rule_kind"] == "min_percent"), None)
        out.append({
            "course": s["course_code"] or s["course_name"],
            "ratio": s["ratio_text"], "min_attendance": pct,
            "missed_hours": top["missed_hours"] if top else None,
            "weekly_hours": top["weekly_hours"] if top else None,
            # Bağlayıcı satırın değeri birebir (madde 11a; eskiden int()'e kesiliyordu: 3.6 → 3).
            "can_still_miss": top["can_still_miss"] if top else None,
            "over_budget": bool(top and top["over_budget"]), "below_now": any(e["below_now"] for e in main),
            "warn": status in ("warning", "critical", "exceeded"), "status": status,
            "has_unknown_scopes": unknown_scopes,
            "scope": top["scope"] if top else None, "rule_kind": top["rule_kind"] if top else None,
            "limit_value": top["value"] if top else None, "consequence": top["consequence"] if top else None,
            "rule_source": top["rule_source"] if top else limits[0]["rule_source"],
            "limits": limits,
        })
    return out


def attendance_warning_text(a: dict[str, Any]) -> str:
    if a.get("status") == "unknown":
        return f"{a['course']}: devam verisi yok (SAIS'te yoklama girilmemiş)"
    if a.get("rule_kind") == "max_missed_hours":
        rule = f"sınır en çok {a['limit_value']} saat kaçırma"
    else:
        rule = f"FZ sınırı %{a['min_attendance']:g}"
    parts = [f"{a['course']}: oran {a['ratio'] or '?'} · {rule}"]
    if a["over_budget"]:
        parts.append("dönem payı aşıldı")
    elif a["can_still_miss"] is not None:
        parts.append(f"en fazla {a['can_still_miss']} saat daha kaçırabilirsin")
    if a["below_now"]:
        parts.append("şu an sınırın altında")
    for e in a.get("limits", []):
        if e["scope"] == "lab":
            if e.get("note"):
                parts.append(e["note"])
            elif e["can_still_miss"] is not None:
                parts.append(f"lab: en fazla {e['can_still_miss']} saat daha")
    return " · ".join(parts)


# -- sınav çakışması ve yoğunluk -----------------------------------------------------------------

def _local_date(iso: str, tz: str) -> str:
    return from_iso(iso).astimezone(ZoneInfo(tz)).date().isoformat()


def exam_conflicts(store: Store, now: datetime, tz: str, days: int = CONFLICT_DAYS) -> list[dict[str, Any]]:
    """Aynı gün farklı derslerden iki+ sınav ve sınav günü ya da bir gün öncesine düşen teslimler."""
    until = to_iso(now + timedelta(days=days))
    rows = read.upcoming(store.conn, to_iso(now), until)
    exams: dict[str, list[dict[str, Any]]] = defaultdict(list)
    due: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if not r["due_at"]:
            continue
        v = item_view(r, now, tz)
        (exams if r["kind"] == "exam" else due)[_local_date(r["due_at"], tz)].append(v)
    out = []
    for day in sorted(exams):
        courses = sorted({e["course"] for e in exams[day]})
        prev = (datetime.fromisoformat(day) - timedelta(days=1)).date().isoformat()
        nearby = [d for d in due.get(day, []) + due.get(prev, []) if d.get("submitted") is not True]
        if len(courses) < 2 and not nearby:
            continue
        out.append({
            "date": day, "weekday": i18n.weekday(datetime.fromisoformat(day).weekday()),
            "exam_courses": courses, "same_day_exams": len(courses) >= 2,
            "deadlines": [{"course": d["course"], "untrusted_title": d["untrusted_title"],
                           "due_local": d.get("due_local")} for d in nearby],
        })
    return out


def conflict_text(c: dict[str, Any]) -> str:
    date = f"{c['date'][8:10]}.{c['date'][5:7]} {c['weekday']}"
    parts = []
    if c["same_day_exams"]:
        parts.append(f"aynı gün {len(c['exam_courses'])} sınav ({', '.join(c['exam_courses'])})")
    else:
        parts.append(f"{', '.join(c['exam_courses'])} sınavı")
    if c["deadlines"]:
        parts.append(f"sınav günü/öncesi {len(c['deadlines'])} teslim ("
                     + ", ".join(d["course"] for d in c["deadlines"]) + ")")
    return f"{date}: " + " · ".join(parts)


# -- not hesabı -----------------------------------------------------------------------------------

_CATEGORIES = grade_match.KINDS  # tek kaynak: SAIS↔Moodle eşleştirmesiyle aynı türler


_MULTI = re.compile(r"(?i)\band\b|&|\b(?:assignments|homeworks|quizzes|quizes|labs|exams|tests|projects|reports)\b")


def _category(text: str) -> str | None:
    return grade_match.kind_of(text)


def _number(text: str) -> int | None:
    return grade_match.number_of(text)


def _percent(row: Any) -> float | None:
    if row["grade_raw"] is None:
        return None
    if row["percentage_text"]:
        m = re.search(r"(\d+(?:[.,]\d+)?)", row["percentage_text"])
        if m:
            return float(m.group(1).replace(",", "."))
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*[–-]\s*(\d+(?:[.,]\d+)?)", row["range_text"] or "")
    if m:
        hi = float(m.group(2).replace(",", "."))
        if hi > 0:
            return 100 * float(row["grade_raw"]) / hi
    return None


_STOP = {"the", "and", "for", "from", "with", "upload", "submission", "submit", "part", "grade", "total",
         "exam", "class", "individual", "team", "idea", "professional", "communication", "course", "ders"}


def _tokens(text: str | None) -> set[str]:
    from odtu_asistan.text import fold

    return {w for w in re.findall(r"[a-z]+", fold(text or "")) if len(w) > 2 and w not in _STOP}


def _range_hi(row: Any) -> float | None:
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*[–-]\s*(\d+(?:[.,]\d+)?)", row["range_text"] or "")
    return float(m.group(2).replace(",", ".")) if m else None


def _moodle_weight(row: Any) -> float | None:
    m = re.search(r"(\d+(?:[.,]\d+)?)", row["weight_text"] or "") if "weight_text" in row.keys() else None
    return float(m.group(1).replace(",", ".")) if m else None


@dataclass
class WeightSet:
    components: list[dict[str, Any]]
    source: str          # gösterilecek metin
    key: str             # elle | moodle_kayıt | moodle | stars


def weight_sets(conn: Any, course_id: int) -> list[WeightSet]:
    """Aday ağırlık setleri, öncelik sırasıyla: elle > kaydedilmiş Moodle (grade --from-moodle /
    save_grade_weights) > sync'te ayrıştırılan Moodle syllabus'ı > SAIS."""
    from odtu_asistan.services.syllabus_rules import moodle_rules

    out: list[WeightSet] = []
    rows = [dict(r) for r in conn.execute(
        """SELECT ord, label AS type, label, count, weight, method, source_file FROM moodle_weights
           WHERE course_id = ? ORDER BY ord""", (course_id,))]
    if rows:
        r0 = rows[0]
        if r0["method"] == "elle":
            return [WeightSet(rows, "elle girilen ağırlıklar", "elle")]
        src = f"Moodle syllabus'ı ({r0['source_file']})" if r0["source_file"] else "Moodle syllabus'ı"
        out.append(WeightSet(rows, f"{src}, {'model' if r0['method'] == 'model' else 'kurallı ayrıştırıcı'} "
                                   "okudu", "moodle_kayıt"))
    m, mrow = moodle_rules(conn, course_id)
    if m is not None and m.assessments:
        comps = [{"ord": 1000 + i, "type": a.label, "label": a.label, "count": a.count, "weight": a.weight,
                  "parts": list(a.parts)} for i, a in enumerate(m.assessments)]
        out.append(WeightSet(comps, f"Moodle syllabus'ı ({mrow['file_name']}, sync'te "
                                    f"{'model' if m.method == 'model' else 'kurallı ayrıştırıcı'} okudu)", "moodle"))
    stars = [dict(r) for r in conn.execute(
        "SELECT ord, type, label, count, weight FROM assessment_weights WHERE course_id = ? ORDER BY ord",
        (course_id,))]
    if stars:
        out.append(WeightSet(stars, "SAIS syllabus'ı", "stars"))
    return out


def grade_components(conn: Any, course_id: int) -> tuple[list[dict[str, Any]], str]:
    """En öncelikli ağırlık seti ve kaynağı (doğrulamasız; `build_grade_plan` Moodle toplamıyla doğrular)."""
    sets = weight_sets(conn, course_id)
    return (sets[0].components, sets[0].source) if sets else ([], "ağırlık yok")


def _match_score(c: dict[str, Any], label: str, cat: str | None, num: int | None, g: Any,
                 hi: float | None, weight: float, alias: str | None = None, intro: str | None = None
                 ) -> tuple[float, list[str]]:
    """Not ↔ bileşen benzerliği ve gerekçesi: ortak kelime, tür, numara, Moodle puan aralığı = ağırlık,
    syllabus haftalık konularındaki kalem adı (alias) ve ödev açıklaması (intro)."""
    reasons: list[str] = []
    lt = _tokens(label)
    overlap = len(_tokens(g["title"]) & lt)
    score = 1.0 * overlap
    if overlap:
        reasons.append(f"başlıkta {overlap} ortak kelime")
    a_overlap = len(_tokens(alias) & lt) if alias else 0
    if a_overlap:
        score += 1.0 * a_overlap
        reasons.append(f"syllabus haftalık konusunda bu kalemin adı bileşenle {a_overlap} kelime ortak")
    i_overlap = min(2, len(_tokens(intro) & lt)) if intro else 0
    if i_overlap:
        score += 0.5 * i_overlap
        reasons.append("ödev açıklaması bileşene benziyor")
    if cat is not None and c["category"] == cat:
        score += 1.0
        reasons.append(f"tür aynı ({cat})")
    elif cat is not None and c["category"] is not None:
        if overlap == 0 and a_overlap == 0:
            return 0.0, []
        score -= 0.5   # "HW1 - Elevator Pitch" ödevdir: "Pitch Presentation"dan önce "Homeworks"
    if num is not None and c["number"] == num:
        score += 0.5
        reasons.append("numara aynı")
    if not reasons:
        return 0.0, []   # yalnızca puan aralığı tutması eşleşme sayılmaz (ör. "Bonus" 0–10 ↔ 10'luk bileşen)
    if hi is not None and weight > 0 and abs(hi - weight) < 0.01 and g["source"] == "moodle":
        score += 1.0
        reasons.append("Moodle puan aralığı bileşen ağırlığına eşit")
    return score, reasons


def _confidence(score: float, reasons: list[str]) -> str:
    strong = any(r.startswith(("syllabus haftalık", "Moodle puan aralığı")) for r in reasons) or \
        sum(1 for r in reasons if r.startswith(("tür aynı", "numara aynı", "başlıkta"))) >= 2
    if strong and score >= 2:
        return "high"
    return "medium" if score >= 1 else "low"


_SPLIT = re.compile(r"\s+(?:\+|&|and|ve)\s+", re.I)


def _implicit_parts(name: str) -> list[str]:
    """"Concept Paper + PITCH for the Idea" → iki parça (ağırlıkları bilinmiyor)."""
    parts = [p.strip() for p in _SPLIT.split(name or "") if p.strip()]
    return parts if len(parts) > 1 else []


def _grade_key(g: Any) -> tuple[str, str] | None:
    return (g["source"], g["external_id"]) if "external_id" in g.keys() and g["external_id"] else None  # noqa: SIM118


def _evaluate(comps_in: list[dict[str, Any]], grades: list[Any], manual: dict[int, float], *,
              mappings: dict[tuple[str, str], tuple[int, float | None]] | None = None,
              aliases: dict[str, str] | None = None, intros: dict[str, str] | None = None) -> dict[str, Any]:
    """Notları bileşenlere bağlar ve puanlar. Sıra: elle eşleştirme (`mappings`), sonra sezgisel eşleştirme.

    Notlanmamış kalemler de bağlanır ama puan doldurmaz (`matched_items`'ta öneri olarak görünür). Bileşenin
    yalnızca bir parçası olduğu anlaşılan kalem (Moodle aralığı ağırlıktan küçük, adı bileşenin bir parçasına
    uyuyor) kısmi doldurur, güveni düşük ve uyarılıdır; sessizce 1.0 yazılmaz.
    """
    mappings, aliases, intros = mappings or {}, aliases or {}, intros or {}
    comps = [dict(c) for c in comps_in]
    by_ord: dict[int, dict[str, Any]] = {}
    for c in comps:
        name = c["label"] or c["type"]
        c["name"] = name
        c["category"] = _category(f"{c['type']} {c['label']}")
        c["number"] = _number(c["label"] or c["type"]) if (c["count"] or 1) == 1 else None
        c["fills"] = []        # (oran, yüzde, moodle ağırlığı, kaynak)
        c["multi"] = (c["count"] or 1) == 1 and not c.get("parts") and bool(_MULTI.search(name))
        c["parts"] = [tuple(p) for p in c.get("parts") or []]
        c["parts_done"] = set()
        c["implicit"] = _implicit_parts(name) if (c["count"] or 1) == 1 and not c["parts"] else []
        c["matched"] = []      # bağlanan kalemler (notlu ya da değil)
        c["reserved"] = 0.0    # notsuz önerilerin ayırdığı pay
        by_ord[int(c["ord"])] = c
    warnings: list[str] = []
    unmatched: list[dict[str, Any]] = []
    ordered = sorted(grades, key=lambda g: _percent(g) is None)   # notlular önce
    for g in ordered:
        pct = _percent(g)
        cat = grade_match.norm_kind(g["title"], g["item_type"])
        num = _number(g["title"])
        hi = _range_hi(g)
        alias = aliases.get(f"{cat}:{num}") if cat and num is not None else None
        intro = intros.get(fold_title(g["title"]))
        key = _grade_key(g)
        pick: dict[str, Any] | None = None
        part: int | None = None
        frac: float | None = None
        conf, reasons = "low", []
        if key in mappings:
            ord_, mfrac = mappings[key]
            pick = by_ord.get(ord_)
            if pick is None:
                warnings.append(f"elle eşleştirme: '{g['title']}' için kayıtlı bileşen artık yok; yok sayıldı")
            else:
                frac = mfrac if mfrac is not None else 1 / (pick["count"] or 1)
                conf, reasons = "manual", ["elle eşleştirildi"]
        if pick is None:
            best: tuple[float, dict[str, Any] | None, int | None, list[str]] = (0.0, None, None, [])
            for c in comps:
                if c["ord"] in manual or c["multi"]:
                    continue
                used = sum(f[0] for f in c["fills"]) + c["reserved"]
                if used >= 1 - 1e-9:
                    continue
                weight = float(c["weight"] or 0)
                cands = [(c["name"], weight / (c["count"] or 1), None)]
                cands += [(p[0], p[1], i) for i, p in enumerate(c["parts"]) if i not in c["parts_done"]]
                for label, w, pidx in cands:
                    sc, why = _match_score(c, label, cat, num, g, hi, w, alias, intro)
                    if pidx is not None:
                        sc -= 0.25   # eşitlikte bütün bileşen
                    if sc > best[0]:
                        best = (sc, c, pidx, why)
            score, pick, part, reasons = best
            if pick is not None:
                conf = _confidence(score, reasons)
        if pick is None:
            if pct is not None:
                unmatched.append({"grade_id": g["id"] if "id" in g.keys() else None, "source": g["source"],  # noqa: SIM118
                                  "untrusted_title": g["title"], "score": round(pct, 1)})
            continue
        weight = float(pick["weight"] or 0)
        if frac is None:
            if part is not None:
                frac = pick["parts"][part][1] / weight if weight else 0
                pick["parts_done"].add(part)
            else:
                frac = 1 / (pick["count"] or 1)
                if pick["implicit"] and not (hi is not None and abs(hi - weight) < 0.01):
                    words = _tokens(f"{g['title']} {alias or ''}")
                    hit = [p for p in pick["implicit"] if _tokens(p) & words]
                    if hit and len(hit) < len(pick["implicit"]):
                        frac = hi / weight if hi and 0 < hi < weight and g["source"] == "moodle" \
                            else 1 / len(pick["implicit"])
                        conf = "low"
                        reasons = [*reasons, f"bileşenin yalnızca bir parçası ({hit[0]}); payı "
                                   f"{'Moodle aralığından' if hi and 0 < hi < weight else 'eşit sayılarak'} "
                                   f"{round(frac, 2)}"]
                        warnings.append(f"'{g['title']}' bileşenin ({pick['name']}) yalnızca bir parçası sayıldı "
                                        f"(pay {round(frac, 2)}); yanlışsa `odtu grade DERS --map N=ID:ORAN`")
        if conf == "low" and not any("parçası" in r for r in reasons) and pct is not None:
            warnings.append(f"'{g['title']}' → {pick['name']} eşleşmesi düşük güvenli; kontrol et "
                            "(`odtu grade DERS --map N=ID`)")
        entry = {"grade_id": g["id"] if "id" in g.keys() else None, "source": g["source"],  # noqa: SIM118
                 "untrusted_title": g["title"], "graded": pct is not None, "fraction": round(frac, 3),
                 "match_confidence": conf, "match_reason": "; ".join(reasons) or None}
        pick["matched"].append(entry)
        if pct is None:
            pick["reserved"] += frac
            continue
        pick["fills"].append((frac, pct, _moodle_weight(g), f"{g['source']}: {g['title']}", conf))

    rows = []
    earned = done_w = prefinal = 0.0
    m_earned = m_done = 0.0          # yalnızca Moodle kaynaklı dolgular (Moodle ders toplamıyla karşılaştırma)
    m_pairs: list[tuple[float, float]] = []   # (syllabus ağırlığı × oran, Moodle kalem ağırlığı)
    rank = {"manual": 3, "high": 2, "medium": 1, "low": 0}
    for i, c in enumerate(comps, 1):
        weight = float(c["weight"] or 0)
        count = c["count"] or 1
        conf = None
        if c["ord"] in manual:
            pct, frac, src, conf = manual[c["ord"]], 1.0, "elle", "manual"
        elif c["fills"]:
            frac = min(1.0, sum(f[0] for f in c["fills"]))
            mws = [f[2] for f in c["fills"]]
            if len(c["fills"]) > 1 and all(w for w in mws):
                # Grup ortalaması Moodle'daki kalem ağırlıklarıyla (weight %).
                pct = sum(f[1] * f[2] for f in c["fills"]) / sum(mws)  # type: ignore[arg-type, misc]
            else:
                pct = sum(f[1] * f[0] for f in c["fills"]) / sum(f[0] for f in c["fills"])
            src = "; ".join(f[3] for f in c["fills"])
            conf = min((f[4] for f in c["fills"]), key=lambda x: rank[x])
        else:
            pct, frac, src = None, 0.0, None
        got = weight * frac * (pct or 0) / 100
        if c["ord"] not in manual:
            for f in c["fills"]:
                if f[3].startswith("moodle:"):
                    m_earned += weight * f[0] * f[1] / 100
                    m_done += weight * f[0]
                    if f[2]:
                        m_pairs.append((weight * f[0], float(f[2])))
        earned += got
        done_w += weight * frac
        if c["category"] != "final":
            prefinal += got
        reason = "; ".join(m["match_reason"] for m in c["matched"] if m["graded"] and m["match_reason"]) or None
        rows.append({"index": i, "untrusted_name": c["name"], "category": c["category"], "count": count,
                     "weight": hours_value(weight), "score": None if pct is None else round(pct, 1),
                     "done_fraction": round(frac, 2), "points": round(got, 2), "untrusted_source": src,
                     "match_confidence": conf, "match_reason": "elle girilen not" if c["ord"] in manual else reason,
                     "matched_items": c["matched"],
                     "multi": c["multi"] and pct is None, "_ord": c["ord"]})
    return {"rows": rows, "comps": comps, "earned": earned, "done_w": done_w, "prefinal": prefinal,
            "m_earned": m_earned, "m_done_w": m_done, "m_pairs": m_pairs, "unmatched": unmatched,
            "match_warnings": list(dict.fromkeys(warnings))}


def fold_title(title: str | None) -> str:
    from odtu_asistan.text import fold

    return " ".join(fold(title or "").split())


TOTAL_TOLERANCE_PCT = 0.5     # Moodle ders toplamı ile hesap yüzdesi arasındaki kabul edilen fark (puan)
TOTAL_TOLERANCE_POINTS = 0.5  # puanla toplayan not defterinde (ör. 14.5/15) kabul edilen fark
WEIGHT_SHARE_TOLERANCE = 0.01


def _total_check(total: Any, ev: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """Hesap Moodle'daki "Ders toplamı" ile tutuyor mu? Yalnızca Moodle kaynaklı bileşenlerle karşılaştırılır
    (Moodle toplamı SAIS'teki notları içermez, madde 6). Karşılaştırılamıyorsa (None, neden)."""
    if total is None:
        return None, "Moodle'da ders toplamı yok"
    lo_hi = re.search(r"(\d+(?:[.,]\d+)?)\s*[–-]\s*(\d+(?:[.,]\d+)?)", total["range_text"] or "")
    hi = float(lo_hi.group(2).replace(",", ".")) if lo_hi else None
    if hi is not None and hi <= 0:
        return None, "Moodle ders toplamının aralığı 0–0: not defteri kurulmamış"
    if total["grade_raw"] is None:
        return None, "Moodle'da henüz notlanmış kalem yok (ders toplamı boş)"
    if ev["m_done_w"] <= 0:
        return None, "hiçbir Moodle notu bir syllabus bileşenine bağlanmadı; karşılaştırılacak bir şey yok"
    raw = float(total["grade_raw"])
    ours_pct = 100 * ev["m_earned"] / ev["m_done_w"]
    out: dict[str, Any] = {"basis": "yalnızca Moodle kaynaklı bileşenler", "tolerance_pct": TOTAL_TOLERANCE_PCT,
                           "weighting_differs": False}
    if hi is not None and abs(hi - 100) > 0.5:
        # Moodle puanla topluyor (ör. 14.5/15): üst sınır notlanan ağırlığa, puan kazanılana eşit olmalı.
        moodle_pct = 100 * raw / hi
        scale_ok = abs(hi - ev["m_done_w"]) <= TOTAL_TOLERANCE_POINTS
        pts_ok = abs(raw - ev["m_earned"]) <= TOTAL_TOLERANCE_POINTS
        out["matches"] = scale_ok and pts_ok
        out["weighting_differs"] = not scale_ok and abs(moodle_pct - ours_pct) <= TOTAL_TOLERANCE_PCT
        out["detail"] = (f"Moodle ders toplamı {raw:g}/{hi:g} (%{moodle_pct:.2f}), Moodle kaynaklı bileşenlerle hesap "
                         f"{ev['m_earned']:.2f}/{ev['m_done_w']:.2f} (%{ours_pct:.2f})")
        return out, None
    pct = _percent(total)
    if pct is None:
        return None, "Moodle ders toplamının yüzdesi okunamadı"
    out["matches"] = abs(pct - ours_pct) <= TOTAL_TOLERANCE_PCT
    pairs = ev.get("m_pairs") or []
    if len(pairs) > 1:
        sw, mw = sum(p[0] for p in pairs), sum(p[1] for p in pairs)
        out["weighting_differs"] = bool(sw and mw) and any(
            abs(a / sw - b / mw) > WEIGHT_SHARE_TOLERANCE for a, b in pairs)
    out["detail"] = f"Moodle ders toplamı %{pct:g}, Moodle kaynaklı bileşenlerle hesaplanan ortalama %{ours_pct:.2f}"
    return out, None


def _course_total_check(total: Any, ev: dict[str, Any]) -> tuple[bool | None, str | None]:
    """(tutuyor mu, açıklama); karşılaştırılamıyorsa (None, None)."""
    info, _ = _total_check(total, ev)
    return (info["matches"], info["detail"]) if info else (None, None)


def _rule_categories(names: tuple[str, ...]) -> set[str]:
    return {c for c in (_category(n) for n in names) if c}


def _points_status(current: float, remaining: float | None, threshold: float) -> str:
    if current >= threshold:
        return "met"
    if remaining is not None and current + remaining < threshold:
        return "unreachable"
    return "pending"


_POINTS_TERM = {"met": "ok", "unreachable": "failed", "below": "at_risk"}


def _fz_points(rules: list[tuple[Any, str]], rows: list[dict[str, Any]], comps: list[dict[str, Any]]
               ) -> list[dict[str, Any]]:
    """FZ puan kurallarını gerçekten değerlendirir.

    Kuralın ölçüsü (`measure`, madde 4) açıktır: accumulated_points (birikmiş puan; "N/100 … weighted average"
    ise sayılan bileşenlerin toplam ağırlığına göre 100'e ölçekli), average_of_graded (yalnızca notlanmış
    bileşenlerin ağırlıklı ortalaması) ya da both (metin ikisine de uyuyor: ikisi de hesaplanır). `basis` yapılan
    hesabı anlatır. `status` eski anlamıyla (met | unreachable | pending | below) kalır; `term_status` FZ
    koşul ağacındaki terimin durumudur (ok | pending | at_risk | failed).
    """
    from odtu_asistan.services.syllabus_rules import measure_of

    out = []
    for rule, source in rules:
        pairs = list(zip(comps, rows, strict=True))
        if rule.before == "final_assignment":
            pre = [(c, r) for c, r in pairs if c["category"] != "final"
                   and not re.search(r"(?i)final", c["name"] or "")]
        else:
            pre = [(c, r) for c, r in pairs if c["category"] != "final"]
        cats = _rule_categories(rule.components)
        if cats:
            pre = [(c, r) for c, r in pre if c["category"] in cats]
        measure = measure_of(rule)
        scaled = bool(re.search(r"(?i)weighted\s+average", rule.raw_text or "")) or bool(cats and rule.out_of == 100)
        got = sum(r["points"] for _, r in pre)
        total_w = sum(float(c["weight"] or 0) for c, _ in pre)
        left_w = sum(float(c["weight"] or 0) * (1 - r["done_fraction"]) for c, r in pre)
        done = sum(float(c["weight"] or 0) * r["done_fraction"] for c, r in pre)
        avg = 100 * got / done if done else None
        entry: dict[str, Any] = {"kind": rule.kind, "measure": measure, "threshold": hours_value(rule.threshold),
                                 "out_of": hours_value(rule.out_of), "components": list(rule.components),
                                 "before": rule.before, "rule_source": source,
                                 "counted": [r["untrusted_name"] for _, r in pre]}
        if rule.kind == "min_average":
            status = "pending" if avg is None else ("met" if avg >= rule.threshold else "below")
            entry.update({"current_average": None if avg is None else round(avg, 1), "status": status,
                          "term_status": _POINTS_TERM.get(status, "pending"), "basis_label": "ortalama",
                          "basis": "notlanmış bileşenlerin ağırlıklı ortalaması (100 üzerinden)"})
            out.append(entry)
            continue
        if scaled and total_w:
            current, remaining = 100 * got / total_w, 100 * left_w / total_w
            entry["basis_label"] = "birikmiş puan, 100'e ölçekli"
            acc_basis = ("birikmiş ağırlıklı puan: sayılan bileşenlerden toplanan puan, bu bileşenlerin toplam "
                         f"ağırlığına ({hours_value(round(total_w, 2))}) göre 100'e ölçekli")
        else:
            current, remaining = got, left_w
            entry["basis_label"] = "toplanan puan"
            acc_basis = "birikmiş puan: sayılan bileşenlerden toplanan ders puanı (ölçeklenmemiş)"
        status = _points_status(current, remaining, rule.threshold)
        entry.update({"current_points": round(current, 2), "remaining_before_deadline": round(remaining, 2),
                      "status": status})
        avg_basis = "current_average: yalnızca notlanmış bileşenlerin ağırlıklı ortalaması (100 üzerinden)"
        if measure == "accumulated_points":
            term = _POINTS_TERM.get(status, "pending")
            entry["basis"] = acc_basis
        elif measure == "average_of_graded":
            term = "pending" if avg is None else ("ok" if avg >= rule.threshold else "at_risk")
            entry["current_average"] = None if avg is None else round(avg, 1)
            entry["basis_label"] = "notlanmışların ortalaması"
            entry["basis"] = f"{avg_basis}; current_points: {acc_basis}"
        else:   # both: birikmiş puan eşiği geçtiyse tamam, ulaşılamazsa düştü; arada ortalamaya bakılır
            entry["current_average"] = None if avg is None else round(avg, 1)
            entry["basis_label"] = f"{entry['basis_label']} + notlanmışların ortalaması"
            entry["basis"] = (f"metin iki okumaya da uyuyor, ikisi de hesaplandı. current_points: {acc_basis}; "
                              f"{avg_basis}")
            if status in ("met", "unreachable"):
                term = _POINTS_TERM[status]
            else:
                term = "pending" if avg is None or avg >= rule.threshold else "at_risk"
        entry["term_status"] = term
        out.append(entry)
    return out


_ATT_TERM = {"ok": "ok", "warning": "at_risk", "critical": "at_risk", "exceeded": "failed", "unknown": "unknown"}


def _fz_condition(store: Store, course_id: int, u: Any, points: list[dict[str, Any]]) -> dict[str, Any]:
    """FZ koşul ağacının (syllabus_rules.fz_condition) terimlerini değerlendirir (madde 4)."""
    from odtu_asistan.services.syllabus_rules import eval_condition, tree_refs

    if not u.fz_condition:
        return {}
    summ = store.conn.execute("SELECT ratio FROM attendance_summary WHERE course_id = ?", (course_id,)).fetchone()
    limits = course_attendance_limits(store, course_id, summ["ratio"] if summ else None)
    terms: dict[str, dict[str, Any]] = {}
    for ref in tree_refs(u.fz_condition):
        if ref in terms:
            continue
        if ref.startswith("attendance:"):
            _, scope, *kind = ref.split(":")
            rows = [e for e in limits if e["scope"] == scope and (not kind or e["rule_kind"] == kind[0])]
            st = rollup_status(rows)[0] if rows else "unknown"
            terms[ref] = {"status": _ATT_TERM[st], "attendance_status": st}
            if rows:
                terms[ref]["can_still_miss"] = min((e["can_still_miss"] for e in rows
                                                    if e["can_still_miss"] is not None), default=None)
        else:
            idx = int(ref.split(":")[1]) if ref.split(":")[1].isdigit() else 0
            p = points[idx - 1] if 1 <= idx <= len(points) else None
            terms[ref] = {"status": p["term_status"] if p else "unknown"}
            if p is not None:
                terms[ref].update({k: p[k] for k in ("threshold", "out_of", "current_points", "current_average")
                                   if k in p})
    return {"condition": u.fz_condition, "condition_source": u.fz_source,
            "untrusted_condition_text": u.fz_condition_text, "terms": terms,
            "status": eval_condition(u.fz_condition, {k: v["status"] for k, v in terms.items()})}


class TargetError(ValueError):
    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.code, self.message, self.extra = code, message, extra


def resolve_targets(targets: tuple[float | str, ...] | None, scale: list[dict[str, Any]]
                    ) -> tuple[list[tuple[float, str | None]], str]:
    """Hedefler: sayı (100 üzerinden) ya da harf ("B+"). Harf tablosu biliniyorsa varsayılan hedefler geçer
    harflerin alt sınırlarıdır; bilinmiyorsa DEFAULT_TARGETS. Dönüş: [(değer, harf)], kaynak."""
    from odtu_asistan.services.syllabus_rules import letter_for

    mins = {r["letter"]: float(r["min"]) for r in scale}
    if not targets:
        if scale:
            passing = [r for r in scale if r["min"] > 0 and not r["letter"].startswith("F")]
            return [(float(r["min"]), r["letter"]) for r in passing], "letter_scale"
        return [(float(t), None) for t in DEFAULT_TARGETS], "default"
    out: list[tuple[float, str | None]] = []
    for t in targets:
        if isinstance(t, str) and not re.fullmatch(r"\s*\d+(?:[.,]\d+)?\s*", t):
            letter = t.strip().upper()
            if not scale:
                raise TargetError("no_letter_scale", "bu dersin syllabus'ında harf tablosu yok; hedefi yüzde ver")
            if letter not in mins:
                raise TargetError("unknown_letter", f"'{t}' harf tablosunda yok", letters=list(mins))
            out.append((mins[letter], letter))
        else:
            v = float(str(t).replace(",", "."))
            out.append((v, letter_for(v, scale) if scale else None))
    return out, "given"


def build_grade_plan(store: Store, course: read.CourseRef, targets: tuple[float | str, ...] | None = None
                     ) -> dict[str, Any]:
    """Syllabus ağırlıkları + bulunan notlar → toplanan puan, kalan ağırlık, hedefler için gereken ortalama.

    Ağırlıklar birleşik syllabus'tan (elle > Moodle > SAIS); seçilen set Moodle'ın "Ders toplamı"yla
    doğrulanır, tutmazsa tutan set seçilir ve `warnings`'e yazılır. Not eşleştirmesi tahmindir (başlık
    kelimeleri, tür, numara, Moodle puan aralığı); elle girilen not her zaman önce gelir.
    """
    conn = store.conn
    sets = weight_sets(conn, course.id)
    shadowed = grade_match.shadowed_ids(read.grades(conn, course.id))
    grades = [g for g in conn.execute(
        """SELECT id, source, external_id, title, item_type, module, grade_raw, percentage_text, range_text,
                  weight_text
           FROM grades
           WHERE course_id = ? AND removed_at IS NULL
             AND COALESCE(item_type, '') NOT IN ('course', 'category') ORDER BY (source = 'moodle') DESC, id""",
        (course.id,)) if int(g["id"]) not in shadowed]  # SAIS kopyası iki kez sayılmasın; notsuzlar öneri olur
    total = conn.execute(
        """SELECT grade_raw, percentage_text, range_text FROM grades WHERE course_id = ? AND source = 'moodle'
             AND item_type = 'course' AND removed_at IS NULL""", (course.id,)).fetchone()
    manual_rows = conn.execute("SELECT component_ord, label, score FROM manual_scores WHERE course_id = ?",
                               (course.id,)).fetchall()

    mapping_rows = conn.execute(
        """SELECT grade_source, grade_external_id, component_ord, component_label, fraction FROM grade_mappings
           WHERE course_id = ?""", (course.id,)).fetchall()
    from odtu_asistan.services.syllabus_rules import aliases_for

    aliases = aliases_for(conn, course.id)
    intros = {fold_title(r["title"]): r["body"] for r in conn.execute(
        "SELECT title, body FROM items WHERE course_id = ? AND kind = 'assignment' AND body IS NOT NULL",
        (course.id,))}

    def run(ws: WeightSet) -> dict[str, Any]:
        labels = {int(c["ord"]): (c["label"] or c["type"]) for c in ws.components}
        manual = {int(r["component_ord"]): float(r["score"]) for r in manual_rows
                  if labels.get(int(r["component_ord"])) == r["label"]}
        maps = {(r["grade_source"], r["grade_external_id"]): (int(r["component_ord"]), r["fraction"])
                for r in mapping_rows if labels.get(int(r["component_ord"])) == r["component_label"]}
        ev = _evaluate(ws.components, grades, manual, mappings=maps, aliases=aliases, intros=intros)
        stale = len(mapping_rows) - len(maps)
        if stale:
            ev["match_warnings"].append(f"{stale} elle eşleştirme bileşen adı değiştiği için yok sayıldı "
                                        "(syllabus yeniden okundu); yeniden eşleştir: `odtu grade DERS --map`")
        return ev

    warnings: list[str] = []
    chosen: WeightSet | None = sets[0] if sets else None
    empty = {"rows": [], "comps": [], "earned": 0.0, "done_w": 0.0, "prefinal": 0.0, "m_earned": 0.0,
             "m_done_w": 0.0, "m_pairs": [], "unmatched": [], "match_warnings": []}
    ev = run(chosen) if chosen else empty
    info, reason = _total_check(total, ev) if chosen else (None, "ağırlık yok")
    if chosen and info and not info["matches"] and chosen.key != "elle":
        for alt in sets[1:]:
            alt_ev = run(alt)
            alt_info, _ = _total_check(total, alt_ev)
            if alt_info and alt_info["matches"]:
                warnings.append(f"{chosen.source} ile hesap Moodle ders toplamıyla tutmuyor ({info['detail']}); "
                                f"tutan set kullanıldı: {alt.source}")
                chosen, ev, info = alt, alt_ev, alt_info
                break
        else:
            if not info["weighting_differs"]:
                warnings.append(f"Hesap Moodle ders toplamıyla tutmuyor ({info['detail']}); not eşleştirmesini kontrol "
                                "et (`odtu grade DERS --set N=PUAN`).")
    rows, comps, earned, done_w, prefinal = ev["rows"], ev["comps"], ev["earned"], ev["done_w"], ev["prefinal"]
    warnings += ev["match_warnings"]
    for r in rows:
        r.pop("_ord", None)

    total_w = sum(float(c["weight"] or 0) for c in comps)
    remaining = total_w - done_w
    avg = 100 * earned / done_w if done_w else None
    finals = [(c, r) for c, r in zip(comps, rows, strict=True) if c["category"] == "final"]
    final_w = sum(float(c["weight"] or 0) * (1 - r["done_fraction"]) for c, r in finals)
    other_rem = remaining - final_w
    from odtu_asistan.services.syllabus_rules import unified_for

    u = unified_for(conn, course.id)
    resolved, targets_source = resolve_targets(targets, u.letter_scale)
    plans = []
    for t, letter in resolved:
        need_avg = 100 * (t - earned) / remaining if remaining > 0 else None
        need_final = None
        if final_w > 0 and avg is not None:
            need_final = 100 * (t - earned - other_rem * avg / 100) / final_w
        plan: dict[str, Any] = {"target": hours_value(t)}
        if u.letter_scale:
            plan["letter"] = letter
        values = {"needed_avg_rest": need_avg, "needed_final_if_rest_at_avg": need_final}
        for k, v in values.items():
            plan[k] = None if v is None else round(min(max(v, 0.0), 100.0), 1)
        plan["already_secured"] = earned >= t or (need_avg is not None and need_avg <= 0)
        plan["unreachable"] = (need_avg is not None and need_avg > 100) or (remaining <= 0 and earned < t)
        plan["final_above_100"] = need_final is not None and need_final > 100
        plans.append(plan)

    srow = conn.execute("SELECT final_requirement FROM syllabi WHERE course_id = ?", (course.id,)).fetchone()
    att = next((a for a in attendance_limits(store) if a["course"] == course.label), None)
    fz: dict[str, Any] = {"untrusted_rule": (srow["final_requirement"] if srow else None) or next(
        (p.raw_text for p, _ in u.points_rules), None), "prefinal_points": round(prefinal, 2)}
    fz["points_rules"] = _fz_points([(p, s) for p, s in u.points_rules], rows, comps)
    first = next((p for p in fz["points_rules"] if p["kind"] == "points"), None)
    if first is not None:
        fz["points_needed"] = first["threshold"]
        fz["points_out_of"] = first["out_of"]
        fz["points_ok"] = first["status"] == "met"
        fz["rule_source"] = first["rule_source"]
    if att is not None:
        fz["attendance"] = {k: v for k, v in att.items() if k != "limits"}
    fz.update(_fz_condition(store, course.id, u, fz["points_rules"]))
    warnings += [f"syllabus: {w}" for w in u.warnings]
    return {
        "course": course.label, "weights_source": chosen.source if chosen else "ağırlık yok",
        "rule_source": chosen.key if chosen else None,
        "components": rows, "weights_total": hours_value(total_w),
        "earned": round(earned, 2), "graded_weight": hours_value(round(done_w, 2)),
        "remaining_weight": hours_value(round(remaining, 2)),
        "average_so_far": None if avg is None else round(avg, 1),
        "final_weight": hours_value(round(final_w, 2)),
        "final_components": [{"index": r["index"], "untrusted_name": r["untrusted_name"], "weight": r["weight"],
                              "done_fraction": r["done_fraction"]} for _, r in finals],
        "unmatched_items": ev["unmatched"],
        "course_total_check": info,
        **({"course_total_check_reason": reason} if info is None and reason else {}),
        "warnings": warnings, "plans": plans, "targets_source": targets_source,
        "letter_scale": u.letter_scale or None,
        **({"boundary_rule": u.boundary_rule} if u.letter_scale else {}),
        "fz": fz,
        "note": GRADE_PLAN_NOTE,
    }


# -- takvim (.ics) ---------------------------------------------------------------------------------

def _ics_escape(text: str) -> str:
    return (text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
            .replace("\r\n", "\\n").replace("\n", "\\n"))


def _fold(line: str) -> list[str]:
    raw = line.encode()
    if len(raw) <= 75:
        return [line]
    parts, cur = [], b""
    for ch in line:
        b = ch.encode()
        if len(cur) + len(b) > (75 if not parts else 74):
            parts.append(cur.decode())
            cur = b""
        cur += b
    parts.append(cur.decode())
    return [parts[0], *(" " + p for p in parts[1:])]


def _utc(iso: str) -> str:
    return from_iso(iso).astimezone(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ")


def build_ics(store: Store, now: datetime, tz: str, *, weeks: int = SEMESTER_WEEKS) -> str:
    """Ders programı (haftalık tekrar), sınavlar ve teslimler. UID'ler kararlı: yeniden içe aktarma günceller."""
    zone = ZoneInfo(tz)
    local_now = now.astimezone(zone)
    monday = (local_now - timedelta(days=local_now.weekday())).date()
    stamp = now.astimezone(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//ODTÜ Asistan//TR", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", "X-WR-CALNAME:Bilkent", f"X-WR-TIMEZONE:{tz}"]

    def event(uid: str, summary: str, props: list[str]) -> None:
        lines.extend(["BEGIN:VEVENT", f"UID:{uid}@odtu-asistan", f"DTSTAMP:{stamp}",
                      f"SUMMARY:{_ics_escape(summary)}", *props, "END:VEVENT"])

    exam_rows = read.upcoming(store.conn, to_iso(now), to_iso(now + timedelta(days=200)))
    last_exam = max((from_iso(r["due_at"]) for r in exam_rows if r["kind"] == "exam" and r["due_at"]), default=None)
    until = last_exam or (now + timedelta(weeks=weeks))
    until_s = until.astimezone(ZoneInfo("UTC")).strftime("%Y%m%dT235959Z")
    byday = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
    for wd in range(7):
        for b in day_blocks(store, wd):
            day = monday + timedelta(days=wd)
            start = f"{day:%Y%m%d}T{b['start'].replace(':', '')}00"
            end = f"{day:%Y%m%d}T{b['end'].replace(':', '')}00"
            kind = b.get("kind") or "ders"
            props = [f"DTSTART;TZID={tz}:{start}", f"DTEND;TZID={tz}:{end}",
                     f"RRULE:FREQ=WEEKLY;BYDAY={byday[wd]};UNTIL={until_s}"]
            if b.get("untrusted_room"):
                props.append(f"LOCATION:{_ics_escape(b['untrusted_room'])}")
            uid = re.sub(r"[^A-Za-z0-9]", "", f"class{b['course']}{wd}{b['start']}{kind}")
            event(uid, f"{b['course']} · {kind}", props)

    for r in exam_rows:
        if not r["due_at"]:
            continue
        course = r["course_code"] or r["course_name"] or "?"
        uid = f"{r['kind']}-{r['source']}-{r['id']}"
        if r["kind"] == "exam":
            end = r["ends_at"] or to_iso(
                from_iso(r["due_at"]) + timedelta(hours=2))
            props = [f"DTSTART:{_utc(r['due_at'])}", f"DTEND:{_utc(end)}",
                     "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Sınav", "TRIGGER:-P1D", "END:VALARM"]
            if r["location"]:
                props.insert(2, f"LOCATION:{_ics_escape(r['location'])}")
            event(uid, f"Sınav: {course} · {r['title']}", props)
        elif r["kind"] in ("assignment", "quiz") and (r["status"] or "") != "submitted":
            due = from_iso(r["due_at"])
            props = [f"DTSTART:{_utc(to_iso(due - timedelta(minutes=30)))}", f"DTEND:{_utc(r['due_at'])}",
                     "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Teslim", "TRIGGER:-PT3H", "END:VALARM"]
            if r["url"]:
                props.append(f"URL:{r['url']}")
            event(uid, f"Teslim: {course} · {r['title']}", props)
    lines.append("END:VCALENDAR")
    return "\r\n".join(part for line in lines for part in _fold(line)) + "\r\n"
