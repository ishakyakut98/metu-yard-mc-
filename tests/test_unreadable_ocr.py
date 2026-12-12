"""Madde 15: okunamayan dosyalar adı ve nedeniyle listelenir; OCR eki kuruluysa taranmış PDF aranabilir olur."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from odtu_asistan.extract import extract_text, ocr_available
from odtu_asistan.harness.tools import ToolContext
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.tools.read import build_registry

NOW = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)


@pytest.fixture
def store():
    s = Store(connect(":memory:"))
    cid = s.conn.execute("INSERT INTO courses(code, name) VALUES ('CTIS 365', 'x')").lastrowid
    for i, (title, status) in enumerate([("LG1_datasets.zip", "unsupported"), ("Slides Week V", "too_large"),
                                         ("Scan.pdf", "no_text"), ("notes.pdf", "ok"), ("Broken.docx", "error")]):
        iid = s.conn.execute("""INSERT INTO items(source, external_id, kind, module, course_id, title, content_hash,
                                first_seen, last_seen) VALUES ('moodle', ?, 'resource', 'file', ?, ?, 'h', 'x', 'x')""",
                             (f"f{i}", cid, title)).lastrowid
        s.set_file_text(iid, "1:1", status, "metin burada uzun bir metin" if status == "ok" else None, "x")
    return s


def test_sync_status_lists_unreadable_with_reason(store):
    r = build_registry().call("sync_status", "{}", ToolContext(store=store, clock=lambda: NOW))
    fi = r["file_index"]
    assert fi["indexed"] == 1 and fi["unreadable"] == 4
    by = {f["untrusted_name"]: f["reason"] for f in fi["unreadable_files"]}
    assert by == {"LG1_datasets.zip": "unsupported", "Slides Week V": "too_large", "Scan.pdf": "image_only",
                  "Broken.docx": "error"}
    assert isinstance(fi["ocr_available"], bool)


def _scanned_pdf(path: Path) -> Path:
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1400, 400), "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=72)
    except TypeError:   # eski Pillow
        font = ImageFont.load_default()
    draw.text((60, 140), "HYPOTHESIS TESTING WEEK TEN", fill="black", font=font)
    img.save(path, "PDF", resolution=150)
    return path


@pytest.mark.skipif(not ocr_available(), reason="OCR eki (odtu-asistan[ocr]) ya da Tesseract kurulu değil")
def test_scanned_pdf_becomes_searchable_with_ocr(tmp_path):
    pdf = _scanned_pdf(tmp_path / "scan.pdf")
    text, method = extract_text(pdf)
    assert method == "ocr" and "HYPOTHESIS" in text.upper()
    plain, none = extract_text(pdf, ocr=False)
    assert none is None and len(plain) < 20


def test_without_ocr_extra_nothing_changes(tmp_path, monkeypatch):
    import odtu_asistan.extract as E

    monkeypatch.setattr(E, "ocr_available", lambda: False)
    pdf = tmp_path / "empty.pdf"
    try:
        _scanned_pdf(pdf)
    except ImportError:
        pytest.skip("Pillow yok")
    assert E.extract_text(pdf) == (E.raw_text(pdf), None)


def test_search_finds_ocr_text(store):
    """OCR ile okunan metin indekse 'ok' olarak girer ve search_local onu bulur."""
    iid = store.conn.execute("SELECT id FROM items WHERE title = 'Scan.pdf'").fetchone()[0]
    store.set_file_text(iid, "1:1", "ok", "Hypothesis testing week ten", "y", method="ocr")
    r = build_registry().call("search_local", json.dumps({"query": "hypothesis"}),
                              ToolContext(store=store, clock=lambda: NOW))
    assert [i["untrusted_title"] for i in r["items"]["items"]] == ["Scan.pdf"]
