"""SAIS (student.metu.edu.tr, "Student Information") HTML → kayıtlar. Saf fonksiyonlar: ağ yok, depo yok.

Portal (https://student.metu.edu.tr/portal/) bir Angular kabuğudur; içerik `#container` iframe'ine
`/proxy/Student_Information/main.php` olarak yüklenir. Bu modül o iframe'in HTML'ini okur. Tek sayfada
bütün sekmeler bulunur:

- Öğrenci bilgisi formu: "GPA / CGPA", "Standing", "Education Level / Semester No"
- `#courseSchedule`  saat × gün program tablosu (`wcs-schedule-table`)
- `#studentTranscript`  program başına (MAJOR, MINOR, DOUBLE MAJOR) akordeon: dönem dönem dersler,
  dönem altında "CumGPA / GPA / TOT.CR / TOT.GR / STAN" satırı, varsa bölüm sıralaması cümlesi
- `#curriculum`  dönem kutuları; her satırın id'si "öğrenci|..|dönem|sayısal kod|kategori|KISA KOD"
- `#examdates`  final sınavı tablosu (I. ve II. oturum)

Kişisel alanlar (TC kimlik no, doğum tarihi, adres, telefon, burs) okunmaz.

Ders kodları iki biçimde gelir: transkript ve müfredatta "EE 301", program ve sınav tablosunda
"5670301". Eşleme müfredat id'lerinden ve ders adlarından kurulur (`CodeMap`).

Beklenen yapı bulunamazsa boş liste dönülmez, `StarsParseError` yükseltilir (boş liste "her şey
silindi" diye yorumlanıp kayıtları kaldırırdı).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from bs4 import BeautifulSoup, Tag

from odtu_asistan.connectors.stars_parse import (
    AcademicStatus,
    Curriculum,
    CurriculumItem,
    SemesterRecord,
    SlotRow,
    StarsParseError,
    TranscriptCourse,
)

SEMESTER_RE = re.compile(r"^\s*(\d{4}-\d{4})\s+(Fall|Spring|Summer)\s*$")
_NUM_CODE_RE = re.compile(r"^\d{7}$")
_SHORT_CODE_RE = re.compile(r"^([A-Z]{2,5})\s?(\d{3,4}[A-Z]?)$")
_RANKING_RE = re.compile(r"ranking was\s+(\d+)\s+out of\s+(\d+)", re.I)
_PROGRAM_RE = re.compile(r"UNDERGRADUATE\s+(MAJOR|MINOR|DOUBLE MAJOR)\s+([A-Z]+)", re.I)
_MARKER_RE = re.compile(r"\((NTE|NI|[A-Z]{1,4})\)")
SLOT_MINUTES = 50

# ODTÜ harf notları. Ortalamaya girenler (katsayı) ve girmeyenler (S, U, EX, W, I, NA dışı bilgi).
LETTER_POINTS = {"AA": 4.0, "BA": 3.5, "BB": 3.0, "CB": 2.5, "CC": 2.0, "DC": 1.5, "DD": 1.0,
                 "FD": 0.5, "FF": 0.0, "NA": 0.0}
NON_GPA_LETTERS = {"S", "U", "EX", "W", "I", "NI", "AU"}
PASSING = {"AA", "BA", "BB", "CB", "CC", "DC", "DD", "S", "EX"}


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _text(node: Tag | None) -> str:
    if node is None:
        return ""
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)).strip()


def _number(text: str) -> float | None:
    m = re.search(r"-?\d+(?:[.,]\d+)?", text or "")
    return float(m.group(0).replace(",", ".")) if m else None


def short_code(text: str) -> str | None:
    """'EE301', 'EE 301' → 'EE 301'; sayısal kod ya da başka metin → None."""
    m = _SHORT_CODE_RE.match((text or "").strip().upper())
    return f"{m.group(1)} {m.group(2)}" if m else None


def _norm_name(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (name or "").upper().replace("İ", "I"))


# -- kod eşlemesi ------------------------------------------------------------------------------------

@dataclass
class CodeMap:
    by_number: dict[str, str] = field(default_factory=dict)   # "5670301" → "EE 301"
    by_name: dict[str, str] = field(default_factory=dict)     # "SIGNALSANDSYSTEMSI" → "EE 301"

    def resolve(self, number: str, name: str | None = None) -> str:
        if number in self.by_number:
            return self.by_number[number]
        if name and _norm_name(name) in self.by_name:
            code = self.by_name[_norm_name(name)]
            self.by_number[number] = code
            return code
        return number  # eşlenemedi: sayısal kod olduğu gibi


def build_code_map(soup: BeautifulSoup, transcript: list[TranscriptProgram]) -> CodeMap:
    cmap = CodeMap()
    cur = soup.find(id="curriculum")
    for div in (cur.find_all("div", id=True) if cur else []):
        parts = div["id"].split("|")
        # Yuva: öğrenci|1|1|dönem|sayısal|kategori|KISA ; alınan ders: öğrenci|1|1|sayısal|kat|25|NOT|KISA|0
        for num, short in ((parts[4], parts[6]) if len(parts) == 7 else (None, None),
                           (parts[3], parts[7]) if len(parts) == 9 else (None, None)):
            if num and _NUM_CODE_RE.match(num) and short_code(short or ""):
                cmap.by_number.setdefault(num, short_code(short))
    for prog in transcript:
        for sem in prog.semesters:
            for c in sem.courses:
                cmap.by_name.setdefault(_norm_name(c.name), c.code)
    return cmap


# -- öğrenci bilgisi --------------------------------------------------------------------------------

def _form_fields(soup: BeautifulSoup) -> dict[str, str]:
    """`<label class="control-label">Etiket</label> ... <label class="label-value">Değer</label>` çiftleri."""
    out: dict[str, str] = {}
    for group in soup.find_all("div", class_="form-group"):
        labels = group.find_all("label")
        if len(labels) >= 2 and "label-value" in (labels[-1].get("class") or []):
            out.setdefault(_text(labels[0]), _text(labels[-1]))
    return out


def parse_status(soup: BeautifulSoup) -> AcademicStatus:
    fields = _form_fields(soup)
    if "GPA / CGPA" not in fields:
        raise StarsParseError("sais_status", "'GPA / CGPA' alanı bulunamadı")
    gpa_cgpa = [p.strip() for p in fields["GPA / CGPA"].split("/")]
    cgpa_text = gpa_cgpa[-1] if gpa_cgpa and gpa_cgpa[-1] else None
    level = fields.get("Education Level / Semester No", "")
    year = re.search(r"\((\d)\w*\s+year\)", level)
    sem_no = re.search(r"/\s*(\d+)\s*$", level)
    return AcademicStatus(cgpa_text=cgpa_text, cgpa=_number(cgpa_text) if cgpa_text else None,
                          standing=(fields.get("Standing") or "").title() or None,
                          class_year=year.group(1) if year else None,
                          curriculum_semester=int(sem_no.group(1)) if sem_no else None,
                          registration_semester=int(sem_no.group(1)) if sem_no else None)


# -- transkript -------------------------------------------------------------------------------------

@dataclass(frozen=True)
class TranscriptProgram:
    kind: str                       # MAJOR | MINOR | DOUBLE MAJOR
    program: str                    # EE, AEE
    title: str                      # akordeon başlığı
    semesters: tuple[SemesterRecord, ...]
    rank: int | None = None
    rank_of: int | None = None


def _clean_letter(text: str) -> tuple[str | None, set[str]]:
    markers = set(_MARKER_RE.findall(text or ""))
    letter = _MARKER_RE.sub("", text or "").strip().upper()
    return (letter or None), markers


def _summary(row: Tag) -> dict[str, str] | None:
    vals = {}
    for h5 in row.find_all("h5"):
        t = _text(h5)
        if ":" in t:
            k, v = t.split(":", 1)
            vals[k.strip().upper()] = v.strip()
    return vals if "CUMGPA" in vals else None


def _parse_program_panel(panel: Tag) -> list[SemesterRecord]:
    table = None
    for t in panel.find_all("table"):
        heads = [_text(th) for th in t.find_all("th")]
        if heads[:4] == ["Course Code", "Course Name", "METU Credit", "Grade"]:
            table = t
            break
    if table is None:
        raise StarsParseError("sais_transcript", "transkript tablosu başlığı bulunamadı")
    body = table.find("tbody") or table
    semesters: list[dict] = []
    for tr in body.find_all("tr", recursive=False):
        heading = tr.find("h5", class_="row-title")
        if heading is not None and SEMESTER_RE.match(_text(heading)):
            semesters.append({"semester": _text(heading), "courses": [], "summary": None})
            continue
        if not semesters:
            continue
        summary = _summary(tr)
        if summary is not None:
            semesters[-1]["summary"] = summary
            continue
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 4 or tds[0].get("colspan"):
            continue  # açıklama, intibak kutusu, sıralama cümlesi
        code = short_code(_text(tds[0]))
        if code is None:
            continue
        letter, _markers = _clean_letter(_text(tds[3]))
        credits = _number(_text(tds[2]))
        points = _number(_text(tds[4])) if len(tds) > 4 and letter else None
        semesters[-1]["courses"].append(TranscriptCourse(
            code=code, name=_text(tds[1]), letter=letter, credits=credits, points=points, repeating=None))
    out = []
    n = len(semesters)
    # Kümülatif toplam (CGPA = puan / kredi). ODTÜ'de tekrar alınan dersin son notu geçerli: eski
    # denemenin kredisi ve puanı toplamdan çıkar, yeni denemeye `repeating` = "DÖNEM KOD" yazılır.
    counted: dict[str, tuple[str, float, float]] = {}
    for i, s in enumerate(semesters):
        sm = s["summary"] or {}
        cr, gr = _number(sm.get("TOT.CR", "")), _number(sm.get("TOT.GR", ""))
        courses = []
        for c in s["courses"]:
            if c.letter in LETTER_POINTS and (c.credits or 0) > 0:
                prev = counted.get(c.code)
                points = c.points if c.points is not None else LETTER_POINTS[c.letter] * c.credits
                counted[c.code] = (s["semester"], c.credits, points)
                if prev is not None:
                    c = TranscriptCourse(code=c.code, name=c.name, letter=c.letter, credits=c.credits,
                                         points=c.points, repeating=f"{prev[0]} {c.code}")
            courses.append(c)
        graded = s["summary"] is not None
        out.append(SemesterRecord(
            semester=s["semester"], order=n - 1 - i,  # sayfada eskiden yeniye; 0 = en yeni
            gpa_text=sm.get("GPA"), gpa=_number(sm.get("GPA", "")),
            cumgpa_text=sm.get("CUMGPA"), cumgpa=_number(sm.get("CUMGPA", "")),
            standing=(sm.get("STAN") or "").title() or None, credits=cr, points=gr,
            total_credits=sum(v[1] for v in counted.values()) if graded else None,
            total_points=sum(v[2] for v in counted.values()) if graded else None,
            courses=tuple(courses)))
    return list(reversed(out))  # SAIS sözleşmesi: en yeni dönem önce


def parse_transcript(soup: BeautifulSoup) -> list[TranscriptProgram]:
    root = soup.find(id="studentTranscript")
    if root is None:
        raise StarsParseError("sais_transcript", "'studentTranscript' sekmesi bulunamadı")
    programs = []
    for title_node in root.find_all("h4", class_="panel-title"):
        title = _text(title_node)
        m = _PROGRAM_RE.search(title)
        if m is None:
            continue
        anchor = title_node.find_parent("a")
        target = (anchor.get("href", "").rsplit("#", 1)[-1]) if anchor else ""
        panel = root.find(id=target) if target else None
        if panel is None:
            continue
        semesters = _parse_program_panel(panel)
        rank = _RANKING_RE.search(_text(panel))
        programs.append(TranscriptProgram(kind=m.group(1).upper(), program=m.group(2).upper(), title=title,
                                          semesters=tuple(semesters),
                                          rank=int(rank.group(1)) if rank else None,
                                          rank_of=int(rank.group(2)) if rank else None))
    if not programs:
        raise StarsParseError("sais_transcript", "transkriptte program bulunamadı")
    return programs


# -- program ----------------------------------------------------------------------------------------

def _plus(hhmm: str, minutes: int) -> str:
    t = datetime.strptime(hhmm, "%H:%M") + timedelta(minutes=minutes)
    return t.strftime("%H:%M")


def parse_schedule(soup: BeautifulSoup, cmap: CodeMap) -> list[SlotRow]:
    root = soup.find(id="courseSchedule")
    table = root.find("table", class_="wcs-schedule-table") if root else None
    if table is None:
        raise StarsParseError("sais_schedule", "ders programı tablosu bulunamadı")
    rows: list[SlotRow] = []
    for tr in table.find_all("tr"):
        hour = tr.find("td", class_="hour-label")
        if hour is None:
            continue
        m = re.match(r"(\d{1,2}):(\d{2})", _text(hour))
        if not m:
            continue
        start = f"{int(m.group(1)):02d}:{m.group(2)}"
        cells = [td for td in tr.find_all("td", recursive=False) if "weekday-column" in (td.get("class") or [])]
        for weekday, td in enumerate(cells):
            for box in td.find_all("div", class_="class-box"):
                parts = [p.strip() for p in _text(box).split("-")]
                if not parts or not _NUM_CODE_RE.match(parts[0]):
                    continue
                info = box.find_next_sibling("div", class_="class-info")
                fields = {}
                if info is not None:
                    for label in info.find_all("label"):
                        span = label.find_next_sibling("span")
                        fields[_text(label).rstrip(":")] = _text(span)
                room = (parts[2] if len(parts) > 2 else "") or fields.get("Classroom") or None
                rows.append(SlotRow(code=cmap.resolve(parts[0], fields.get("Course Name")),
                                    section=parts[1] if len(parts) > 1 and parts[1] else None,
                                    weekday=weekday, start=start, end=_plus(start, SLOT_MINUTES),
                                    room=room, kind=None, spare=False))
    return rows


# -- sınavlar ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class FinalExam:
    code: str
    name: str
    session: int          # 1 | 2
    date: str             # YYYY-MM-DD (yerel)
    start: str            # "13:30"
    rooms: str | None


def _iso(dmy: str) -> str | None:
    m = re.match(r"(\d{2})/(\d{2})/(\d{4})", dmy.strip())
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None


def parse_exams(soup: BeautifulSoup, cmap: CodeMap) -> list[FinalExam]:
    root = soup.find(id="examdates")
    if root is None:
        raise StarsParseError("sais_exams", "'examdates' sekmesi bulunamadı")
    table = root.find("table")
    if table is None:
        return []  # bu dönem için sınav tablosu çizilmemiş
    heads = [_text(th) for th in table.find_all("th")]
    if heads[:2] != ["Course Code", "Course Name"]:
        raise StarsParseError("sais_exams", "sınav tablosu başlığı değişmiş")
    out = []
    for tr in (table.find("tbody") or table).find_all("tr"):
        c = [_text(td) for td in tr.find_all("td")]
        if len(c) < 7:
            continue
        code = cmap.resolve(c[0], c[1])
        rooms = c[6] or None
        for session, (d, t) in ((1, (c[2], c[3])), (2, (c[4], c[5]))):
            date = _iso(d)
            tm = re.match(r"(\d{1,2}):(\d{2})", t)
            if date and tm:
                out.append(FinalExam(code=code, name=c[1], session=session, date=date,
                                     start=f"{int(tm.group(1)):02d}:{tm.group(2)}", rooms=rooms))
    return out


# -- müfredat ---------------------------------------------------------------------------------------

def parse_curriculum(soup: BeautifulSoup) -> Curriculum:
    root = soup.find(id="curriculum")
    if root is None:
        raise StarsParseError("sais_curriculum", "'curriculum' sekmesi bulunamadı")
    items: list[CurriculumItem] = []
    for box in root.find_all("div", class_="box-table-curriculum"):
        head = _text(box.find("div", class_="box-table-head-curriculum"))
        m = re.match(r"(\d+)\.\s*SEMESTER", head, re.I)
        if not m:
            continue  # "Not Located Courses"
        sem_no = int(m.group(1))
        groups: list[list[tuple[str, str | None, str | None, str]]] = []
        for row in box.find_all("div", class_="box-row-curriculum"):
            label = row.find("div", class_="box-column-label-curriculum")
            slot = row.find("div", id=lambda v: bool(v) and v.count("|") == 6)
            if label is None or slot is None:
                continue
            parts = slot["id"].split("|")
            taken = slot.find("div", id=lambda v: bool(v) and v.count("|") == 8)
            t_code, grade = None, None
            if taken is not None:
                tp = taken["id"].split("|")
                t_code, grade = short_code(tp[7]), (tp[6] or None)
            # Aynı kutuda kenarlıksız alt satır = seçenekli zorunlu ders (TURK 105 / 201 / 303). Seçmeli
            # yuvaları (id'de sayısal kod yerine "TECHNICAL ELECTIVE-2") her zaman ayrı sayılır.
            numeric = bool(_NUM_CODE_RE.match(parts[4]))
            alt = numeric and "border-top:0px" in (label.get("style") or "").replace(" ", "")
            entry = (parts[6], t_code, grade, "taken" if taken is not None else "not")
            if alt and groups and short_code(groups[-1][0][0]):
                groups[-1].append(entry)
            else:
                groups.append([entry])
        for g in groups:
            chosen = next((e for e in g if e[3] == "taken"), None)
            names = " / ".join(e[0] for e in g)
            slot_code = short_code(g[0][0])
            if chosen is None:
                status, grade, code, taken_instead = "Not taken", None, slot_code, None
            else:
                grade = chosen[2]
                status = "Successful" if grade in PASSING else ("Not graded" if not grade else "Failed")
                code = short_code(chosen[0])
                taken_instead = chosen[1] if chosen[1] and chosen[1] != code else None
                if code is None:  # seçmeli yuvası: alınan dersin kodu
                    taken_instead = chosen[1]
            items.append(CurriculumItem(
                year=(sem_no + 1) // 2, term="Fall Semester" if sem_no % 2 else "Spring Semester",
                code=code, name=names, status=status, grade=grade, credits=None, semester=None,
                taken_instead=taken_instead, earlier_attempts=()))
    if not items:
        raise StarsParseError("sais_curriculum", "müfredat kutuları bulunamadı")
    counts = {"must_remaining": sum(1 for i in items if i.code and i.status == "Not taken"),
              "elective_remaining": sum(1 for i in items if i.code is None and i.status == "Not taken")}
    return Curriculum(program=None, nominal_credit_load=None, min_course_load=None, max_course_load=None,
                      items=tuple(items), counts=counts, elective_sets=())


# -- hepsi ------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class SaisPage:
    status: AcademicStatus | None
    programs: tuple[TranscriptProgram, ...]
    schedule: tuple[SlotRow, ...] | None
    exams: tuple[FinalExam, ...] | None
    curriculum: Curriculum | None
    errors: tuple[str, ...]

    @property
    def major(self) -> TranscriptProgram | None:
        return next((p for p in self.programs if p.kind == "MAJOR"), None)

    @property
    def minors(self) -> tuple[TranscriptProgram, ...]:
        return tuple(p for p in self.programs if p.kind != "MAJOR")


def looks_like_sais(html: str) -> bool:
    return 'id="studentTranscript"' in html or "id='studentTranscript'" in html


def parse_sais(html: str) -> SaisPage:
    """Bütün sekmeleri ayrıştırır. Bir sekme okunamazsa o kısım None olur ve hata listesine girer;
    sayfa hiç SAIS değilse `StarsParseError`."""
    if not looks_like_sais(html):
        raise StarsParseError("sais", "bu bir SAIS 'Student Information' sayfası değil")
    soup = _soup(html)
    errors: list[str] = []

    def attempt(name, fn, *args):
        try:
            return fn(*args)
        except StarsParseError as exc:
            errors.append(f"{name}:{exc}")
            return None

    status = attempt("status", parse_status, soup)
    programs = attempt("transcript", parse_transcript, soup) or []
    cmap = build_code_map(soup, programs)
    schedule = attempt("schedule", parse_schedule, soup, cmap)
    exams = attempt("exams", parse_exams, soup, cmap)
    curriculum = attempt("curriculum", parse_curriculum, soup)
    return SaisPage(status=status, programs=tuple(programs),
                    schedule=tuple(schedule) if schedule is not None else None,
                    exams=tuple(exams) if exams is not None else None, curriculum=curriculum,
                    errors=tuple(errors))
