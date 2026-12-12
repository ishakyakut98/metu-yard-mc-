"""SAIS connector: ODTÜ öğrenci bilgi sistemi (student.metu.edu.tr) → store.

Giriş her zaman elle yapılır ve araç şifre görmez:

1. `capture_manual` görünür bir Chrome açar, `https://student.metu.edu.tr/portal/` adresine gider.
2. Öğrenci kendi ODTÜ kullanıcı adı/şifresiyle girer ve "Student Information" açılır (portal açılışta
   kendiliğinden açmıyorsa menüden tıklanır).
3. `#container` iframe'inde transkript sekmesi görünür görünmez iframe'in HTML'i alınır, pencere kapanır.
   Hiçbir alana yazılmaz, hiçbir düğmeye basılmaz, form gönderilmez.

Alınan sayfa `~/.odtu-asistan/stars/sais.html`'e (yalnızca kullanıcı okuyabilir) yazılır ve
`apply_sais` ile depoya işlenir. Tarayıcıdan "Farkla kaydet" ile alınmış bir sayfa da
`odtu sais import DOSYA` ile aynı yoldan işlenir.

Kaynak adları: ana program (MAJOR) mevcut servislerin okuduğu `stars` kaynağına, yandal/ÇAP
programları `sais_minor` kaynağına yazılır; böylece ana GPA hesabına yandal notu karışmaz.

Model çağırmaz, bildirim göndermez (mimari §4.2).
"""

from __future__ import annotations

import logging
import os
import time
from collections import Counter
from pathlib import Path
from typing import Any

from odtu_asistan.config import Settings
from odtu_asistan.connectors.base import SyncResult
from odtu_asistan.connectors.browser import launch_chromium
from odtu_asistan.connectors.sais_parse import FinalExam, SaisPage, TranscriptProgram, looks_like_sais, parse_sais
from odtu_asistan.connectors.stars import _Applier, local_iso
from odtu_asistan.connectors.stars_parse import StarsParseError
from odtu_asistan.store.repo import ItemRecord, Store
from odtu_asistan.timeutil import Clock, to_iso, utc_now

log = logging.getLogger(__name__)

SOURCE = "stars"            # ana program: mevcut servisler (gpa, exams, program, brief) bu kaynağı okur
MINOR_SOURCE = "sais_minor"  # yandal / ÇAP transkripti
PORTAL_URL = "https://student.metu.edu.tr/portal/"
CAPTURE_FILE = "sais.html"
LOGIN_TIMEOUT_SECONDS = 300
POLL_SECONDS = 1.0
EXAM_BLOCK_MINUTES = 120    # SAIS bitiş saati vermez; takvim için varsayılan süre
SAIS_APPLIED_AT = "sais_applied_at"          # sais.html en son ne zaman işlendi
SAIS_CAPTURED_AT = "sais_captured_at"        # son elle giriş (sayfa alındı)
STARS_LOGIN_NOTIFIED = "stars_login_notified"  # "giriş gerekli" bildiriminin gönderildiği yerel gün


class CaptureError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def capture_path(settings: Settings) -> Path:
    return settings.stars_dir / CAPTURE_FILE


def save_capture(settings: Settings, html: str) -> Path:
    path = capture_path(settings)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(html)
    os.replace(tmp, path)
    return path


def capture_manual(settings: Settings, *, timeout: float = LOGIN_TIMEOUT_SECONDS) -> str:
    """Görünür Chrome'da SAIS'i açar; kullanıcı girip 'Student Information' görününce iframe HTML'ini döndürür."""
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        try:
            browser = launch_chromium(p, settings.stars.browser_channel or None, headless=False)
        except PlaywrightError as exc:
            raise CaptureError("browser", str(exc).splitlines()[0][:200]) from None
        try:
            page = browser.new_context().new_page()
            page.goto(PORTAL_URL)
            deadline = time.monotonic() + timeout
            while True:
                if page.is_closed():
                    raise CaptureError("cancelled")
                for frame in page.frames:
                    if "Student_Information" not in frame.url and frame is not page.main_frame:
                        continue
                    try:
                        html = frame.content()
                    except PlaywrightError:
                        continue  # o an yükleniyor
                    if looks_like_sais(html):
                        return html
                if time.monotonic() > deadline:
                    raise CaptureError("timeout")
                page.wait_for_timeout(POLL_SECONDS * 1000)
        except PlaywrightError as exc:
            if "closed" in str(exc).lower():
                raise CaptureError("cancelled") from None
            raise CaptureError("browser", str(exc).splitlines()[0][:200]) from None
        finally:
            browser.close()


# -- depoya yazma -------------------------------------------------------------------------------------

class _SaisApplier(_Applier):
    def courses_from(self, page: SaisPage) -> None:
        names: dict[str, str] = {}
        sections: dict[str, str] = {}
        major = page.major
        current = major.semesters[0] if major and major.semesters else None
        if current is not None and all(c.letter is None for c in current.courses):
            for c in current.courses:
                names[c.code] = c.name.title()
        for prog in page.minors:
            if prog.semesters and all(c.letter is None for c in prog.semesters[0].courses):
                for c in prog.semesters[0].courses:
                    names.setdefault(c.code, c.name.title())
        for row in page.schedule or ():
            names.setdefault(row.code, "")
            if row.section:
                sections.setdefault(row.code, row.section)
        for ex in page.exams or ():
            names.setdefault(ex.code, ex.name.title())
        for code in sorted(names):
            label = f"{code} {names[code]}".strip()
            cid = self.store.upsert_course_alias(SOURCE, code, label, code, names[code] or code)
            self.store.set_course_details(cid, name=names[code] or None, section=sections.get(code))
            self.course_ids[code] = cid
        self.counts["courses"] = len(self.course_ids)

    def final_exams(self, exams: tuple[FinalExam, ...]) -> None:
        fresh = {cid for cid in self.course_ids.values() if not self.store.course_has_items(SOURCE, cid)}
        ids = []
        for ex in exams:
            cid = self.course_ids[ex.code]
            ext = f"exam:{ex.code}:final:{ex.session}"
            ids.append(ext)
            start = local_iso(ex.date, ex.start, self.tz)
            hh, mm = map(int, ex.start.split(":"))
            end_min = hh * 60 + mm + EXAM_BLOCK_MINUTES
            end = local_iso(ex.date, f"{min(end_min // 60, 23):02d}:{end_min % 60:02d}", self.tz)
            title = f"{ex.code} Final" + (" (II. oturum)" if ex.session == 2 else "")
            body = ["Tür: Final", "Kaynak: SAIS sınav takvimi (bitiş saati SAIS'te yok; 2 saat varsayıldı)"]
            rec = ItemRecord(source=SOURCE, external_id=ext, kind="exam", title=title, course_id=cid,
                             module="final", due_at=start, ends_at=end, location=ex.rooms,
                             body="\n".join(body), url=PORTAL_URL)
            outcome = self.store.upsert_item(rec, self.now, baseline=self.baseline or cid in fresh)
            self.counts[f"exams_{outcome}"] += 1
        self.counts["exams_removed"] += self.store.mark_removed(SOURCE, self.now, kind="exam", seen=ids)

    def minor_transcripts(self, programs: tuple[TranscriptProgram, ...]) -> None:
        baseline = self.baseline or not self.store.has_letter_grades(MINOR_SOURCE)
        seen = []
        for prog in programs:
            for sem in prog.semesters:
                self.store.upsert_semester(
                    MINOR_SOURCE, self.now, semester=sem.semester, order=sem.order, gpa_text=sem.gpa_text,
                    gpa=sem.gpa, cumgpa_text=sem.cumgpa_text, cumgpa=sem.cumgpa, standing=sem.standing,
                    credits=sem.credits, points=sem.points, total_credits=None, total_points=None,
                    baseline=baseline)
                for c in sem.courses:
                    outcome = self.store.upsert_letter(
                        MINOR_SOURCE, self.now, semester=sem.semester, code=c.code, name=c.name,
                        course_id=self.course_ids.get(c.code), letter=c.letter, credits=c.credits,
                        points=c.points, repeating=prog.program, baseline=baseline)
                    self.counts[f"minor_letters_{outcome}"] += 1
                    seen.append(f"{sem.semester}:{c.code}")
        self.store.mark_letters_removed(MINOR_SOURCE, self.now, seen)

    def apply_page(self, page: SaisPage) -> None:
        self.courses_from(page)
        if page.exams is not None:
            self.final_exams(page.exams)
        if page.schedule is not None:
            self._schedule(list(page.schedule))
        if page.status is not None:
            self._status(page.status)
        major = page.major
        if major is not None:
            self._transcript(list(major.semesters))
            if major.rank is not None:
                self.store.set_academic_profile(SOURCE, rank=major.rank, rank_of=major.rank_of)
        self.minor_transcripts(page.minors)
        if page.curriculum is not None:
            self._curriculum(page.curriculum)
            self.store.mark_page_fetched(SOURCE, "curriculum", self.now)


def apply_sais(store: Store, html: str, tz: str, clock: Clock = utc_now) -> SyncResult:
    """Bir SAIS sayfasını depoya işler. Sayfa SAIS değilse hiçbir şey yazmaz (`parse` hatası)."""
    now = to_iso(clock())
    baseline = not store.has_successful_run(SOURCE)
    run_id = store.start_run(SOURCE, now, baseline=baseline)
    try:
        page = parse_sais(html)
    except StarsParseError as exc:
        log.warning("SAIS ayrıştırılamadı: %s", exc)
        store.finish_run(run_id, to_iso(clock()), ok=False, errors=["parse"], counts={}, requests=0)
        return SyncResult(source=SOURCE, ok=False, baseline=baseline, requests=0, errors=["parse"])
    applier = _SaisApplier(store, now, baseline, tz, PORTAL_URL)
    with store.transaction():
        applier.apply_page(page)
    counts: dict[str, Any] = dict(applier.counts)
    errors = list(page.errors)
    store.finish_run(run_id, to_iso(clock()), ok=not errors, errors=errors, counts=counts, requests=0)
    return SyncResult(source=SOURCE, ok=not errors, baseline=baseline, requests=0, counts=counts, errors=errors)


def count_summary(counts: dict[str, int]) -> Counter[str]:
    return Counter({k: v for k, v in counts.items() if v})
