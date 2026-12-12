"""Kabuk tamamlama (Tab): komut açıklamaları ve değer önerileri.

Her Tab basışında `odtu` yeniden çalışır; bu yüzden buradaki her şey hızlı
olmalı ve yalnızca lokal depoyu okumalı: ağ yok, Moodle/SAIS'e giriş yok,
şema göçü yok. Depo salt okunur açılır; yoksa ya da okunamazsa öneri boş döner
(zsh o zaman dosya adlarına düşer).

Açıklamaların tek kaynağı:
- üst düzey komutlar → `services.features.COMMANDS` (aynı metin `odtu --help`
  listesinde ve `odtu features`'ta görünür);
- alt komutlar (stars login …) → kendi docstring'lerinin ilk satırı;
- seçenekler → `typer.Option(help=...)` (Click bunları kendisi önerir).
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator
from datetime import datetime
from zoneinfo import ZoneInfo

from typer._click.shell_completion import CompletionItem, add_completion_class
from typer._completion_classes import ZshComplete
from typer.core import TyperGroup

from odtu_asistan.config import load_settings
from odtu_asistan.services.features import COMMANDS
from odtu_asistan.store import read

Item = tuple[str, str]

from odtu_asistan.i18n import WEEKDAYS as _WEEKDAYS

WEEKDAYS_TR = tuple(d.lower() for d in _WEEKDAYS["tr"])   # tamamlama girdileri (Türkçe)
ROLES: tuple[Item, ...] = (("kadro", "hoca ve asistanlar"), ("öğrenci", "öğrenciler"))

# Tab menüsünde açıklama tek satır kalsın: Typer metni Rich ile 80 sütunda kırar,
# zsh de satır sonunu menüye taşır. Kaçışlar (\\:, '') için pay bırakıldı.
HELP_WIDTH = 68


def _first_line(text: str | None) -> str:
    return (text or "").strip().split("\n\n", 1)[0].replace("\n", " ").strip()


def short_description(text: str | None, width: int = HELP_WIDTH) -> str:
    """Boşlukları tekleştirir; uzunsa kelime sınırında keser ve '…' ekler."""
    flat = " ".join((text or "").split())
    if len(flat) <= width:
        return flat
    cut = flat[: width - 1].rsplit(" ", 1)[0].rstrip(" ,;:(")
    return cut + "…"


class BilkentZshComplete(ZshComplete):
    """Typer'ın zsh tamamlaması; açıklamaları tek satıra indirir.

    Typer tek tırnağı '' diye kaçırır ve zsh'te kaybolur ("SAIS'i" → "SAISı");
    açıklamalarda tipografik ’ kullanılır.
    """

    def get_completions(self, args: list[str], incomplete: str) -> list[CompletionItem]:
        items = super().get_completions(args, incomplete)
        for item in items:
            if item.help:
                item.help = short_description(item.help).replace("'", "’")
        return items


HELP_OPTION_TR = "Bu yardımı gösterir."
# Typer'ın kök seçenekleri İngilizce gelir; `odtu --help`te Türkçe görünsünler.
ROOT_OPTIONS_TR = {
    "install_completion": "Tab tamamlamayı bu kabuğa kurar (zsh: ~/.zfunc/_odtu ve ~/.zshrc'ye bir satır). "
                          "Yeni terminalde etkin olur.",
    "show_completion": "Tamamlama betiğini basar; elle kurmak ya da incelemek için.",
}


def _turkish_help_option(cmd) -> None:
    """Komutun --help açıklamasını Türkçeleştirir (Click metni sabit yazılı)."""
    original = cmd.get_help_option

    def get_help_option(ctx):
        opt = original(ctx)
        if opt is not None:
            opt.help = HELP_OPTION_TR
        return opt

    cmd.get_help_option = get_help_option


class DescribedGroup(TyperGroup):
    """Komut listesine (Tab menüsü ve `--help`) kısa açıklama verir.

    Click varsayılanı açıklamayı 45 karakterde '...' ile keser; burada üst düzey
    komutlar COMMANDS'teki metni, alt komutlar docstring'in ilk paragrafını
    kesmeden taşır.
    """

    top_level = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        _turkish_help_option(self)
        for name, cmd in self.commands.items():
            if not isinstance(cmd, DescribedGroup):
                _turkish_help_option(cmd)
            if cmd.short_help:
                continue
            text = COMMANDS.get(name) if self.top_level else None
            cmd.short_help = text or _first_line(cmd.help) or None


class TopLevelGroup(DescribedGroup):
    top_level = True

    def get_params(self, ctx):
        params = super().get_params(ctx)
        for param in params:
            if param.name in ROOT_OPTIONS_TR:
                param.help = ROOT_OPTIONS_TR[param.name]
        return params

    def _main_shell_completion(self, ctx_args, prog_name, complete_var=None) -> None:
        # Typer kabuk sınıflarını her uygulama kuruluşunda yeniden kaydeder;
        # zsh sınıfımızı tam tamamlama anında, onun üstüne koyuyoruz.
        add_completion_class(BilkentZshComplete, ZshComplete.name)
        super()._main_shell_completion(ctx_args, prog_name, complete_var)


# -- lokal depo (salt okunur) ---------------------------------------------------

@contextlib.contextmanager
def _readonly_conn() -> Iterator[sqlite3.Connection | None]:
    """Depoyu salt okunur açar; dosya yoksa ya da açılamazsa None verir."""
    conn = None
    try:
        path = load_settings().db_path
        if path.exists():
            conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=0.2)
            conn.row_factory = sqlite3.Row
    except (OSError, sqlite3.Error, ValueError):
        conn = None
    try:
        yield conn
    finally:
        if conn is not None:
            conn.close()


def _match_case(value: str, incomplete: str) -> str:
    """Kullanıcı küçük harfle yazıyorsa öneriyi de küçük ver (zsh önek eşleşmesi büyük/küçük duyarlı)."""
    return value.lower() if incomplete and incomplete == incomplete.lower() else value


# -- tamamlayıcılar ----------------------------------------------------------------

def complete_course(incomplete: str) -> list[Item]:
    """Ders kodları (boşluksuz: CTIS365) ve ad açıklaması. resolve_course ikisini de kabul eder."""
    q = read._norm(incomplete)
    items: list[Item] = []
    with _readonly_conn() as conn:
        if conn is None:
            return []
        try:
            courses = read.all_courses(conn)
        except sqlite3.Error:
            return []
    for c in courses:
        value = (c.code or c.name).replace(" ", "")
        if read._norm(value).startswith(q) or (q and q in read._norm(c.name)):
            items.append((_match_case(value, incomplete), c.name if c.code else ""))
    return items


def complete_semester(incomplete: str) -> list[Item]:
    """Transkriptteki dönemler, en yeni önce; açıklama dönem GPA'sı."""
    with _readonly_conn() as conn:
        if conn is None:
            return []
        try:
            rows = read.semesters(conn)
        except sqlite3.Error:
            return []
    q = incomplete.casefold()
    items: list[Item] = []
    for r in rows:
        sem = r["semester"]
        if not sem.casefold().startswith(q):
            continue
        gpa = r["gpa_text"] or (f"{r['gpa']:.2f}" if r["gpa"] is not None else None)
        items.append((sem, f"dönem GPA {gpa}" if gpa else ""))
    return items


def complete_day(incomplete: str) -> list[Item]:
    """bugün, yarın ve gün adları; açıklama o günkü ders saati sayısı (programdan)."""
    try:
        settings = load_settings()
        today = datetime.now(ZoneInfo(settings.timezone)).weekday()
    except Exception:  # noqa: BLE001 — tamamlama asla patlamamalı
        today = datetime.now().weekday()
    counts: dict[int, int] = {}
    with _readonly_conn() as conn:
        if conn is not None:
            try:
                for r in conn.execute("SELECT weekday, COUNT(*) AS n FROM schedule WHERE spare = 0 GROUP BY weekday"):
                    counts[int(r["weekday"])] = int(r["n"])
            except sqlite3.Error:
                counts = {}

    def describe(day: int, prefix: str = "") -> str:
        n = counts.get(day)
        tail = f"{n} ders saati" if n else ("ders yok" if counts else "")
        return " · ".join(p for p in (prefix, tail) if p)

    options: list[Item] = [
        ("bugün", describe(today, WEEKDAYS_TR[today].capitalize())),
        ("yarın", describe((today + 1) % 7, WEEKDAYS_TR[(today + 1) % 7].capitalize())),
        *[(name, describe(i)) for i, name in enumerate(WEEKDAYS_TR)],
    ]
    q = incomplete.casefold()
    return [(v, h) for v, h in options if v.startswith(q)]


def complete_role(incomplete: str) -> list[Item]:
    return [(v, h) for v, h in ROLES if v.startswith(incomplete.casefold())]


def complete_provider(incomplete: str) -> list[Item]:
    from odtu_asistan.harness.providers import PROVIDERS

    return [(name, p.label) for name, p in PROVIDERS.items() if name.startswith(incomplete.casefold())]

