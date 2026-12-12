"""Dosya içeriği indeksi, bölüm özetleri, kişisel eşleşme (mentions_me) ve sınav günü sync kapısı."""

import io
import zipfile
from datetime import UTC, datetime, timedelta

import pytest

from odtu_asistan.config import load_settings
from odtu_asistan.connectors import moodle_index
from odtu_asistan.connectors.base import SyncContext
from odtu_asistan.connectors.moodle import MoodleConnector
from odtu_asistan.connectors.moodle_index import Identity, find_mentions
from odtu_asistan.extract import ExtractFailure, raw_text
from odtu_asistan.secrets import MOODLE_TOKEN, MemorySecretStore
from odtu_asistan.services.changes import change_view, describe_change, is_important
from odtu_asistan.services.people import build_search, file_snippet
from odtu_asistan.services.sync import moodle_due
from odtu_asistan.store import read
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import ItemRecord, Store

from .conftest import FAKE_TOKEN, FakeMoodle
from .moodle_world import BASE, DAY, T0, file_entry, module, standard_world

NOW = datetime.fromtimestamp(T0, UTC)
TZ = "Europe/Istanbul"
ME = "22101234"


@pytest.fixture
def store():
    return Store(connect(":memory:"))


# -- dosya yapıları (testte stdlib zip ile) -------------------------------------------------

def xlsx_bytes(rows: list[list[object]]) -> bytes:
    shared: list[str] = []
    xml_rows = []
    for r, row in enumerate(rows, 1):
        cells = []
        for c, value in enumerate(row):
            ref = f"{chr(65 + c)}{r}"
            if isinstance(value, (int, float)):
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
            else:
                shared.append(str(value))
                cells.append(f'<c r="{ref}" t="s"><v>{len(shared) - 1}</v></c>')
        xml_rows.append(f'<row r="{r}">{"".join(cells)}</row>')
    sst = "".join(f"<si><t>{s.replace('&', '&amp;')}</t></si>" for s in shared)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/sharedStrings.xml", f"<sst>{sst}</sst>")
        z.writestr("xl/worksheets/sheet1.xml", f"<worksheet><sheetData>{''.join(xml_rows)}</sheetData></worksheet>")
    return buf.getvalue()


def docx_bytes(paragraphs: list[str], table: list[list[str]] = ()) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    rows = "".join("<w:tr>" + "".join(f"<w:tc><w:p><w:r><w:t>{c}</w:t></w:r></w:p></w:tc>" for c in row)
                   + "</w:tr>" for row in table)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", f"<w:document><w:body>{body}<w:tbl>{rows}</w:tbl></w:body></w:document>")
    return buf.getvalue()


def pptx_bytes(slides: list[str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i, text in enumerate(slides, 1):
            z.writestr(f"ppt/slides/slide{i}.xml", f"<p:sld><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:sld>")
    return buf.getvalue()


SEATING = [["Student ID", "Name", "Lab", "Seat"],
           [22001111, "Ayşe Yılmaz", "C-CTISL3", 1],
           [int(ME), "ÖZYÖN Kemal", "C-CTISL4", 3]]


# -- çıkarma ---------------------------------------------------------------------------------

def test_xlsx_rows_keep_cells_and_numbers(tmp_path):
    p = tmp_path / "seating.xlsx"
    p.write_bytes(xlsx_bytes(SEATING))
    text = raw_text(p)
    assert text.splitlines()[0] == "Student ID\tName\tLab\tSeat"
    assert f"{ME}\tÖZYÖN Kemal\tC-CTISL4\t3" in text.splitlines()


def test_xlsx_float_integers_and_inline_strings(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml",
                   '<worksheet><sheetData><row><c><v>22101234.0</v></c>'
                   '<c t="inlineStr"><is><t>B-201 &amp; B-202</t></is></c></row></sheetData></worksheet>')
    p = tmp_path / "a.xlsx"
    p.write_bytes(buf.getvalue())
    assert raw_text(p) == "22101234\tB-201 & B-202"


def test_docx_table_cells_on_one_line(tmp_path):
    p = tmp_path / "plan.docx"
    p.write_bytes(docx_bytes(["LQ2 Seating"], [["22101234", "C-CTISL4", "3"]]))
    assert raw_text(p).splitlines() == ["LQ2 Seating", "22101234\tC-CTISL4\t3"]


def test_pptx_and_csv(tmp_path):
    p = tmp_path / "s.pptx"
    p.write_bytes(pptx_bytes(["Midterm", "Room B-201"]))
    assert "Room B-201" in raw_text(p)
    c = tmp_path / "list.csv"
    c.write_text("id;lab\n22101234;C-CTISL4\n", encoding="utf-8")
    assert raw_text(c).splitlines()[1] == "22101234\tC-CTISL4"


def test_unsupported_and_broken(tmp_path):
    with pytest.raises(ExtractFailure) as err:
        raw_text(tmp_path / "x.zip")
    assert err.value.code == "unsupported"
    bad = tmp_path / "bad.xlsx"
    bad.write_bytes(b"not a zip")
    with pytest.raises(ExtractFailure):
        raw_text(bad)


# -- kişisel eşleşme ------------------------------------------------------------------------------

def test_find_mentions_by_id_with_header():
    text = "Student ID\tName\tLab\tSeat\n22001111\tAyşe\tC-CTISL3\t1\n22101234\tKemal\tC-CTISL4\t3"
    found = find_mentions(text, Identity.build([ME], []))
    assert found == [{"line": "22101234 | Kemal | C-CTISL4 | 3", "header": "Student ID | Name | Lab | Seat"}]
    # Numaranın parçası olduğu daha uzun sayı eşleşmez.
    assert find_mentions("1221012345 C-CTISL1", Identity.build([ME], [])) == []


def test_find_mentions_by_folded_name_any_order():
    me = Identity.build([], ["Kemal Ahmet Özyön"])
    assert find_mentions("ÖZYÖN KEMAL  C-CTISL4  3", me)[0]["line"].startswith("ÖZYÖN")
    assert find_mentions("Kemal Sunal", me) == []


def test_identity_ignores_short_or_nonnumeric_ids():
    me = Identity.build(["kemal.ozyon", "123", None, ME, ME], ["Tek"])
    assert me.ids == (ME,) and me.names == ()


# -- sync ile ---------------------------------------------------------------------------------

def world_with_files():
    w = standard_world()
    w.section_summary = {101: "<p>LQ2 oturma planı aşağıdaki dosyada. <b>Kalemini getir.</b></p>"}
    return w


def files_for(fake: FakeMoodle, seating: bytes | None = None) -> None:
    fake.files["1/x/w1.pdf"] = (b"%PDF-broken", "application/pdf")
    fake.files["1/x/lab1.pdf"] = (b"%PDF-broken", "application/pdf")
    fake.files["1/x/lab1/data.csv"] = ("name,value\nlab one,42\nseating chart,later\n".encode(), "text/csv")
    if seating is not None:
        fake.files["1/x/seating.xlsx"] = (seating, "application/octet-stream")


def run(world, store, now=NOW, seating=None, me_ids=(ME,)):
    # Sahte dosya boyutları gerçek içerikle eşleşsin (download boyutu doğrular).
    fake = FakeMoodle(routes=world.routes())
    files_for(fake, seating)
    for mods in world.contents.values():
        for m in mods:
            for x in m.get("contents") or []:
                key = x.get("fileurl", "").split("/webservice/pluginfile.php/", 1)[-1]
                if key in fake.files:
                    x["filesize"] = len(fake.files[key][0])
    fake.routes = world.routes()
    with fake.client() as http:
        conn = MoodleConnector(BASE, MemorySecretStore({MOODLE_TOKEN: FAKE_TOKEN}), http)
        result = conn.sync(SyncContext(store=store, clock=lambda: now, me_ids=me_ids))
    return result, fake


def downloads(fake):
    return [r.url.path.split("/webservice/pluginfile.php/", 1)[1]
            for r in fake.requests if "/webservice/pluginfile.php/" in r.url.path]


def file_rows(store):
    return {r["external_id"]: r for r in store.conn.execute(
        "SELECT i.external_id, ft.* FROM file_texts ft JOIN items i ON i.id = ft.item_id")}


def test_section_summary_becomes_searchable_item(store):
    run(world_with_files(), store)
    row = store.conn.execute("SELECT * FROM items WHERE module = 'section'").fetchone()
    assert row["external_id"] == "section:10100" and row["title"] == "Genel"
    assert "oturma planı" in row["body"] and row["url"].endswith("/course/section.php?id=10100")
    res = read.search_items(store.conn, "oturma plani")
    assert [r["module"] for r in res.rows] == ["section"] and res.matches == ["body"]


def test_section_summary_removed_when_emptied(store):
    w = world_with_files()
    run(w, store)
    w.section_summary = {}
    run(w, store, NOW + timedelta(hours=1))
    row = store.conn.execute("SELECT removed_at FROM items WHERE module = 'section'").fetchone()
    assert row["removed_at"] is not None


def test_files_indexed_once_and_searched(store):
    w = world_with_files()
    result, fake = run(w, store)
    assert sorted(downloads(fake)) == ["1/x/lab1.pdf", "1/x/lab1/data.csv", "1/x/w1.pdf"]
    rows = file_rows(store)
    assert rows["cm:3:file:/lab1/data.csv"]["status"] == "ok"
    assert rows["cm:2"]["status"] == "error"          # bozuk PDF: sync düşmez
    assert result.ok and result.counts["files_indexed"] == 1   # metni çıkan; bozuklar sayılmaz

    res = read.search_items(store.conn, "seating chart")
    assert res.matches == ["file"] and res.rows[0]["title"] == "lab1/data.csv"
    out = build_search(store, NOW, TZ, "seating chart")
    hit = out["items"]["items"][0]
    assert hit["match_in"] == "file"
    assert "seating chart | later" in hit["untrusted_snippet"]
    assert "name | value" in hit["untrusted_snippet"]   # tablo başlığı
    assert "3 dosya indekslendi" not in out["note"] and "1 dosya indekslendi" in out["note"]
    assert "okunamadı" in out["note"]

    # Değişmeyen dosya yeniden indirilmez; timemodified değişince indirilir.
    _, fake2 = run(w, store, NOW + timedelta(hours=1))
    assert downloads(fake2) == []
    w.contents[101][2]["contents"][1]["timemodified"] = T0 + DAY
    _, fake3 = run(w, store, NOW + timedelta(hours=2))
    assert downloads(fake3) == ["1/x/lab1/data.csv"]


def test_title_match_ranks_before_file_match(store):
    run(world_with_files(), store)
    res = read.search_items(store.conn, "lab")
    assert res.matches[0] == "title"
    assert "file" not in res.matches[: res.matches.count("title")]


def test_transport_failure_retried_next_sync(store, monkeypatch):
    w = world_with_files()
    from odtu_asistan.connectors.moodle import MoodleClient, MoodleError

    real = MoodleClient.download
    monkeypatch.setattr(MoodleClient, "download",
                        lambda self, *a, **k: (_ for _ in ()).throw(MoodleError("down")))
    result, _ = run(w, store)
    assert result.ok and file_rows(store) == {}
    assert read.file_index_state(store.conn).pending == 3
    assert "henüz indekslenmedi" in build_search(store, NOW, TZ, "x")["note"]
    monkeypatch.setattr(MoodleClient, "download", real)
    run(w, store, NOW + timedelta(hours=1))
    assert len(file_rows(store)) == 3 and read.file_index_state(store.conn).pending == 0


def test_per_run_file_limit_leaves_backlog(store, monkeypatch):
    monkeypatch.setattr(moodle_index, "MAX_FILES_PER_RUN", 1)
    result, fake = run(world_with_files(), store)
    assert len(downloads(fake)) == 1 and result.counts["files_pending"] == 2
    _, fake2 = run(world_with_files(), store, NOW + timedelta(hours=1))
    assert len(downloads(fake2)) == 1


def test_large_and_unsupported_files_not_downloaded(store):
    w = world_with_files()
    big = file_entry("video.pdf")
    big["filesize"] = moodle_index.MAX_FILE_BYTES + 1
    w.contents[101].append(module(30, "resource", "Lecture video", [big]))
    w.contents[101].append(module(31, "resource", "Code", [file_entry("src.zip")]))
    _, fake = run(w, store)
    assert "1/x/video.pdf" not in downloads(fake) and "1/x/src.zip" not in downloads(fake)
    rows = file_rows(store)
    assert rows["cm:30"]["status"] == "too_large" and rows["cm:31"]["status"] == "unsupported"


# -- mentions_me ----------------------------------------------------------------------------------

def mentions(store):
    return list(store.conn.execute(
        """SELECT ch.*, i.title FROM changes ch JOIN items i ON i.id = ch.entity_id
           WHERE ch.kind = 'mentions_me' ORDER BY ch.id"""))


def add_seating(w):
    entry = file_entry("seating.xlsx")
    w.contents[101].append(module(40, "resource", "CTIS365_LQ2", [entry]))


def test_new_file_with_my_id_records_mention(store):
    w = world_with_files()
    run(w, store)                                       # baseline
    add_seating(w)
    result, _ = run(w, store, NOW + timedelta(hours=1), seating=xlsx_bytes(SEATING))
    found = mentions(store)
    assert result.counts["mentions"] == 1 and len(found) == 1
    assert '"line": "22101234 | ÖZYÖN Kemal | C-CTISL4 | 3"' in found[0]["new"]

    row = read.changes(store.conn, "2000-01-01T00:00:00Z")
    row = next(r for r in row if r["kind"] == "mentions_me")
    assert is_important(row, NOW)
    view = change_view(row, NOW, TZ)
    assert view["untrusted_line"].startswith("22101234")
    line = describe_change(view)
    assert line.startswith("CTIS365_LQ2: senin satırın — Student ID | Name | Lab | Seat → 22101234")

    # Aynı dosya tekrar indekslenince (ör. timemodified değişti) aynı satır tekrar yazılmaz.
    w.contents[101][-1]["contents"][0]["timemodified"] = T0 + DAY
    run(w, store, NOW + timedelta(hours=2), seating=xlsx_bytes(SEATING))
    assert len(mentions(store)) == 1


def test_no_mention_on_baseline_or_backlog(store):
    w = world_with_files()
    add_seating(w)
    run(w, store, seating=xlsx_bytes(SEATING))          # ilk kurulumda zaten olan dosya
    assert mentions(store) == []
    assert file_rows(store)["cm:40"]["status"] == "ok"


def test_section_summary_mention(store):
    w = world_with_files()
    run(w, store)
    w.section_summary = {101: "<p>Makeup list: 22101234 — Thursday 10:30, B-201</p>"}
    run(w, store, NOW + timedelta(hours=1))
    found = mentions(store)
    assert len(found) == 1 and found[0]["title"] == "Genel"


def test_mention_uses_moodle_username_from_site_info(store):
    w = world_with_files()
    run(w, store, me_ids=())
    assert store.get_meta("moodle_fullname") == "Deniz Örnek"
    store.set_meta("moodle_username", ME)                # Bilkent'te kullanıcı adı = öğrenci no
    add_seating(w)
    run(w, store, NOW + timedelta(hours=1), seating=xlsx_bytes(SEATING), me_ids=())
    assert len(mentions(store)) == 1


def test_existing_install_fetches_site_info_once_more(store):
    store.set_meta("moodle_userid", "4242")             # 0013 öncesi kurulum: ad yok
    _, fake = run(world_with_files(), store)
    assert len(fake.calls("core_webservice_get_site_info")) == 1
    _, fake2 = run(world_with_files(), store, NOW + timedelta(hours=1))
    assert fake2.calls("core_webservice_get_site_info") == []


def test_migration_keeps_changes_and_allows_mentions(store):
    store.record_change("2026-01-01T00:00:00Z", source="moodle", entity="item", entity_id=1,
                        course_id=None, kind="mentions_me", new={"line": "x"})
    assert store.conn.execute("SELECT COUNT(*) FROM changes").fetchone()[0] == 1


def test_file_snippet_prefers_line_with_most_tokens():
    text = "Header\tLab\nLQ1\tC-CTISL1\nLQ2\tC-CTISL4\n\nNotes"
    snip = file_snippet(text, "lq2 ctisl4")
    assert snip.splitlines()[0] == "Header | Lab" and "LQ2 | C-CTISL4" in snip


# -- sınav günü kapısı ----------------------------------------------------------------------------

def _ok_run(store, at):
    rid = store.start_run("moodle", at, baseline=False)
    store.finish_run(rid, at, ok=True, errors=[], counts={}, requests=1)


def _exam(store, due):
    cid = store.upsert_course_alias("stars", "X", "CTIS 365", "CTIS 365", "CTIS 365")
    store.upsert_item(ItemRecord(source="stars", external_id="exam:1", kind="exam", module=None,
                                 course_id=cid, title="LQ2", due_at=due), "2026-01-01T00:00:00Z",
                      baseline=True)


def test_moodle_due_gate(store, isolated_home):
    settings = load_settings()                             # interval 120, exam_day 30
    now = datetime(2026, 11, 16, 6, 0, tzinfo=UTC)
    assert moodle_due(settings, store, now)                # hiç sync yok
    _ok_run(store, "2026-11-16T05:20:00Z")                 # 40 dk önce
    assert not moodle_due(settings, store, now)            # sınav yok, 120 dk dolmadı
    _exam(store, "2026-11-16T10:30:00Z")
    assert moodle_due(settings, store, now)                # sınav bugün: 30 dk yeter
    assert not moodle_due(settings, store, datetime(2026, 11, 16, 5, 35, tzinfo=UTC))  # 15 dk
    store.conn.execute("UPDATE items SET due_at = '2026-11-20T10:30:00Z'")
    assert not moodle_due(settings, store, now)            # sınav 4 gün sonra
    assert moodle_due(settings, store, datetime(2026, 11, 16, 7, 20, tzinfo=UTC))  # 120 dk doldu


def test_sections_on_existing_install_are_baseline(store):
    """0013 öncesi kurulum: bölüm özetleri ilk geldiğinde 'yeni' değişikliği üretmez."""
    w = world_with_files()
    run(w, store)
    store.conn.execute("DELETE FROM items WHERE module = 'section'")
    store.conn.execute("DELETE FROM file_texts")
    store.conn.execute("DELETE FROM meta WHERE key = 'content_index_since'")
    w.section_summary = {101: "<p>Makeup list: 22101234</p>"}
    run(w, store, NOW + timedelta(hours=1))
    news = store.conn.execute(
        "SELECT COUNT(*) FROM changes ch JOIN items i ON i.id = ch.entity_id WHERE i.module = 'section'"
    ).fetchone()[0]
    assert news == 0 and mentions(store) == []


def test_backlog_file_added_before_index_gives_no_mention(store):
    """Dönem ortasında (indeks yokken) eklenmiş dosya, metni ilk okunduğunda bildirim üretmez."""
    w = world_with_files()
    run(w, store)
    add_seating(w)
    store.set_meta("content_index_since", "2099-01-01T00:00:00Z")   # indeks bu dosyadan sonra başladı
    run(w, store, NOW + timedelta(hours=1), seating=xlsx_bytes(SEATING))
    assert file_rows(store)["cm:40"]["status"] == "ok" and mentions(store) == []


def test_unsupported_retried_when_type_becomes_supported(store, monkeypatch):
    real = moodle_index.SUPPORTED
    monkeypatch.setattr(moodle_index, "SUPPORTED", (".pdf",))
    run(world_with_files(), store)
    assert file_rows(store)["cm:3:file:/lab1/data.csv"]["status"] == "unsupported"
    monkeypatch.setattr(moodle_index, "SUPPORTED", real)
    _, fake = run(world_with_files(), store, NOW + timedelta(hours=1))
    assert downloads(fake) == ["1/x/lab1/data.csv"]
    assert file_rows(store)["cm:3:file:/lab1/data.csv"]["status"] == "ok"
