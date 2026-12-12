"""Madde 12: arama kök ve önekle eşleşir ("cancel" → "cancelled", "iptal" → "iptali"), tam kelime üstte;
aynı klasörde aynı adlı farklı uzantılı dosyalar tek sonuçta (alternates)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from odtu_asistan.harness.tools import ToolContext
from odtu_asistan.store import search
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.timeutil import to_iso
from odtu_asistan.tools.read import build_registry

NOW = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)


@pytest.fixture
def store():
    s = Store(connect(":memory:"))
    c = s.conn
    for i, (subj, body) in enumerate([
            ("CANCELLED SEMINAR / DEPARTMENT OF MATHEMATICS", "The seminar is cancelled."),
            ("[AIRS: CLSMAIL] Today's Class Cancelled", "I'm sorry, today's class is cancelled."),
            ("Please cancel my booking", "cancel"),
            ("Ders iptali", "Bugünkü ders iptal edildi."),
            ("Lab hours", "Nothing to see"),
            ("Weekly assignment", "One assignment this week."),
    ], 1):
        when = to_iso(NOW - timedelta(days=i))
        c.execute("""INSERT INTO mails(uidvalidity, uid, from_addr, subject, date, body_text, first_seen, last_seen)
                     VALUES (1, ?, 'x@bilkent.edu.tr', ?, ?, ?, ?, ?)""", (i, subj, when, body, when, when))
    s.cid = c.execute("INSERT INTO courses(code, name) VALUES ('MATH 230', 'Stats')").lastrowid
    folder = c.execute("""INSERT INTO items(source, external_id, kind, module, course_id, title, content_hash,
                          first_seen, last_seen) VALUES ('moodle', 'f:1', 'resource', 'folder', ?, 'Week 8', 'h',
                          'x', 'x')""", (s.cid,)).lastrowid

    def file(ext, title, text):
        iid = c.execute("""INSERT INTO items(source, external_id, kind, module, course_id, parent_id, title,
                           content_hash, first_seen, last_seen) VALUES ('moodle', ?, 'resource', 'file', ?, ?, ?,
                           'h', 'x', 'x')""", (ext, s.cid, folder, title)).lastrowid
        c.execute("""INSERT INTO file_texts(item_id, fingerprint, status, text, folded, extracted_at)
                     VALUES (?, '1:1', 'ok', ?, ?, 'x')""", (iid, text, text.lower()))
        return iid

    s.pptx = file("a", "Ch8 Hypothesis Testing.pptx", "hypothesis testing basics")
    s.ppsx = file("b", "Ch8 Hypothesis Testing.ppsx", "hypothesis testing basics")
    s.other = file("c", "Ch9 Two Sample Tests.pdf", "hypothesis testing for two samples")
    return s


def call(store, name, **args):
    return build_registry().call(name, json.dumps(args), ToolContext(store=store, clock=lambda: NOW))


def test_prefix_and_stem_in_mail(store):
    subjects = [m["untrusted_subject"] for m in call(store, "search_mail", query="cancel", days=60)["mails"]]
    assert "CANCELLED SEMINAR / DEPARTMENT OF MATHEMATICS" in subjects
    assert "[AIRS: CLSMAIL] Today's Class Cancelled" in subjects
    assert subjects[0] == "Please cancel my booking"       # tam kelime üstte
    assert "Lab hours" not in subjects


def test_ads_rank_below_other_matches(store):
    """Gerçek veride "cancel" aramasında 'cancel anytime' diyen reklam mailleri ders iptallerinin üstündeydi."""
    when = to_iso(NOW)
    store.conn.execute("""INSERT INTO mails(uidvalidity, uid, from_addr, subject, date, body_text, first_seen,
                          last_seen, category, importance) VALUES (1, 99, 'promo@example.com', '40% off', ?,
                          'You can cancel anytime.', ?, ?, 'reklam', 'düşük')""", (when, when, when))
    subjects = [m["untrusted_subject"] for m in call(store, "search_mail", query="cancel", days=60)["mails"]]
    assert subjects[0] == "Please cancel my booking"           # reklam olmayan tam eşleşme üstte
    assert subjects[-1] == "40% off"                           # reklam tam eşleşse de sonda


def test_stem_for_long_words_only(store):
    got = [m["untrusted_subject"] for m in call(store, "search_mail", query="assignments", days=60)["mails"]]
    assert got == ["Weekly assignment"]                       # "assignments" kökü "assignment"
    assert search.stem("testing") == "testing" and search.stem("cancelled") == "cancell"


def test_turkish_prefix(store):
    subjects = [m["untrusted_subject"] for m in call(store, "search_mail", query="iptal", days=60)["mails"]]
    assert subjects == ["Ders iptali"]


def test_search_local_groups_alternate_formats(store):
    r = call(store, "search_local", query="hypothesis testing")
    items = r["items"]["items"]
    ids = [i["id"] for i in items]
    assert store.ppsx not in ids and store.pptx in ids
    grouped = next(i for i in items if i["id"] == store.pptx)
    assert grouped["alternates"] == [store.ppsx] and grouped["alternate_formats"] == ["ppsx"]
    assert store.other in ids
    assert r["items"]["grouped_from"] == 3 and r["items"]["count"] == 2


def test_index_rebuilds_when_content_changes(store):
    assert call(store, "search_mail", query="graduation", days=60)["total"] == 0
    when = to_iso(NOW)
    store.conn.execute("""INSERT INTO mails(uidvalidity, uid, from_addr, subject, date, body_text, first_seen,
                          last_seen) VALUES (1, 99, 'y@bilkent.edu.tr', 'Graduation ceremony', ?, 'x', ?, ?)""",
                       (when, when, when))
    assert call(store, "search_mail", query="graduation", days=60)["total"] == 1


def test_backend_interface_is_swappable(store, monkeypatch):
    class NoBackend:
        def candidates(self, conn, kind, query):
            return None   # ör. FTS5'siz SQLite: eski kelime başı eşleşmesine düşer

    monkeypatch.setattr(search, "BACKEND", NoBackend())
    subjects = [m["untrusted_subject"] for m in call(store, "search_mail", query="cancel", days=60)["mails"]]
    assert "CANCELLED SEMINAR / DEPARTMENT OF MATHEMATICS" in subjects
