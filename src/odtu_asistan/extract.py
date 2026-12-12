"""Dosyadan düz metin (ağ yok, yeni bağımlılık yok).

Taranmış (yalnızca resim) PDF'ler için OCR isteğe bağlıdır (madde 15): `odtu-asistan[ocr]` ek paketi
(pytesseract + pypdfium2) ve sistemde Tesseract varsa metin katmanı boş PDF'ler OCR ile okunur; yoksa
varsayılan kurulum değişmez.

PDF pypdf ile; DOCX/XLSX/PPTX zip içindeki XML'den stdlib ile okunur. Satır yapısı korunur:
tablo satırları (XLSX) hücreler tab ile ayrılarak tek satır olur ki "öğrenci no → lab, sıra"
gibi bilgiler aynı satırda kalsın. Metin dış içeriktir; burada yalnızca biçim atılır.
"""

from __future__ import annotations

import csv
import io
import logging
import re
import zipfile
from pathlib import Path

PLAIN = (".txt", ".md", ".r", ".py", ".java", ".sql", ".json")
SLIDES = (".pptx", ".ppsx")
SUPPORTED = (".pdf", ".docx", ".xlsx", *SLIDES, ".csv", ".html", ".htm", *PLAIN)


class ExtractFailure(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


_ENTITIES = (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'"), ("&amp;", "&"))
_CHARREF = re.compile(r"&#(x[0-9a-fA-F]+|\d+);")


def _unescape(s: str) -> str:
    for a, b in _ENTITIES:
        s = s.replace(a, b)
    return _CHARREF.sub(lambda m: chr(int(m.group(1)[1:], 16) if m.group(1)[0] == "x" else int(m.group(1))), s)


def _strip_tags(xml: str) -> str:
    return _unescape(re.sub(r"<[^>]+>", "", xml))


def _zip(path: Path, code: str) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        raise ExtractFailure(code, f"{path.suffix.lstrip('.').upper()} okunamadı") from None


# -- biçimler ------------------------------------------------------------------------------

def _pdf(path: Path) -> str:
    from pypdf import PdfReader

    # pypdf font/encoding uyarıları her sync'te terminali doldurmasın.
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    try:
        reader = PdfReader(str(path))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception as exc:  # noqa: BLE001 — bozuk/şifreli PDF
        raise ExtractFailure("pdf_unreadable", f"PDF okunamadı ({type(exc).__name__})") from None


def _docx(path: Path) -> str:
    with _zip(path, "docx_unreadable") as z:
        try:
            xml = z.read("word/document.xml").decode("utf-8", "replace")
        except KeyError:
            raise ExtractFailure("docx_unreadable", "DOCX okunamadı") from None
    # Tablo hücreleri aynı satırda tab ile kalsın (hücre içindeki paragraflar boşlukla birleşir).
    xml = re.sub(r"<w:tc\b.*?</w:tc>", lambda m: re.sub(r"</w:p>|<w:br/>", " ", m.group(0)), xml, flags=re.S)
    xml = re.sub(r"</w:tc>", "\t", xml)
    xml = re.sub(r"</w:p>|<w:br/>|</w:tr>", "\n", xml)
    xml = xml.replace("<w:tab/>", "\t")
    return _strip_tags(xml)


_SHEET_RE = re.compile(r"^xl/worksheets/sheet(\d+)\.xml$")
_ROW_RE = re.compile(r"<row\b[^>]*>(.*?)</row>", re.S)
_CELL_RE = re.compile(r"<c\b([^>]*?)(?:/>|>(.*?)</c>)", re.S)
_V_RE = re.compile(r"<v>(.*?)</v>", re.S)
_T_RE = re.compile(r"<t\b[^>]*>(.*?)</t>", re.S)


def _xlsx(path: Path) -> str:
    with _zip(path, "xlsx_unreadable") as z:
        names = z.namelist()
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            xml = z.read("xl/sharedStrings.xml").decode("utf-8", "replace")
            for si in re.findall(r"<si\b[^>]*>(.*?)</si>", xml, re.S):
                shared.append(_unescape("".join(_T_RE.findall(si))))
        sheets = sorted((int(m.group(1)), n) for n in names if (m := _SHEET_RE.match(n)))
        lines: list[str] = []
        for _, name in sheets:
            xml = z.read(name).decode("utf-8", "replace")
            for row in _ROW_RE.findall(xml):
                cells: list[str] = []
                for attrs, inner in _CELL_RE.findall(row):
                    inner = inner or ""
                    kind = m.group(1) if (m := re.search(r'\bt="(\w+)"', attrs)) else ""
                    if kind == "inlineStr":
                        val = _unescape("".join(_T_RE.findall(inner)))
                    else:
                        v = _V_RE.search(inner)
                        raw = _unescape(v.group(1)) if v else ""
                        if kind == "s" and raw.isdigit() and int(raw) < len(shared):
                            val = shared[int(raw)]
                        else:
                            # Öğrenci no gibi tamsayılar "22001234.0" olarak da yazılabilir.
                            val = raw[:-2] if raw.endswith(".0") and raw[:-2].isdigit() else raw
                    cells.append(" ".join(val.split()))
                while cells and not cells[-1]:
                    cells.pop()
                if any(cells):
                    lines.append("\t".join(cells))
            lines.append("")
    return "\n".join(lines)


_SLIDE_RE = re.compile(r"^ppt/slides/slide(\d+)\.xml$")


def _pptx(path: Path) -> str:
    with _zip(path, "pptx_unreadable") as z:
        slides = sorted((int(m.group(1)), n) for n in z.namelist() if (m := _SLIDE_RE.match(n)))
        out: list[str] = []
        for _, name in slides:
            xml = z.read(name).decode("utf-8", "replace")
            xml = re.sub(r"</a:p>|<a:br/>", "\n", xml)
            xml = re.sub(r"</a:tc>", "\t", xml)
            out.append(_strip_tags(xml))
    return "\n\n".join(out)


def _csv(path: Path) -> str:
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(raw[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return "\n".join("\t".join(c.strip() for c in row) for row in csv.reader(io.StringIO(raw), dialect))


OCR_MAX_PAGES = 30        # taranmış PDF'de OCR yapılan en çok sayfa
OCR_DPI_SCALE = 2.0       # pypdfium2 render ölçeği (≈144 dpi)
OCR_LANGS = ("eng", "tur")
MIN_TEXT = 20             # bundan kısa metin "yok" sayılır (moodle_index ile aynı)


def ocr_available() -> bool:
    """OCR eki (pytesseract, pypdfium2) kurulu ve Tesseract çalışıyor mu."""
    try:
        import pypdfium2  # noqa: F401
        import pytesseract

        pytesseract.get_tesseract_version()
    except Exception:  # noqa: BLE001 — ek yok ya da tesseract bulunamadı
        return False
    return True


def _ocr_pdf(path: Path) -> str:
    import pypdfium2
    import pytesseract

    langs = "+".join(lang for lang in OCR_LANGS if lang in pytesseract.get_languages(config="")) or "eng"
    pdf = pypdfium2.PdfDocument(str(path))
    try:
        out = []
        for i in range(min(len(pdf), OCR_MAX_PAGES)):
            image = pdf[i].render(scale=OCR_DPI_SCALE).to_pil()
            out.append(pytesseract.image_to_string(image, lang=langs))
        return "\n".join(out)
    finally:
        pdf.close()


def extract_text(path: Path, *, ocr: bool = True) -> tuple[str, str | None]:
    """(metin, yöntem): yöntem None (metin katmanı), 'ocr' ya da 'ocr_empty' (OCR denendi, metin yok)."""
    text = raw_text(path)
    if path.suffix.lower() != ".pdf" or len(text) >= MIN_TEXT or not ocr or not ocr_available():
        return text, None
    try:
        scanned = tidy(_ocr_pdf(path))
    except Exception as exc:  # noqa: BLE001 — OCR hatası metin katmanının sonucunu bozmasın
        logging.getLogger(__name__).info("OCR yapılamadı: %s", type(exc).__name__)
        return text, None
    return (scanned, "ocr") if len(scanned) >= MIN_TEXT else (text, "ocr_empty")


def raw_text(path: Path) -> str:
    """Desteklenen dosyanın metni, satırlar korunarak (boşluklar teke indirilir)."""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        text = _pdf(path)
    elif suffix == ".docx":
        text = _docx(path)
    elif suffix == ".xlsx":
        text = _xlsx(path)
    elif suffix in SLIDES:
        text = _pptx(path)
    elif suffix == ".csv":
        text = _csv(path)
    elif suffix in (*PLAIN, ".html", ".htm"):
        text = path.read_text(encoding="utf-8", errors="replace")
        if suffix in (".html", ".htm"):
            text = _unescape(re.sub(r"<[^>]+>", "\n", text))
    else:
        raise ExtractFailure("unsupported", f"{suffix or 'uzantısız'} dosyası desteklenmiyor")
    return tidy(text)


def tidy(text: str) -> str:
    """Hücre ayracı tab korunur; diğer boşluklar teke, ardışık boş satırlar teke iner."""
    out: list[str] = []
    for line in text.replace("\r", "").replace("\xa0", " ").splitlines():
        cells = [" ".join(c.split()) for c in line.split("\t")]
        while cells and not cells[-1]:
            cells.pop()
        line = "\t".join(cells)
        if not line.strip():
            if out and out[-1] != "":
                out.append("")
            continue
        out.append(line)
    return "\n".join(out).strip()
