"""Cevap kontrolü: cevaptaki "ders kodu + dönem" çiftleri tool çıktılarında var mı?

Model zaman zaman veride olmayan bir satır uyduruyor (ör. hiç olmamış bir "2024-2025 Spring HCIV 101 W").
Cevap kullanıcıya gitmeden kod, aynı satırda geçen her ders kodu ile dönem adını eşleştirir ve bu çiftin
tool çıktılarında birlikte geçip geçmediğine bakar (aynı metin değerinde ya da aynı JSON nesnesinde).
Bulunamayan çiftler modele bir kez düzeltme için geri verilir; yine kalırsa cevaba uyarı eklenir.

Kontrol bilerek dar: yalnızca tool çıktısında geçen bir dersin yanlış döneme bağlanması. Yanlış alarm
olursa sonuç bir ek tur ya da bir uyarı satırıdır; cevap engellenmez.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

_CODE_RE = re.compile(r"\b([A-Z]{2,5})[  _-]?(\d{3})\b")
_SEM_RE = re.compile(r"\b(20\d{2})\s*[-–/]\s*(20\d{2})\s+(Fall|Spring|Summer|Güz|Bahar|Yaz)", re.IGNORECASE)
_TERMS = {"fall": "Fall", "güz": "Fall", "spring": "Spring", "bahar": "Spring", "summer": "Summer", "yaz": "Summer"}

Pair = tuple[str, str]


def _codes(text: str) -> set[str]:
    return {f"{a} {b}" for a, b in _CODE_RE.findall(text)}


def _semesters(text: str) -> set[str]:
    return {f"{a}-{b} {_TERMS[t.lower()]}" for a, b, t in _SEM_RE.findall(text)}


def _pairs(text: str) -> set[Pair]:
    return {(c, s) for c in _codes(text) for s in _semesters(text)}


def known_pairs(results: Iterable[Any]) -> set[Pair]:
    """Tool çıktılarında birlikte geçen (ders, dönem) çiftleri."""
    out: set[Pair] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            out.update(_pairs(" | ".join(v for v in node.values() if isinstance(v, str))))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
        elif isinstance(node, str):
            out.update(_pairs(node))

    for r in results:
        walk(r)
    return out


def unsupported_pairs(answer: str, results: list[Any]) -> list[Pair]:
    """Cevapta aynı satırda geçip tool çıktılarında birlikte hiç geçmeyen (ders, dönem) çiftleri.
    Tool çıktısında hiç geçmeyen dersler sayılmaz (konu dışı ya da kullanıcının kendi sorusu)."""
    if not results:
        return []
    known = known_pairs(results)
    courses = {c for c, _ in known}
    bad: list[Pair] = []
    for line in answer.splitlines():
        for pair in sorted(_pairs(line)):
            if pair[0] in courses and pair not in known and pair not in bad:
                bad.append(pair)
    return bad


def correction_note(bad: list[Pair]) -> str:
    items = ", ".join(f"{c} / {s}" for c, s in bad)
    return ("Kontrol: cevabındaki şu ders/dönem eşleşmeleri tool çıktılarında yok: " + items + ". "
            "Uydurulmuş olabilirler. Cevabı yalnızca tool çıktısındaki satırlara göre düzelt; yeni tool "
            "çağırma, düzeltilmiş cevabın tamamını yaz.")


def warning_line(bad: list[Pair]) -> str:
    items = ", ".join(f"{c} ({s})" for c, s in bad)
    return f"\n\n⚠️ Kontrol: şu eşleşmeler verilerde bulunamadı, doğrulamadan güvenme: {items}"
