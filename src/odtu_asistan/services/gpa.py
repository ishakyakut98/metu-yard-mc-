"""GPA senaryosu (`project_gpa`, `odtu gpa --if`): "bu dönem şu harfleri alsam GPA/CGPA kaç olur".

Hesabı kod yapar, model değil. Başlangıç SAIS transkriptinin son açıklanan dönemindeki toplamlarıdır
(`semester_records.total_credits/total_points`; CGPA = puan / kredi). Bu dönemin harfsiz dersleri
senaryodaki harfle eklenir. Tekrar alınan derste (ODTÜ: son not geçerli) eski
denemenin kredisi ve puanı toplamdan çıkar; eski deneme sayılmayan bir harfse (W, U, …) zincirde
geriye gidilir. Kredisi 0 olan dersler (staj, GE 250) hesaba girmez.

`include_remaining`: müfredatta henüz alınmamış dersler/seçmeli yuvaları da (mezuniyete kadar) eklenir.
curriculum.php alınmamış dersin kredisini göstermez; SAIS sync bunu syllabus'tan (zorunlu ders) ve seçmeli
set sayfasından (`course_credits`) bir kez okur. Hâlâ bilinmeyen krediler `assumed_credits` (varsayılan 3)
sayılır ve sonuçta `credits_assumed` diye işaretlenir; setteki dersler farklı kredideyse en sık görülen
değer kullanılır ve `credits_typical` işaretlenir. GE ve staj kalemleri S/U ve kredisiz varsayılıp dışarıda kalır.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Any

from odtu_asistan.store.repo import Store

# ODTÜ harf notları (S, U, EX, W, I, NI ortalamaya girmez).
POINTS = {"AA": 4.0, "BA": 3.5, "BB": 3.0, "CB": 2.5, "CC": 2.0, "DC": 1.5, "DD": 1.0, "FD": 0.5, "FF": 0.0,
          "NA": 0.0}
# Dönem ortalamasına göre ODTÜ onur listesi (ek koşullar: tam yük, başarısız/eksik ders olmaması vb.).
HONOR_MIN, HIGH_HONOR_MIN = 3.00, 3.50
LETTERS = tuple(POINTS)


class GpaError(Exception):
    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra


_CODE = re.compile(r"([A-Za-z]{2,5})[\s_\-]*(\d{3,4})")


def norm_code(text: str) -> str:
    """'EE301', 'ee-301', 'HIST_2201', "'EE 301'" → 'EE 301'; kod yoksa olduğu gibi (büyük harf)."""
    m = _CODE.search(text)
    return f"{m.group(1).upper()} {m.group(2)}" if m else " ".join(text.upper().split())


def norm_letter(text: str) -> str:
    letter = text.strip().strip("'\"").strip().upper()
    if letter not in POINTS:
        raise GpaError("bad_letter", f"geçersiz harf: {text} (geçerli: {', '.join(LETTERS)})")
    return letter


@dataclass
class _Attempt:
    semester: str
    code: str
    letter: str | None
    credits: float
    points: float | None
    repeating: str | None


def _attempts(conn: sqlite3.Connection, source: str = "stars") -> list[_Attempt]:
    return [_Attempt(r["semester"], r["code"], r["letter"], float(r["credits"] or 0), r["points"], r["repeating"])
            for r in conn.execute("SELECT semester, code, letter, credits, points, repeating FROM letter_grades "
                                  "WHERE removed_at IS NULL AND source = ? ORDER BY id", (source,))]


def _counted(a: _Attempt) -> bool:
    return a.letter in POINTS and a.credits > 0


def _replaced(by_key: dict[tuple[str, str], _Attempt], a: _Attempt) -> _Attempt | None:
    """Tekrar zincirinde toplama sayılmış en yakın eski deneme."""
    seen = set()
    ref = a.repeating
    while ref and ref not in seen:
        seen.add(ref)
        # "2024-2025 Spring GE 250": ders kodu son iki parça
        parts = ref.split(" ")
        sem, code = " ".join(parts[:-2]), " ".join(parts[-2:])
        prev = by_key.get((sem, code))
        if prev is None:
            return None
        if _counted(prev):
            return prev
        ref = prev.repeating
    return None


_FAIL = {"FD", "FF", "NA", "U"}


def credit_summary(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Kredi sayıları kodla: "kaç kredi aldım, kaçını geçtim" sorusu dönem kredilerini toplayarak
    cevaplanamaz (W, FZ ve tekrar alınan dersin eski denemesi o toplamlarda da var)."""
    attempts = _attempts(conn)
    if not attempts:
        return None
    by_key = {(a.semester, a.code): a for a in attempts}
    replaced = {id(old) for a in attempts if _counted(a) and (old := _replaced(by_key, a)) is not None}
    graded = [a for a in attempts if a.letter is not None]
    counted = [a for a in graded if _counted(a) and id(a) not in replaced]
    passed = [a for a in counted if a.letter not in _FAIL]
    failed = [a for a in counted if a.letter in _FAIL]
    current = [a for a in attempts if a.letter is None and a.credits > 0]
    base = conn.execute("SELECT total_credits FROM semester_records WHERE total_credits IS NOT NULL "
                        "AND source = 'stars' ORDER BY ord LIMIT 1").fetchone()

    def names(xs: list[_Attempt]) -> list[str]:
        return [f"{a.code} {a.letter} ({a.semester}, {a.credits:g} kr)" for a in xs]

    return {
        "cgpa_credits": sum(a.credits for a in counted),
        "stars_total_credits": float(base["total_credits"]) if base else None,
        "passed_credits": sum(a.credits for a in passed),
        "passed_courses": len(passed),
        "failed_not_repeated": names(failed),
        "in_progress_credits": sum(a.credits for a in current),
        "in_progress_courses": [a.code for a in current],
        "withdrawn": names(withdrawn := [a for a in graded if a.letter == "W"]),
        "withdrawn_count": len(withdrawn),
        "replaced_by_repeat": names([a for a in graded if id(a) in replaced]),
        "repeated_courses": (chains := _repeat_chains(attempts)),
        "repeated_count": len(chains),
        "lists_complete": True,
        "registered_credits_all_attempts": sum(a.credits for a in attempts),
        "remaining_curriculum": _remaining_credit_view(conn),
        "note": ("Kodla hesaplandı. withdrawn, repeated_courses ve failed_not_repeated listeleri TAMDIR: "
                 "transkriptteki bütün denemelerden çıkarıldı, başka W/tekrar/kalan ders yok; listede olmayan "
                 "bir ders ya da dönem ekleme. cgpa_credits = CGPA'ya sayılan kredi (tekrar alınan dersin yalnızca son "
                 "notu; W/S/U ve 0 kredili dersler hariç), SAIS toplamıyla aynı olmalı. passed_credits = "
                 "geçilen (FD/FF/NA dışı) kredi. semesters[].credits dönemde kayıtlı kredidir; bunları "
                 "toplama. remaining_curriculum = müfredatta henüz alınmamış kalemler (kredisi bilinmeyenler credits_unknown'da; S/U ve staj kalemleri ayrı); mezuniyete kalan ≈ in_progress + remaining. Bu dönem harfsiz dersler (in_progress) henüz hiçbir toplamda yok."),
    }


_NO_GPA = ("internship", "staj", "summer practice")
_NO_GPA_DEPTS = {"TURK", "HIST", "OHS", "IS"}


def standing_label(gpa: float | None) -> str | None:
    """Dönem ortalamasına göre ODTÜ onur etiketi (ek koşullar hariç)."""
    if gpa is None:
        return None
    if gpa >= HIGH_HONOR_MIN:
        return "Yüksek Onur"
    if gpa >= HONOR_MIN:
        return "Onur"
    return None


def minor_summary(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Yandal / ÇAP: ana programdan ayrı ortalama (ODTÜ'de yandal notları ana GPA'ya girmez)."""
    attempts = _attempts(conn, "sais_minor")
    if not attempts:
        return None
    by_program: dict[str, list[_Attempt]] = {}
    for a in attempts:
        by_program.setdefault(a.repeating or "MINOR", []).append(a)
    out = []
    for program, xs in by_program.items():
        latest: dict[str, _Attempt] = {}
        for a in sorted(xs, key=lambda a: a.semester):  # eskiden yeniye: son not geçerli
            if _counted(a):
                latest[a.code] = a
        cr = sum(a.credits for a in latest.values())
        pts = sum(POINTS[a.letter] * a.credits for a in latest.values() if a.letter)
        out.append({"program": program, "credits": cr, "points": pts,
                    "gpa": round(pts / cr, 2) if cr else None,
                    "courses": [f"{a.code} {a.letter or 'devam ediyor'} ({a.semester})" for a in
                                sorted(xs, key=lambda a: a.semester)]})
    return {"programs": out, "note": "Yandal ortalaması kodla hesaplandı; ana program GPA/CGPA'sına girmez."}


def _repeat_chains(attempts: list[_Attempt]) -> list[str]:
    """Birden çok kez alınan dersler, eskiden yeniye: "TURK 102: C (2024-2025 Spring) → W (…) → A- (…)"."""
    by_code: dict[str, list[_Attempt]] = {}
    for a in reversed(attempts):  # letter_grades en yeni dönemden eskiye sıralı
        by_code.setdefault(a.code, []).append(a)
    return [f"{code}: " + " → ".join(f"{a.letter or 'devam ediyor'} ({a.semester})" for a in xs)
            for code, xs in by_code.items() if len(xs) > 1]


def _remaining_credit_view(conn: sqlite3.Connection) -> dict[str, Any]:
    items = remaining_items(conn)
    known = [i for i in items if i["credits"] is not None]
    unknown = [i["course"] for i in items if i["credits"] is None and not i["no_gpa"]]
    known_sum = sum(float(i["credits"]) for i in known if not i["no_gpa"])
    return {"courses": len(items), "known_credits": known_sum,
            "credits_unknown": unknown,
            "estimated_credits": known_sum + 3.0 * len(unknown),
            "estimate_note": (f"{len(unknown)} kalemin kredisi SAIS müfredatında yok, 3 sayıldı "
                              "(`odtu gpa --credit KOD=KREDI` ile düzeltilebilir)") if unknown else "krediler SAIS'ten",
            "no_gpa_items": [i["course"] for i in items if i["no_gpa"]]}


def remaining_items(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Müfredatta 'Not taken' kalemler: ders kodu ya da seçmeli yuvası adı, bilinen kredi (yoksa None)."""
    from odtu_asistan.store.read import curriculum_items

    out = []
    for r in curriculum_items(conn):
        if r["status"] != "Not taken":
            continue
        label = r["code"] or r["name"]
        code = r["code"] or ""
        # ODTÜ: staj (EE 300/400 gibi xx0 kodlu 0 kredi), Türkçe, Atatürk ilkeleri, İSG ve S/U dersleri ortalamaya girmez.
        no_gpa = (code.split(" ")[0] in _NO_GPA_DEPTS or bool(re.match(r"^[A-Z]+ \d00$", code))
                  or any(w in (r["name"] or "").lower() for w in _NO_GPA))
        out.append({"course": label, "name": r["name"], "credits": r["credits_known"], "no_gpa": no_gpa,
                    "typical": not r["credits_uniform"], "credits_source": r["credits_source"]})
    return out


def project_gpa(store: Store, letters: dict[str, str], default_letter: str = "", *,
                include_remaining: bool = False, remaining_letter: str = "",
                assumed_credits: float = 3.0, course_credits: dict[str, float] | None = None) -> dict[str, Any]:
    conn = store.conn
    base = conn.execute(
        """SELECT semester, cumgpa, total_credits, total_points FROM semester_records
           WHERE total_credits IS NOT NULL AND total_points IS NOT NULL AND source = 'stars'
           ORDER BY ord LIMIT 1""").fetchone()
    if base is None:
        raise GpaError("no_transcript", "SAIS transkripti okunmamış; `odtu sais login` gerekli")
    attempts = _attempts(conn)
    by_key = {(a.semester, a.code): a for a in attempts}
    current = [a for a in attempts if a.letter is None]
    if not current:
        raise GpaError("no_current", "harfi açıklanmamış (sürmekte olan) ders yok")
    semester = current[0].semester
    current = [a for a in current if a.semester == semester and a.credits > 0]
    wanted = {norm_code(k): norm_letter(v) for k, v in letters.items()}
    default = norm_letter(default_letter) if default_letter.strip() else None
    unknown = sorted(set(wanted) - {a.code for a in current})
    if unknown:
        raise GpaError("unknown_course", f"bu dönem alınan derslerde yok: {', '.join(unknown)}",
                       courses=[a.code for a in current])
    missing = [a.code for a in current if a.code not in wanted and default is None]
    if missing:
        raise GpaError("letters_needed", "her ders için harf ya da default_letter gerekli",
                       courses=[a.code for a in current], missing=missing)

    credits, points = float(base["total_credits"]), float(base["total_points"])
    sem_credits = sem_points = 0.0
    rows = []
    for a in current:
        letter = wanted.get(a.code, default)
        assert letter is not None
        p = POINTS[letter] * a.credits
        sem_credits += a.credits
        sem_points += p
        old = _replaced(by_key, a)
        if old is not None:
            credits -= old.credits
            points -= float(old.points or 0)
        credits += a.credits
        points += p
        rows.append({"course": a.code, "credits": a.credits, "letter": letter, "points": round(p, 2),
                     "replaces": f"{old.semester} {old.letter}" if old else None})
    semester_cgpa = round(points / credits, 2) if credits else None

    remaining: dict[str, Any] | None = None
    if include_remaining:
        rl = norm_letter(remaining_letter) if remaining_letter.strip() else default
        if rl is None:
            raise GpaError("letters_needed", "kalan dersler için remaining_letter ya da default_letter gerekli")
        overrides = {norm_code(k): float(v) for k, v in (course_credits or {}).items()}
        items, skipped, assumed = [], [], 0
        for it in remaining_items(conn):
            if it["no_gpa"]:
                skipped.append(it["course"])
                continue
            key = norm_code(it["course"])
            cr = overrides.get(key, it["credits"])
            was_assumed = cr is None
            cr = float(assumed_credits if cr is None else cr)
            assumed += was_assumed
            p = POINTS[rl] * cr
            credits += cr
            points += p
            row = {"course": it["course"], "credits": cr, "credits_assumed": was_assumed, "letter": rl,
                   "points": round(p, 2)}
            if it["typical"] and key not in overrides and not was_assumed:
                row["credits_typical"] = True
            items.append(row)
        remaining = {"letter": rl, "courses": items, "credits": sum(i["credits"] for i in items),
                     "assumed_credit_count": assumed, "assumed_credits": assumed_credits,
                     "excluded_no_gpa": skipped}
    out = {
        "semester": semester,
        "base": {"after_semester": base["semester"], "credits": float(base["total_credits"]),
                 "points": float(base["total_points"]), "stars_cgpa": base["cumgpa"],
                 "cgpa": round(float(base["total_points"]) / float(base["total_credits"]), 2)},
        "courses": rows,
        "semester_gpa": round(sem_points / sem_credits, 2) if sem_credits else None,
        "cgpa_after_semester": semester_cgpa,
        "cgpa": round(points / credits, 2) if credits else None,
        "total_credits": credits,
        "standing_by_semester_gpa": standing_label(round(sem_points / sem_credits, 2) if sem_credits else None),
        "note": ("Hesap bizim: SAIS transkriptinin son açıklanan toplamları + bu dönem senaryo harfleri; tekrar "
                 "alınan derste eski not çıkarılır (son not geçerli). ODTÜ harf puanları: AA 4.0, BA 3.5, "
                 "BB 3.0, CB 2.5, CC 2.0, DC 1.5, DD 1.0, FD 0.5, FF/NA 0. Onur listesi dönem ortalamasıyla: "
                 "3.00-3.49 onur, 3.50+ yüksek onur (ek koşullar: tam yük, başarısız ders olmaması; kesin "
                 "karar ÖİDB'nin). Yandal notları bu hesaba girmez. Sayıları aynen aktar."
                 + (" Kalan müfredat eklendi: krediyi SAIS göstermediği derslerde varsayım kullanıldı "
                    "(credits_assumed); staj ve S/U kalemleri dışarıda bırakıldı. Bunu söyle."
                    if remaining else "")),
    }
    if remaining is not None:
        out["remaining"] = remaining
    return out
