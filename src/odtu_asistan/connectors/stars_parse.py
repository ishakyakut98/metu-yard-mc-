"""SAIS HTML → kayıtlar. Saf fonksiyonlar: ağ yok, depo yok.

Yapı, Kemal'in hesabıyla 2026-11-11'de kaydedilen gerçek sayfalardan çıkarıldı
(`odtu doctor --stars --save-raw`); testler temizlenmiş kopyalarla
(`tests/fixtures/stars/*.html`) çalışır. Beklenen yapı bulunamazsa sessizce boş
liste dönülmez, `StarsParseError` yükseltilir: boş liste "her şey silindi" diye
yorumlanıp kayıtları kaldırırdı.

Sayfa → içerik:
- /srs-v2/exams/finals          sınav tablosu: ders-şube, tür, ad, tarih + ayrılan blok, oturum, derslik
- /srs/ajax/exam/index.php      sınav kartları: gerçek başlangıç saati, derslik notu, dersin tam adı
- /srs/ajax/gradeAndAttend/grade.php   ders başına not kayıtları (+ öğrencinin ders listesi)
- /srs/ajax/gradeAndAttend/attend.php  ders başına devam kayıtları ve SAIS'in devam oranı
- /srs-v2/schedule/index/weekly        saat × gün program tablosu
- /srs/ajax/userInfo.php, transcript.php       akademik durum, dönem dönem dersler
- sayfa haritasındaki sayfalar (aşağıda, "sayfa haritası" bölümü): dönemin dersleri, geçmiş dönem,
  müfredat, alınan dersler, günlük program, çekilme hakları, Moodle eşlemesi, bilgi kartı, syllabus
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from bs4 import BeautifulSoup, Tag

COURSE_RE = re.compile(r"\b([A-Z]{2,5})\s*(\d{3})\b")
SECTION_RE = re.compile(r"\b([A-Z]{2,5})\s*(\d{3})\s*-\s*(\d{1,3})\b")
HEADING_RE = re.compile(
    r"^(?:Grade Records|Attendance Records|No assessment grades found|No attendance data found)"
    r"\s+for\s+([A-Z]{2,5})\s*(\d{3})\s*(.*)$")
DATE_DOT_RE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")
DATE_SLASH_RE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
TIME_RE = re.compile(r"(\d{1,2}):(\d{2})")
BLOCK_RE = re.compile(r"(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})")
FRACTION_RE = re.compile(r"^\s*([^/]*?)\s*/\s*([\d.,]+)\s*$")
RATIO_RE = re.compile(r"Attendance Ratio:\s*([\d.,]+)\s*%")

FINALS_HEADER = ["#", "Course", "Type", "Name", "Date/Time", "Session Type", "Classrooms", "Operations"]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


class StarsParseError(Exception):
    def __init__(self, page: str, detail: str) -> None:
        super().__init__(f"{page}: {detail}")
        self.page = page
        self.detail = detail


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def _text(node: Tag | None) -> str:
    if node is None:
        return ""
    return " ".join(node.get_text(" ").replace("\xa0", " ").split())


def course_code(text: str) -> str | None:
    m = COURSE_RE.search(text.replace("\xa0", " "))
    return f"{m.group(1)} {m.group(2)}" if m else None


def _iso_date(text: str, pattern: re.Pattern[str] = DATE_DOT_RE) -> str | None:
    m = pattern.search(text)
    if not m:
        return None
    d, mo, y = (int(g) for g in m.groups())
    return f"{y:04d}-{mo:02d}-{d:02d}"


def _hhmm(text: str) -> str | None:
    m = TIME_RE.search(text)
    return f"{int(m.group(1)):02d}:{m.group(2)}" if m else None


def _number(text: str) -> float | None:
    try:
        return float(text.strip().replace(",", "."))
    except ValueError:
        return None


# -- dersler ---------------------------------------------------------------------------

@dataclass(frozen=True)
class StarsCourse:
    code: str          # "CTIS 365"
    name: str          # "Applied Data Analysis"


def courses_from_headings(html: str) -> list[StarsCourse]:
    """Not ve devam sayfalarındaki h4 başlıkları: öğrencinin bu dönemki tüm dersleri."""
    out: dict[str, StarsCourse] = {}
    for h4 in _soup(html).find_all("h4"):
        m = HEADING_RE.match(_text(h4))
        if m:
            code = f"{m.group(1)} {m.group(2)}"
            out.setdefault(code, StarsCourse(code=code, name=m.group(3).strip()))
    return list(out.values())


# -- sınavlar -----------------------------------------------------------------------------

@dataclass(frozen=True)
class ExamRow:
    code: str
    section: str | None
    type: str            # Quiz, Midterm, Final, Other
    name: str
    date: str            # yerel YYYY-MM-DD
    block_start: str     # "17:30"
    block_end: str       # "19:30"
    session: str | None  # Face-to-face
    rooms: str | None


def parse_finals(html: str) -> list[ExamRow]:
    soup = _soup(html)
    table = None
    for t in soup.find_all("table"):
        first = t.find("tr")
        if first and [_text(c) for c in first.find_all(["th", "td"])] == FINALS_HEADER:
            table = t
            break
    if table is None:
        if "Exams/Activities" in _text(soup.find("h3")) and not soup.find("table"):
            return []  # sınav yok: tablo hiç çizilmemiş
        raise StarsParseError("exams_finals", "sınav tablosu başlığı bulunamadı ya da değişmiş")

    rows = []
    for tr in table.find_all("tr")[1:]:
        cells = [_text(c) for c in tr.find_all(["th", "td"], recursive=False)]
        if len(cells) < 7:
            raise StarsParseError("exams_finals", f"satırda {len(cells)} hücre var, 8 bekleniyordu")
        sec = SECTION_RE.search(cells[1])
        code = course_code(cells[1])
        date = _iso_date(cells[4])
        block = BLOCK_RE.search(cells[4])
        if not code or not date or not block:
            raise StarsParseError("exams_finals", "ders kodu, tarih ya da saat okunamadı")
        rows.append(ExamRow(code=code, section=sec.group(3) if sec else None, type=cells[2], name=cells[3],
                            date=date, block_start=_hhmm(block.group(1)) or block.group(1),
                            block_end=_hhmm(block.group(2)) or block.group(2),
                            session=cells[5] or None, rooms=cells[6] or None))
    return rows


@dataclass(frozen=True)
class ExamCard:
    code: str
    course_name: str
    name: str
    date: str
    start: str | None
    block: tuple[str, str] | None
    rooms_note: str | None
    past: bool


def parse_exam_cards(html: str) -> list[ExamCard]:
    soup = _soup(html)
    cards = []
    for div in soup.find_all("div", class_="corner"):
        h2, h3 = div.find("h2"), div.find("h3")
        if h2 is None or h3 is None or h2.find_parent("table") is not None:
            continue
        heading = _text(h2)
        code = course_code(heading)
        fields: dict[str, Tag] = {}
        for tr in div.find_all("tr"):
            tds = tr.find_all("td", recursive=False)
            if len(tds) == 2:
                fields[_text(tds[0])] = tds[1]
        date = _iso_date(_text(fields.get("Date")))
        if not code or not date:
            raise StarsParseError("exams", "kartta ders kodu ya da tarih yok")
        block = BLOCK_RE.search(_text(fields.get("Reserved Time Block")))
        rooms_td = fields.get("Classroom(s)")
        note = None
        if rooms_td is not None:
            hidden = rooms_td.find("div")
            if hidden is not None:
                hidden.extract()
            note = _text(rooms_td) or None
        cards.append(ExamCard(
            code=code, course_name=COURSE_RE.sub("", heading, count=1).strip(), name=_text(h3), date=date,
            start=_hhmm(_text(fields.get("Starting Time"))),
            block=(_hhmm(block.group(1)) or "", _hhmm(block.group(2)) or "") if block else None,
            rooms_note=note, past="old" in (div.get("class") or [])))
    if not cards and soup.find("table", class_="examTable") is not None:
        raise StarsParseError("exams", "sınav kartları okunamadı")
    return cards


# -- notlar --------------------------------------------------------------------------------

@dataclass(frozen=True)
class GradeRow:
    code: str
    category: str | None   # ayırıcı satır ("QME")
    title: str
    type: str | None
    date: str | None       # yerel YYYY-MM-DD
    grade_text: str        # "34,5"
    grade_raw: float | None
    max_text: str | None   # "100"
    comment: str | None


@dataclass
class GradesPage:
    courses: list[StarsCourse] = field(default_factory=list)
    rows: list[GradeRow] = field(default_factory=list)


def parse_grades(html: str) -> GradesPage:
    soup = _soup(html)
    page = GradesPage(courses=courses_from_headings(html))
    if not page.courses:
        raise StarsParseError("grades", "ders başlıkları bulunamadı")
    for div in soup.find_all("div", class_="gradeDiv"):
        code = course_code(_text(div.find("h4")))
        table = div.find("table")
        if code is None or table is None:
            raise StarsParseError("grades", "not bloğunda ders ya da tablo yok")
        header = [_text(th) for th in table.find("tr").find_all("th")]
        if header[:4] != ["Title", "Type", "Date", "Grade"]:
            raise StarsParseError("grades", f"not tablosu başlığı değişmiş: {header}")
        category = None
        for tr in table.find_all("tr")[1:]:
            tds = tr.find_all("td", recursive=False)
            if len(tds) == 1 and "sep" in (tds[0].get("class") or []):
                category = _text(tds[0]) or None
                continue
            if len(tds) < 4:
                continue
            raw = _text(tds[3])
            frac = FRACTION_RE.match(raw)
            value = frac.group(1) if frac else raw
            page.rows.append(GradeRow(
                code=code, category=category, title=_text(tds[0]), type=_text(tds[1]) or None,
                date=_iso_date(_text(tds[2]), DATE_SLASH_RE) or _iso_date(_text(tds[2])),
                grade_text=value, grade_raw=_number(value), max_text=frac.group(2) if frac else None,
                comment=(_text(tds[4]) if len(tds) > 4 else "") or None))
    return page


# -- devam -----------------------------------------------------------------------------------

@dataclass(frozen=True)
class AttendanceRow:
    code: str
    title: str
    date: str
    attended: float | None
    hours: float | None


@dataclass
class AttendancePage:
    courses: list[StarsCourse] = field(default_factory=list)
    rows: list[AttendanceRow] = field(default_factory=list)
    ratios: dict[str, tuple[str, float | None]] = field(default_factory=dict)  # kod → ("57.14%", 57.14)
    with_data: set[str] = field(default_factory=set)


def parse_attendance(html: str) -> AttendancePage:
    soup = _soup(html)
    page = AttendancePage(courses=courses_from_headings(html))
    if not page.courses:
        raise StarsParseError("attendance", "ders başlıkları bulunamadı")
    for div in soup.find_all("div", class_="attendDiv"):
        code = course_code(_text(div.find("h4")))
        table = div.find("table")
        if code is None or table is None:
            raise StarsParseError("attendance", "devam bloğunda ders ya da tablo yok")
        header = [_text(th) for th in table.find("tr").find_all("th")]
        if header[:3] != ["Title", "Date", "Attendance"]:
            raise StarsParseError("attendance", f"devam tablosu başlığı değişmiş: {header}")
        page.with_data.add(code)
        for tr in table.find_all("tr")[1:]:
            tds = tr.find_all("td", recursive=False)
            if len(tds) < 3:
                continue
            date = _iso_date(_text(tds[1]))
            if date is None:
                raise StarsParseError("attendance", "tarih okunamadı")
            frac = FRACTION_RE.match(_text(tds[2]))
            page.rows.append(AttendanceRow(
                code=code, title=_text(tds[0]), date=date,
                attended=_number(frac.group(1)) if frac else None,
                hours=_number(frac.group(2)) if frac else None))
        m = RATIO_RE.search(_text(div))
        if m:
            page.ratios[code] = (f"{m.group(1)}%", _number(m.group(1)))
    return page


# -- haftalık program ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SlotRow:
    code: str
    section: str | None
    weekday: int
    start: str
    end: str
    room: str | None
    kind: str | None
    spare: bool


def parse_schedule(html: str) -> list[SlotRow]:
    soup = _soup(html)
    table = None
    for t in soup.find_all("table"):
        first = t.find("tr")
        if first and [_text(c) for c in first.find_all("td", recursive=False)][1:] == WEEKDAYS:
            table = t
            break
    if table is None:
        raise StarsParseError("schedule_weekly", "program tablosu (Hours, Monday … Sunday) bulunamadı")
    slots = []
    for tr in table.find_all("tr", recursive=False)[1:]:
        tds = tr.find_all("td", recursive=False)
        if len(tds) != 8:
            raise StarsParseError("schedule_weekly", f"satırda {len(tds)} hücre var, 8 bekleniyordu")
        block = BLOCK_RE.search(_text(tds[0]))
        if not block:
            raise StarsParseError("schedule_weekly", "saat dilimi okunamadı")
        start, end = _hhmm(block.group(1)) or "", _hhmm(block.group(2)) or ""
        for weekday, td in enumerate(tds[1:]):
            slots.extend(_cell_slots(td, weekday, start, end, "schedule_weekly"))
    return slots


def _cell_slots(td: Tag, weekday: int, start: str, end: str, page: str) -> list[SlotRow]:
    """Program hücresi: her `div` bir ders ("CTIS 365 - 001<br>C-CTISL7<br>Face-to-face Lab/Studio")."""
    out = []
    for div in td.find_all("div", recursive=False):
        parts = [p.replace("\xa0", " ").strip() for p in div.stripped_strings]
        if not parts:
            continue
        sec = SECTION_RE.search(parts[0])
        code = course_code(parts[0])
        if code is None:
            raise StarsParseError(page, "hücrede ders kodu yok")
        spare = any(p.lower() == "(spare hour)" for p in parts)
        rest = [p for p in parts[1:] if p.lower() != "(spare hour)"]
        out.append(SlotRow(code=code, section=sec.group(3) if sec else None, weekday=weekday,
                           start=start, end=end, room=rest[0] if rest else None,
                           kind=rest[1] if len(rest) > 1 else None, spare=spare))
    return out


# -- akademik durum (GPA/CGPA) ---------------------------------------------------------------
# /srs/ajax/userInfo.php: SAIS'in sol panosu ("Academic Status"): CGPA, Standing, Class, dönemler.
# Aynı panoda telefon ve e-posta da var; onlar okunmaz.
# /srs/ajax/transcript.php: dönem dönem dersler (harf notu, kredi, puan), GPA, CUMGPA, Standing.

SEMESTER_RE = re.compile(r"^\d{4}-\d{4}\s+(Fall|Spring|Summer)$")
TRANSCRIPT_HEADER = ["Course Code", "Course Name", "Grade", "Credits", "Grade Points", "Repeating"]
_CURRICULUM_RE = re.compile(r"Curriculum Semester\s*:\s*(\d+)")
_REGISTRATION_RE = re.compile(r"Registration Semester\s*:\s*(\d+)")


@dataclass(frozen=True)
class AcademicStatus:
    cgpa_text: str | None
    cgpa: float | None
    standing: str | None
    class_year: str | None
    curriculum_semester: int | None
    registration_semester: int | None


def parse_user_info(html: str) -> AcademicStatus:
    soup = _soup(html)
    box = None
    for fs in soup.find_all("fieldset"):
        if _text(fs.find("legend")) == "Academic Status":
            box = fs
            break
    if box is None:
        raise StarsParseError("user_info", "'Academic Status' bölümü bulunamadı")
    fields: dict[str, str] = {}
    for tr in box.find_all("tr"):
        tds = tr.find_all("td", recursive=False)
        if len(tds) == 2:
            fields[_text(tds[0])] = _text(tds[1])
    if "CGPA" not in fields:
        raise StarsParseError("user_info", "CGPA satırı yok")
    text = _text(box)
    cur, reg = _CURRICULUM_RE.search(text), _REGISTRATION_RE.search(text)
    cgpa = fields["CGPA"] or None
    return AcademicStatus(cgpa_text=cgpa, cgpa=_number(cgpa) if cgpa else None,
                          standing=fields.get("Standing") or None, class_year=fields.get("Class") or None,
                          curriculum_semester=int(cur.group(1)) if cur else None,
                          registration_semester=int(reg.group(1)) if reg else None)


@dataclass(frozen=True)
class TranscriptCourse:
    code: str
    name: str
    letter: str | None      # "B-", "W", "FZ"; dönem sürüyorsa None
    credits: float | None
    points: float | None
    repeating: str | None   # "2025-2026 Summer HCIV 101": tekrar ettiği dönem ve ders


@dataclass(frozen=True)
class SemesterRecord:
    semester: str            # "2025-2026 Spring"
    order: int               # sayfadaki sıra; 0 = en yeni
    gpa_text: str | None
    gpa: float | None
    cumgpa_text: str | None
    cumgpa: float | None
    standing: str | None
    credits: float | None    # dönem kredisi
    points: float | None     # dönem puanı
    total_credits: float | None
    total_points: float | None
    courses: tuple[TranscriptCourse, ...]


def _blank(text: str) -> str | None:
    return None if text.strip() in ("", "-", "--") else text.strip()


def parse_transcript(html: str) -> list[SemesterRecord]:
    soup = _soup(html)
    out: list[SemesterRecord] = []
    for h3 in soup.find_all("h3"):
        semester = _text(h3)
        if not SEMESTER_RE.match(semester):
            continue  # İngilizce hazırlık tabloları: GPA'sız, atlanır
        table = h3.find_parent("table")
        rows = table.find_all("tr", recursive=False)
        header = next(([_text(th) for th in tr.find_all("th", recursive=False)] for tr in rows
                       if tr.find("th", recursive=False)), [])
        if header != TRANSCRIPT_HEADER:
            raise StarsParseError("transcript", f"{semester}: ders tablosu başlığı değişmiş: {header}")
        courses = []
        summary: dict[str, str] = {}
        totals: list[str] = []
        for tr in rows:
            tds = tr.find_all("td", recursive=False)
            if len(tds) == 6 and COURSE_RE.match(_text(tds[0])):
                code = course_code(_text(tds[0])) or _text(tds[0])
                courses.append(TranscriptCourse(
                    code=code, name=_text(tds[1]), letter=_blank(_text(tds[2])),
                    credits=_number(_text(tds[3])) if _blank(_text(tds[3])) else None,
                    points=_number(_text(tds[4])) if _blank(_text(tds[4])) else None,
                    repeating=_blank(_text(tds[5]))))
                continue
            for inner in tr.find_all("table"):
                for itr in inner.find_all("tr"):
                    cells = [_text(c) for c in itr.find_all("td", recursive=False)]
                    if len(cells) == 2 and cells[0].upper() in ("GPA", "CUMGPA", "STANDING"):
                        summary[cells[0].upper()] = cells[1]
                    elif len(cells) == 2 and inner.get("style") and "width:100%" in inner.get("style", ""):
                        totals.extend(cells)
        if "GPA" not in summary or "CUMGPA" not in summary:
            raise StarsParseError("transcript", f"{semester}: GPA/CUMGPA özeti bulunamadı")
        nums = [_number(t) if _blank(t) else None for t in totals] + [None] * 6
        gpa, cum = _blank(summary["GPA"]), _blank(summary["CUMGPA"])
        out.append(SemesterRecord(
            semester=semester, order=len(out), gpa_text=gpa, gpa=_number(gpa) if gpa else None,
            cumgpa_text=cum, cumgpa=_number(cum) if cum else None,
            standing=_blank(summary.get("STANDING", "")),
            credits=nums[0], points=nums[1], total_credits=nums[4], total_points=nums[5],
            courses=tuple(courses)))
    if not out:
        raise StarsParseError("transcript", "hiç dönem tablosu bulunamadı")
    return out


# == sayfa haritası ==============================================================================
# docs/SAIS Sayfa Haritası - Agent Prompt.md; yapı 2026-11-11'de kaydedilen gerçek sayfalardan.

_TERMS = {"Fall": "1", "Spring": "2", "Summer": "3"}
_TERM_NAMES = {v: k for k, v in _TERMS.items()}
_SEMESTER_ANY_RE = re.compile(r"(\d{4})\s*-\s*(\d{4})\s+(Fall|Spring|Summer)")
_SEMESTER_CODE_RE = re.compile(r"[?&]semester=(\d{4}[123])\b")
_COURSE_SECTION_RE = re.compile(r"^([A-Z]{2,5})\s*(\d{3}[A-Z]?)\s*-\s*(\d{1,3})$")


def semester_code(name: str) -> str | None:
    """"2026-2027 Fall" → "20261" (SAIS'in dönem kodu: başlangıç yılı + 1/2/3)."""
    m = _SEMESTER_ANY_RE.search(name.replace("\xa0", " "))
    return f"{m.group(1)}{_TERMS[m.group(3)]}" if m else None


def semester_name(code: str) -> str | None:
    """"20253" → "2025-2026 Summer"."""
    if not re.fullmatch(r"\d{4}[123]", code):
        return None
    year = int(code[:4])
    return f"{year}-{year + 1} {_TERM_NAMES[code[4]]}"


def _semester(text: str) -> str | None:
    m = _SEMESTER_ANY_RE.search(text.replace("\xa0", " "))
    return f"{m.group(1)}-{m.group(2)} {m.group(3)}" if m else None


def _int(text: str) -> int | None:
    m = re.search(r"-?\d+", text)
    return int(m.group(0)) if m else None


def _num_or_none(text: str) -> float | None:
    return _number(text) if _blank(text) else None


def _cells(tr: Tag) -> list[str]:
    return [_text(c) for c in tr.find_all(["td", "th"], recursive=False)]


def _table_with_caption(soup: BeautifulSoup, caption: str) -> Tag | None:
    for cap in soup.find_all("caption"):
        if _text(cap).startswith(caption):
            return cap.find_parent("table")
    return None


# -- dönemin dersleri (courses.php, semester.info.php) -------------------------------------------

@dataclass(frozen=True)
class CourseOffering:
    code: str                    # "CTIS 365"
    section: int                 # 1
    name: str
    instructors: tuple[str, ...]
    credits: float | None        # Bilkent kredisi
    ects: float | None
    course_type: str | None      # Mandatory, General Elective, ...
    withdrawn: bool
    syllabus_path: str | None    # "/syllabus/view/CTIS/365/20261?section=1"


@dataclass(frozen=True)
class SemesterCourses:
    semester: str                # "2026-2027 Fall"
    semester_code: str           # "20261"
    courses: tuple[CourseOffering, ...]


def parse_semester_courses(html: str, page: str = "courses") -> SemesterCourses:
    """`ajax/courses.php` (bu dönem) ve `ajax/semester.info.php?semester=…` (geçmiş dönem)."""
    soup = _soup(html)
    table = soup.find("table", class_="grpTable")
    caption = _text(table.find("caption")) if table is not None else ""
    semester = _semester(caption)
    if table is None or not caption.startswith("Courses Taken") or semester is None:
        raise StarsParseError(page, "'Courses Taken <dönem> Semester' tablosu bulunamadı")
    body = table.find("tbody") or table
    courses = []
    for tr in body.find_all("tr", recursive=False):
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 8:
            continue
        m = _COURSE_SECTION_RE.match(_text(tds[0]))
        if not m:
            raise StarsParseError(page, f"ders-şube okunamadı: {_text(tds[0])!r}")
        syllabus = tr.find("a", href=re.compile(r"^/syllabus/view/"))
        instructors = tuple(n.strip() for n in tds[2].get_text().replace("\xa0", " ").split(",") if n.strip())
        style = (tds[0].get("style") or "").replace(" ", "")
        courses.append(CourseOffering(
            code=f"{m.group(1)} {m.group(2)}", section=int(m.group(3)), name=_text(tds[1]),
            instructors=instructors, credits=_num_or_none(_text(tds[3])), ects=_num_or_none(_text(tds[4])),
            course_type=_text(tds[5]) or None,
            withdrawn="line-through" in style or _text(tds[7]) == "Withdrawn",
            syllabus_path=syllabus["href"] if syllabus else None))
    return SemesterCourses(semester=semester, semester_code=semester_code(semester) or "", courses=tuple(courses))


# -- müfredat (curriculum.php) ---------------------------------------------------------------------

CURRICULUM_HEADER = ["Course Code", "Course Name", "Status", "Grade", "Credits", "Semester",
                     "Course Taken Instead of Course in the Curriculum"]


@dataclass(frozen=True)
class CurriculumAttempt:
    grade: str | None
    credits: float | None
    semester: str | None


@dataclass(frozen=True)
class CurriculumItem:
    year: int | None
    term: str                         # "Fall Semester"
    code: str | None                  # seçmeli satırında None
    name: str                         # ders adı ya da "Mathematics Elective"
    status: str                       # Successful, Not graded, Not taken
    grade: str | None
    credits: float | None
    semester: str | None              # alındığı dönem
    taken_instead: str | None         # seçmeliyi karşılayan ders: "MATH 101 Calculus I"
    earlier_attempts: tuple[CurriculumAttempt, ...]

    @property
    def is_elective(self) -> bool:
        return self.code is None


@dataclass(frozen=True)
class ElectiveSet:
    name: str                         # "Mathematics Elective"
    required: int | None              # kaç ders
    set_code: str | None              # "CTIS_F_MATH"


@dataclass(frozen=True)
class Curriculum:
    program: str | None
    nominal_credit_load: int | None
    min_course_load: int | None
    max_course_load: int | None
    items: tuple[CurriculumItem, ...]
    counts: dict[str, int]            # "Summary of Course Counts": etiket → sayı
    elective_sets: tuple[ElectiveSet, ...]


def parse_curriculum(html: str) -> Curriculum:
    soup = _soup(html)
    # Üst bilgi satırları bozuk HTML'dedir (`</tr> <td>…</td>`: `<tr>` açılmamış); metinden okunur.
    head = _text(soup)
    nominal = re.search(r"Nominal Credit Load\s*:\s*(\d+)", head)
    loads = re.search(r"Min-Max Course Load\s*:\s*(\d+)\s*-\s*(\d+)", head)

    items: list[CurriculumItem] = []
    for table in soup.find_all("table", class_="printMod"):
        cap = table.find("caption")
        rows = table.find_all("tr")
        if cap is None or not rows or _cells(rows[0]) != CURRICULUM_HEADER:
            continue
        year_h = table.find_previous("h2")
        year = _int(_text(year_h)) if year_h is not None and _text(year_h).startswith("Year") else None
        term = _text(cap)
        for tr in rows[1:]:
            c = _cells(tr)
            if len(c) != 7:
                raise StarsParseError("curriculum", f"{term}: satırda {len(c)} hücre var, 7 bekleniyordu")
            code, name, status = _blank(c[0]), _blank(c[1]), _blank(c[2])
            attempt = CurriculumAttempt(grade=_blank(c[3]), credits=_num_or_none(c[4]), semester=_blank(c[5]))
            if code is None and name is None and status is None:
                if not items:
                    raise StarsParseError("curriculum", "devam satırından önce ders yok")
                prev = items[-1]
                items[-1] = replace(prev, earlier_attempts=prev.earlier_attempts + (attempt,))
                continue
            if name is None or status is None:
                raise StarsParseError("curriculum", f"{term}: ders adı ya da durum yok")
            items.append(CurriculumItem(
                year=year, term=term, code=course_code(code) if code else None, name=name, status=status,
                grade=attempt.grade, credits=attempt.credits, semester=attempt.semester,
                taken_instead=_blank(c[6]), earlier_attempts=()))
    if not items:
        raise StarsParseError("curriculum", "müfredat tablosu bulunamadı ya da başlığı değişmiş")

    counts: dict[str, int] = {}
    counts_h = next((h for h in soup.find_all("h3") if _text(h) == "Summary of Course Counts"), None)
    if counts_h is not None:
        table = counts_h.find_parent("table") or counts_h.find_next("table")
        for tr in table.find_all("tr"):
            c = _cells(tr)
            if len(c) == 2 and c[1].isdigit():
                counts[c[0]] = int(c[1])

    sets = []
    table = _table_with_caption(soup, "Elective Requirements")
    if table is not None:
        for tr in table.find_all("tr"):
            tds = tr.find_all("td", recursive=False)
            if len(tds) != 3:
                continue
            a = tds[2].find("a", href=True)
            m = re.search(r"/elective-code/([A-Z0-9_]+)", a["href"]) if a else None
            sets.append(ElectiveSet(name=_text(tds[0]), required=_int(_text(tds[1])),
                                    set_code=m.group(1) if m else None))

    program = next((_text(h) for h in soup.find_all("h3") if _text(h) and "Curriculum" not in _text(h)
                    and _text(h) != "Summary of Course Counts" and not _text(h).endswith("Semester")), None)
    return Curriculum(
        program=program, nominal_credit_load=int(nominal.group(1)) if nominal else None,
        min_course_load=int(loads.group(1)) if loads else None,
        max_course_load=int(loads.group(2)) if loads else None,
        items=tuple(items), counts=counts, elective_sets=tuple(sets))


# -- alınan dersler ve dönem özeti (takenCourses.php) ------------------------------------------------

TAKEN_HEADER = ["Course Code", "Course Name", "Semester", "Credits", "Grade", "Repeating"]


@dataclass(frozen=True)
class SemesterSummary:
    semester: str
    preparatory: bool             # İngilizce hazırlık dönemi (toplam yok)
    standing: str | None
    credits: float | None
    points: float | None
    gpa: float | None
    total_credits: float | None
    total_points: float | None
    cgpa: float | None


@dataclass(frozen=True)
class TakenCourse:
    code: str
    name: str
    semester: str
    credits: float | None
    grade: str | None             # dönem sürüyorsa None ("--")
    repeating: str | None


@dataclass(frozen=True)
class TakenCourses:
    semesters: tuple[SemesterSummary, ...]
    courses: tuple[TakenCourse, ...]


def parse_taken_courses(html: str) -> TakenCourses:
    soup = _soup(html)
    summary = _table_with_caption(soup, "Summary of Semesters")
    listing = _table_with_caption(soup, "Courses Taken")
    if summary is None or listing is None:
        raise StarsParseError("taken_courses", "'Summary of Semesters' ya da 'Courses Taken' tablosu yok")
    semesters = []
    for tr in summary.find_all("tr"):
        c = [_text(td) for td in tr.find_all("td", recursive=False)]
        if not c or _semester(c[0]) is None:
            continue
        if len(c) == 2:
            semesters.append(SemesterSummary(semester=_semester(c[0]) or c[0], preparatory=True, standing=None,
                                             credits=None, points=None, gpa=None, total_credits=None,
                                             total_points=None, cgpa=None))
            continue
        if len(c) != 8:
            raise StarsParseError("taken_courses", f"dönem satırında {len(c)} hücre var, 8 bekleniyordu")
        n = [_num_or_none(x) for x in c[2:]]
        semesters.append(SemesterSummary(semester=_semester(c[0]) or c[0], preparatory=False,
                                         standing=_blank(c[1]), credits=n[0], points=n[1], gpa=n[2],
                                         total_credits=n[3], total_points=n[4], cgpa=n[5]))
    rows = listing.find_all("tr")
    if not rows or _cells(rows[0]) != TAKEN_HEADER:
        raise StarsParseError("taken_courses", f"ders tablosu başlığı değişmiş: {_cells(rows[0]) if rows else []}")
    courses = []
    for tr in rows[1:]:
        c = _cells(tr)
        if len(c) != 6:
            continue
        code = course_code(c[0])
        if code is None:
            raise StarsParseError("taken_courses", f"ders kodu okunamadı: {c[0]!r}")
        courses.append(TakenCourse(code=code, name=c[1], semester=c[2], credits=_num_or_none(c[3]),
                                   grade=_blank(c[4]), repeating=_blank(c[5])))
    return TakenCourses(semesters=tuple(semesters), courses=tuple(courses))


# -- günlük program (/srs-v2/schedule/index/daily) ------------------------------------------------------

_DAILY_DATE_RE = re.compile(r"Course list date is (\d{1,2}) (\w+) (\d{4})")
_MONTHS = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July",
                                       "August", "September", "October", "November", "December"], 1)}


@dataclass(frozen=True)
class DailySchedule:
    date: str                    # YYYY-MM-DD
    slots: tuple[SlotRow, ...]


def parse_daily_schedule(html: str) -> DailySchedule:
    soup = _soup(html)
    m = _DAILY_DATE_RE.search(_text(soup))
    if not m or m.group(2) not in _MONTHS:
        raise StarsParseError("schedule_daily", "'Course list date is …' satırı bulunamadı")
    date = f"{int(m.group(3)):04d}-{_MONTHS[m.group(2)]:02d}-{int(m.group(1)):02d}"
    table = None
    for t in soup.find_all("table", class_="table-bordered"):
        first = t.find("tr")
        cells = [_text(c) for c in first.find_all("td", recursive=False)] if first else []
        if len(cells) == 2 and cells[1] in WEEKDAYS:
            table = t
            break
    if table is None:
        raise StarsParseError("schedule_daily", "günlük program tablosu bulunamadı")
    weekday = WEEKDAYS.index(_text(table.find("tr").find_all("td", recursive=False)[1]))
    slots: list[SlotRow] = []
    for tr in table.find_all("tr", recursive=False)[1:]:
        tds = tr.find_all("td", recursive=False)
        block = BLOCK_RE.search(_text(tds[0])) if len(tds) == 2 else None
        if not block:
            raise StarsParseError("schedule_daily", "saat dilimi okunamadı")
        slots.extend(_cell_slots(tds[1], weekday, _hhmm(block.group(1)) or "", _hhmm(block.group(2)) or "",
                                 "schedule_daily"))
    return DailySchedule(date=date, slots=tuple(slots))


# -- çekilme hakları (/srs-v2/withdraw/course/) ----------------------------------------------------------

_DATETIME_RE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})\s+(\d{1,2}):(\d{2})")


@dataclass(frozen=True)
class WithdrawInfo:
    limit: int | None
    used: int | None
    remaining: int | None
    period_start: str | None     # yerel "YYYY-MM-DDTHH:MM"
    deadline: str | None


def _local_dt(text: str) -> str | None:
    m = _DATETIME_RE.search(text)
    if not m:
        return None
    d, mo, y, h, mi = (int(g) for g in m.groups())
    return f"{y:04d}-{mo:02d}-{d:02d}T{h:02d}:{mi:02d}"


def parse_withdraw_info(html: str) -> WithdrawInfo:
    soup = _soup(html)
    fields: dict[str, str] = {}
    for strong in soup.find_all("strong"):
        td = strong.find_parent("td")
        nxt = td.find_next_sibling("td") if td is not None else None
        if nxt is not None:
            fields[_text(strong).rstrip(":")] = _text(nxt)
    if "Withdrawal limit for the program" not in fields:
        raise StarsParseError("withdraw_info", "'Withdrawal limit for the program' satırı yok")
    return WithdrawInfo(
        limit=_int(fields["Withdrawal limit for the program"]),
        used=_int(fields.get("Number of withdrawals to date", "")),
        remaining=_int(fields.get("Number of remaining courses that can be withdrawn", "")),
        period_start=_local_dt(fields.get("Withdrawal Period Begins", "")),
        deadline=_local_dt(fields.get("Withdrawal Deadline", "")))


# -- Moodle eşlemesi (/srs-v2/moodle) -------------------------------------------------------------------

@dataclass(frozen=True)
class MoodleLink:
    code: str
    section: int | None
    name: str
    srs_moodle_id: int | None    # /srs-v2/moodle/login/{id}; SAIS'in kendi kimliği, açılmaz


def parse_moodle_courses(html: str) -> list[MoodleLink]:
    soup = _soup(html)
    table = None
    for t in soup.find_all("table"):
        first = t.find("tr")
        if first and _cells(first)[:3] == ["Course Code", "Section", "Course Name"]:
            table = t
            break
    if table is None:
        raise StarsParseError("moodle_courses", "ders tablosu (Course Code, Section, Course Name) yok")
    out = []
    for tr in (table.find("tbody") or table).find_all("tr", recursive=False):
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 3:
            continue
        code = course_code(_text(tds[0]))
        if code is None:
            raise StarsParseError("moodle_courses", f"ders kodu okunamadı: {_text(tds[0])!r}")
        a = tr.find("a", href=re.compile(r"/srs-v2/moodle/login/\d+"))
        m = re.search(r"/login/(\d+)", a["href"]) if a else None
        out.append(MoodleLink(code=code, section=_int(_text(tds[1])), name=_text(tds[2]),
                              srs_moodle_id=int(m.group(1)) if m else None))
    return out


# -- bilgi kartı (infoCard.php) ----------------------------------------------------------------------------
# Yalnızca akademik alanlar okunur. Kimlik, iletişim, aile, adres, lise, yurt satırlarına hiç bakılmaz.

_RANK_RE = re.compile(r"is (\d+) out of (\d+)")


@dataclass(frozen=True)
class InfoCard:
    advisor_name: str | None
    advisor_email: str | None
    standing: str | None
    gpa: float | None
    cgpa: float | None
    class_year: int | None
    registration_semester: int | None
    curriculum_semester: int | None
    nominal_credit_load: int | None
    course_load_min: int | None
    course_load_max: int | None
    cohort: str | None
    agpa: float | None
    rank: int | None
    rank_of: int | None
    scholarship: str | None


def _caption_fields(soup: BeautifulSoup, title: str) -> dict[str, str] | None:
    """`<caption>` ya da `<fieldset><legend>` başlıklı bölümün `<th>etiket</th><td>değer</td>` satırları."""
    box: Tag | None = _table_with_caption(soup, title)
    if box is None:
        legend = next((lg for lg in soup.find_all("legend") if _text(lg) == title), None)
        box = legend.find_parent("fieldset") if legend is not None else None
    if box is None:
        return None
    out: dict[str, str] = {}
    for tr in box.find_all("tr"):
        th = tr.find("th", recursive=False)
        td = tr.find("td", recursive=False)
        if th is not None and td is not None:
            out[_text(th)] = _text(td)
    return out


def parse_info_card(html: str) -> InfoCard:
    soup = _soup(html)
    advisor = _caption_fields(soup, "Advisor Information") or {}
    academic = _caption_fields(soup, "Academic Information")
    if academic is None or "CGPA" not in academic:
        raise StarsParseError("info_card", "'Academic Information' tablosu ya da CGPA satırı yok")
    scholarship = _caption_fields(soup, "Scholarship") or {}
    rank = _RANK_RE.search(academic.get("Rank Order", ""))

    def num(key: str) -> float | None:
        return _num_or_none(academic.get(key, ""))

    def whole(key: str) -> int | None:
        return _int(academic.get(key, "")) if _blank(academic.get(key, "")) else None

    return InfoCard(
        advisor_name=_blank(advisor.get("Name", "")), advisor_email=_blank(advisor.get("E-Mail", "")),
        standing=_blank(academic.get("Standing", "")), gpa=num("GPA"), cgpa=num("CGPA"),
        class_year=whole("Class"), registration_semester=whole("Registration Semester"),
        curriculum_semester=whole("Curriculum Semester"), nominal_credit_load=whole("Nominal Credit Load"),
        course_load_min=whole("Course Load Lower Limit"), course_load_max=whole("Course Load Upper Limit"),
        cohort=_blank(academic.get("Cohort", "")), agpa=num("AGPA"),
        rank=int(rank.group(1)) if rank else None, rank_of=int(rank.group(2)) if rank else None,
        scholarship=_blank(scholarship.get("Scholarship by OSYM Placement", "")))


# -- syllabus (/syllabus/view/DEPT/NUM/SEM?section=N) -------------------------------------------------------

ASSESSMENT_HEADER = ["Type", "Label", "Count", "Total Contribution"]
_SYLLABUS_TITLE_RE = re.compile(r"^Syllabus of ([A-Z]{2,5})\s*(\d{3}[A-Z]?)\s*-\s*(.+)$")


@dataclass(frozen=True)
class Assessment:
    type: str                    # "Midterm:Essay/written"
    label: str
    count: int | None
    weight: float | None         # toplam katkı (yüzde puanı)


@dataclass(frozen=True)
class Syllabus:
    code: str
    name: str
    semester: str | None
    section: int | None
    credits: float | None
    ects: float | None
    coordinator: str | None
    instructors: tuple[str, ...]
    prerequisites: str | None
    final_requirement: str | None    # "Minimum Requirements to Qualify for the Final Exam" (FZ kuralı)
    assessments: tuple[Assessment, ...]
    weekly: tuple[str, ...]


def _syllabus_sections(soup: BeautifulSoup) -> dict[str, Tag]:
    """`<strong>Etiket:</strong>` → etiketi taşıyan kutu (div ya da td)."""
    out: dict[str, Tag] = {}
    for strong in soup.find_all("strong"):
        label = _text(strong)
        if label.endswith(":") and strong.parent is not None:
            out.setdefault(label.rstrip(":").strip(), strong.parent)
    return out


def _section_text(box: Tag | None, label: str) -> str | None:
    if box is None:
        return None
    copy = _soup(str(box))
    for t in copy.find_all(["table", "ol", "ul"]):
        t.decompose()
    text = _text(copy)
    value = _blank(text[len(label) + 1:] if text.startswith(label + ":") else text)
    return None if value in ("None", "N/A") else value  # SAIS boş alana bunları yazar


def parse_syllabus(html: str) -> Syllabus:
    soup = _soup(html)
    m = _SYLLABUS_TITLE_RE.match(_text(soup.find("h1")))
    if not m:
        raise StarsParseError("syllabus", "'Syllabus of <ders> - <ad>' başlığı bulunamadı")
    sec = _syllabus_sections(soup)

    def field(label: str) -> str | None:
        return _section_text(sec.get(label), label)

    credits = field("Credits") or ""
    bilkent, ects = re.search(r"Bilkent\s+([\d.,]+)", credits), re.search(r"ECTS\s+([\d.,]+)", credits)
    instructors = tuple(n.strip() for n in (field("Instructor(s)") or "").split(",") if n.strip())

    assessments = []
    box = sec.get("Assessment Methods")
    table = box.find("table") if box is not None else None
    if table is not None:
        rows = table.find_all("tr")
        header = _cells(rows[0])[1:] if rows else []
        if header != ASSESSMENT_HEADER:
            raise StarsParseError("syllabus", f"değerlendirme tablosu başlığı değişmiş: {header}")
        for tr in rows[1:]:
            c = _cells(tr)
            if len(c) == 5:
                assessments.append(Assessment(type=c[1], label=c[2], count=_int(c[3]),
                                              weight=_num_or_none(c[4])))
    weekly_box = sec.get("Weekly Syllabus")
    weekly = tuple(_text(li) for li in weekly_box.find_all("li")) if weekly_box is not None else ()
    section = field("Section")
    return Syllabus(
        code=f"{m.group(1)} {m.group(2)}", name=m.group(3).strip(), semester=_semester(field("Semester") or ""),
        section=_int(section) if section else None,
        credits=_number(bilkent.group(1)) if bilkent else None, ects=_number(ects.group(1)) if ects else None,
        coordinator=field("Course Coordinator"), instructors=instructors,
        prerequisites=field("Prerequisite(s)"),
        final_requirement=field("Minimum Requirements to Qualify for the Final Exam"),
        assessments=tuple(assessments), weekly=tuple(w for w in weekly if w))


# -- alınmamış derslerin kredisi ----------------------------------------------------------

ELECTIVE_SET_HEADER = ["#", "Course Code", "Course Name", "Credits", "ECTS Credits", "Prerequisite",
                       "# of Sections Offered", "Link"]


def parse_elective_set(html: str) -> tuple[float, ...]:
    """Seçmeli set sayfasındaki derslerin Bilkent kredileri (sırayla). Boş set boş demettir."""
    soup = _soup(html)
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if rows and _cells(rows[0]) == ELECTIVE_SET_HEADER:
            out = []
            for tr in rows[1:]:
                c = _cells(tr)
                if len(c) == len(ELECTIVE_SET_HEADER) and course_code(c[1]):
                    out.append(_number(c[3]))
            return tuple(out)
    raise StarsParseError("elective_set", "ders tablosu bulunamadı ya da başlığı değişmiş")


_SYLLABUS_CREDITS_RE = re.compile(r"Credits\s*:?\s*Bilkent\s+([\d.,]+)", re.IGNORECASE)


def parse_syllabus_credits(html: str) -> float | None:
    """Syllabus sayfasındaki 'Credits: Bilkent N'. Ders o dönem açılmamışsa sayfa boştur: None."""
    m = _SYLLABUS_CREDITS_RE.search(_text(_soup(html)))
    return _number(m.group(1)) if m else None
