"""SAIS ↔ Moodle not eşleştirmesi (madde 1): aynı notun iki kaynakta ayrı adla görünmesi.

SAIS kalemi çoğu zaman genel bir adla durur ("Homework (1)", tür QME), açıklama alanında asıl başlık
vardır ("Elevator Pitch"); Moodle'da aynı not "HW1 - Elevator Pitch" adıyladır. Eşleşme tek bir
sinyale değil, birkaçının ağırlıklı toplamına bakar:

- tür ve sıra numarası (HW1 = Homework (1) = Homework 1 = Ödev 1),
- SAIS açıklaması/başlığı ile Moodle başlığının kelime örtüşmesi,
- aynı not aralığı (0–5 ↔ 0–5) ve aynı değer (virgül/nokta normalize).

Skor `SHADOW_MIN` üstündeyse SAIS kalemi gölgelenir (Moodle esas), `SUGGEST_MIN` ile arasında öneri
olarak uyarıyla gösterilir. Eşleşme bire birdir (en yüksek skor önce). Bu modül connector'lar ve
servisler arasında ortaktır; veritabanına dokunmaz, satırları (Mapping) alır.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from odtu_asistan.text import fold

# Skor ağırlıkları ve eşikler (son raporda listelenir).
W_KIND_NUMBER = 0.45      # tür ve numara ikisi de tutuyor
W_KIND_ONLY = 0.25        # tür tutuyor, bir tarafta numara yok
W_TEXT = 0.30             # açıklama/başlık örtüşmesi (örtüşme oranıyla çarpılır)
W_RANGE = 0.10            # aynı not aralığı üst sınırı
W_VALUE = 0.15            # aynı not değeri
W_UNIQUE = 0.15           # derste o türden tek Moodle ve tek SAIS kalemi var
SHADOW_MIN = 0.60
SUGGEST_MIN = 0.40
TEXT_MIN_OVERLAP = 0.5    # bundan az örtüşme metin sinyali sayılmaz

KINDS = (  # sıra önemli: özel olan önce (services/planning.py ile aynı türler)
    ("lab quiz", r"lab\s*quiz"), ("lab exam", r"lab\s*exam"), ("lab project", r"lab\s*project"),
    ("final", r"\bfinal\b"), ("midterm", r"mid\s*-?term|\bvize\b"), ("quiz", r"quiz|\bqme\b"),
    ("homework", r"\bhw\b|hw\s*\d|homework|odev|assignment"), ("participation", r"participation|performance|katilim"),
    ("project", r"project|proje"), ("essay", r"essay"), ("video", r"video"), ("report", r"report|rapor"),
    ("presentation", r"presentation|pitch|sunum"),
)
_NUM_AFTER = re.compile(
    r"(?:lab\s*quiz|quiz|hw|homework|odev|assignment|midterm|lab|project|essay|report|exam)\s*[-#(]?\s*(\d+)\b")
_NUM_END = re.compile(r"\(?(\d+)\)?\s*$")
_STOP = {"the", "and", "for", "of", "to", "a", "an", "ve", "ile", "hw", "homework", "odev", "assignment",
         "upload", "submission", "grade", "quiz", "midterm", "final"}


def kind_of(text: str | None) -> str | None:
    t = fold(text)
    for name, pattern in KINDS:
        if re.search(pattern, t):
            return name
    return None


def norm_kind(title: str | None, item_type: str | None = None) -> str | None:
    """Tür önce başlıktan; başlık bir şey söylemiyorsa kaynağın tür alanından (SAIS "QME" gibi genel
    türler başlığı ezmesin: "Homework (1)" türü QME olsa da ödevdir)."""
    return kind_of(title) or kind_of(item_type)


def number_of(text: str | None) -> int | None:
    t = fold(text)
    m = _NUM_AFTER.search(t) or _NUM_END.search(t)
    return int(m.group(1)) if m else None


def words(text: str | None) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", fold(text)) if w not in _STOP and not w.isdigit()
            and (len(w) > 1)}


def _strip_label(title: str | None) -> str:
    """"HW1 - Elevator Pitch" → "Elevator Pitch"."""
    return re.sub(r"^\s*[A-Za-zÖöÇçŞşİıĞğÜü ]{1,20}?\s*\(?\d+\)?\s*[-–—:.]\s*", "", title or "")


def to_number(text: Any) -> float | None:
    """"4,5" → 4.5, "17,50" → 17.5; sayı değilse None."""
    if text is None:
        return None
    if isinstance(text, int | float):
        return float(text)
    m = re.search(r"-?\d+(?:[.,]\d+)?", str(text))
    return float(m.group(0).replace(",", ".")) if m else None


def parse_range(text: str | None) -> tuple[float | None, float | None]:
    """"0–5", "0-10", "0,00–5,00" → (0.0, 5.0)."""
    m = re.search(r"(-?\d+(?:[.,]\d+)?)\s*[–—-]\s*(-?\d+(?:[.,]\d+)?)", text or "")
    if not m:
        return None, None
    return float(m.group(1).replace(",", ".")), float(m.group(2).replace(",", "."))


def graded(row: Mapping[str, Any]) -> bool:
    return row["grade_raw"] is not None or (row["grade_text"] or "-").strip() not in ("", "-")


@dataclass
class Match:
    stars_id: int
    moodle_id: int
    moodle_title: str | None
    score: float
    reasons: list[str] = field(default_factory=list)

    @property
    def shadow(self) -> bool:
        return self.score >= SHADOW_MIN


def _value(row: Mapping[str, Any]) -> float | None:
    v = row["grade_raw"]
    return float(v) if v is not None else to_number(row["grade_text"])


def score_pair(stars: Mapping[str, Any], moodle: Mapping[str, Any], *, unique_kind: bool = False
               ) -> tuple[float, list[str]]:
    """Bir SAIS ve bir Moodle not kalemi aynı not mu? (skor 0–1, gerekçeler)."""
    sk, mk = norm_kind(stars["title"], stars["item_type"]), norm_kind(moodle["title"], moodle["item_type"])
    sn, mn = number_of(stars["title"]), number_of(moodle["title"])
    reasons: list[str] = []
    score = 0.0
    if sk is not None and mk is not None and sk != mk:
        return 0.0, ["tür farklı"]
    if sn is not None and mn is not None and sn != mn:
        return 0.0, ["numara farklı"]
    if sk is not None and sk == mk:
        if sn is not None and sn == mn:
            score += W_KIND_NUMBER
            reasons.append(f"tür ve numara aynı ({sk} {sn})")
        else:
            score += W_KIND_ONLY
            reasons.append(f"tür aynı ({sk})")
            if unique_kind:
                score += W_UNIQUE
                reasons.append("derste o türden tek kalem")
    target = words(_strip_label(moodle["title"])) or words(moodle["title"])
    best = 0.0
    for text in (stars["feedback"] if "feedback" in stars.keys() else None, _strip_label(stars["title"])):
        w = words(text)
        if w and target:
            best = max(best, len(w & target) / min(len(w), len(target)))
    if best >= TEXT_MIN_OVERLAP:
        score += W_TEXT * best
        reasons.append(f"açıklama/başlık örtüşmesi %{round(best * 100)}")
    _, shi = parse_range(stars["range_text"])
    _, mhi = parse_range(moodle["range_text"])
    if shi is not None and mhi is not None and abs(shi - mhi) < 1e-6:
        score += W_RANGE
        reasons.append(f"aynı aralık (0–{shi:g})")
    sv, mv = _value(stars), _value(moodle)
    if sv is not None and mv is not None and abs(sv - mv) < 1e-6:
        score += W_VALUE
        reasons.append(f"aynı değer ({sv:g})")
    if not any(r.startswith(("tür", "açıklama")) for r in reasons):
        return 0.0, reasons   # yalnızca aralık/değer tutması eşleşme sayılmaz
    return round(min(score, 1.0), 3), reasons


def match_rows(rows: Iterable[Mapping[str, Any]]) -> dict[int, Match]:
    """Bir dersin not satırlarında SAIS → Moodle eşleşmeleri (skor ≥ SUGGEST_MIN), bire bir.

    Satırlarda id, source, title, item_type, grade_raw, grade_text, range_text, (feedback) olmalı.
    Yalnızca notlanmış kalemler eşleşir; ders toplamı/kategori satırları atlanır.
    """
    rows = [r for r in rows if (r["item_type"] or "") not in ("course", "category") and graded(r)]
    stars = [r for r in rows if r["source"] == "stars"]
    moodle = [r for r in rows if r["source"] == "moodle"]
    if not stars or not moodle:
        return {}
    kinds_m: dict[str | None, int] = {}
    kinds_s: dict[str | None, int] = {}
    for r in moodle:
        k = norm_kind(r["title"], r["item_type"])
        kinds_m[k] = kinds_m.get(k, 0) + 1
    for r in stars:
        k = norm_kind(r["title"], r["item_type"])
        kinds_s[k] = kinds_s.get(k, 0) + 1
    cands: list[tuple[float, int, int, Match]] = []
    for s in stars:
        k = norm_kind(s["title"], s["item_type"])
        unique = k is not None and kinds_m.get(k) == 1 and kinds_s.get(k) == 1
        for m in moodle:
            sc, why = score_pair(s, m, unique_kind=unique)
            if sc >= SUGGEST_MIN:
                cands.append((sc, int(s["id"]), int(m["id"]),
                              Match(int(s["id"]), int(m["id"]), m["title"], sc, why)))
    cands.sort(key=lambda c: (-c[0], c[1], c[2]))
    out: dict[int, Match] = {}
    used: set[int] = set()
    for _, sid, mid, match in cands:
        if sid in out or mid in used:
            continue
        out[sid] = match
        used.add(mid)
    return out


def shadowed_ids(rows: Iterable[Mapping[str, Any]]) -> dict[int, Match]:
    """Gölgelenen SAIS kalemleri (skor ≥ SHADOW_MIN)."""
    return {sid: m for sid, m in match_rows(rows).items() if m.shadow}
