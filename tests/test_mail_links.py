"""Madde 5: mailden çıkan tarih Moodle kaydıyla bağlanır; aynı tarih tek kayıt, yeni mail eskisini geçersiz kılar.

Yapı 28 Kasım gerçek verisinden (HCIV 102 Essay Drafts, mail 390/466; HCIV 101 senaryo teslimi, mail 409);
metinler ve adlar değiştirildi.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from odtu_asistan.harness.tools import ToolContext
from odtu_asistan.services import mail_tasks as M
from odtu_asistan.services.week import build_week
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.tools.read import build_registry

TZ = "Europe/Istanbul"
NOW = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)


def local_dt(text):
    return datetime.fromisoformat(text)


@pytest.fixture
def store():
    s = Store(connect(":memory:"))
    c = s.conn
    s.ids = {code: c.execute("INSERT INTO courses(code, name) VALUES (?, ?)", (code, code)).lastrowid
             for code in ("HCIV 102", "HCIV 101")}
    s.item = c.execute("""INSERT INTO items(source, external_id, kind, module, course_id, title, due_at, status,
                          content_hash, first_seen, last_seen) VALUES ('moodle', 'assign:198', 'assignment', 'assign',
                          ?, 'Reflection Drafts', '2026-11-29T20:59:00Z', 'new', 'h', '2026-11-10T00:00:00Z',
                          '2026-11-28T00:00:00Z')""", (s.ids["HCIV 102"],)).lastrowid
    mails = [
        (390, "HCIV 102", "[AIRS: CLSMAIL (20261-HCIV-102-3)] Reflection drafts",
         "Dear all,\nFor your reflection draft assignments (separate from the midterm), I will extend the deadline "
         "to 28th of November.", "2026-11-15T00:40:00Z"),
        (466, "HCIV 102", "[AIRS: CLSMAIL (20261-HCIV-102-3)] Reminder",
         "Dear all,\nThis is to remind you that your reflection drafts are due November 29th, Sunday, till Midnight.",
         "2026-11-20T06:11:00Z"),
        (409, "HCIV 101", "[AIRS: CLSMAIL (20261-HCIV-101-14)] Scenario project",
         "Dear students,\nYour group scenario videos are due December 9th. Please submit them by then.",
         "2026-11-16T08:21:00Z"),
    ]
    for uid, code, subj, body, when in mails:
        c.execute("""INSERT INTO mails(id, uidvalidity, uid, from_addr, subject, date, body_text, course_id,
                     category, first_seen, last_seen) VALUES (?, 1, ?, 'Hoca <hoca@bilkent.edu.tr>', ?, ?, ?, ?,
                     'ders', ?, ?)""", (uid, uid, subj, when, body, s.ids[code], when, when))
    M.scan_mails(s, TZ, NOW)
    return s


def test_deadline_change_kind():
    [t] = M.extract("Drafts", "I will extend the deadline to 28th of November.", local_dt("2026-11-15T03:40+03:00"),
                    [])
    assert t.kind == "deadline_change"


def call(store, name, **args):
    return build_registry().call(name, json.dumps(args), ToolContext(store=store, clock=lambda: NOW, tz=TZ))


def test_upcoming_merges_confirmed_mail_and_hides_superseded(store):
    up = call(store, "list_upcoming", days=21)
    essay = [i for i in up["items"] if i["untrusted_title"] == "Reflection Drafts"]
    assert len(essay) == 1 and essay[0]["mail_confirms"] == [466]
    assert essay[0]["due_local"].startswith("2026-11-29T23:59")
    mail_ids = [m["mail_id"] for m in up["mail_items"]]
    assert 390 not in mail_ids and 466 not in mail_ids       # biri geçersiz, diğeri Moodle kaydına katıldı
    assert up["hidden_mail_items"] == 2
    [scenario] = [m for m in up["mail_items"] if m["mail_id"] == 409]   # Moodle karşılığı yok: kalır
    assert scenario["date_from"] == "2026-12-09" and "linked_item_id" not in scenario
    full = call(store, "list_upcoming", days=21, include_hidden=True)
    by = {m["mail_id"]: m for m in full["hidden_mail_item_list"]}
    assert by[390]["superseded_by"] == 466 and by[390]["linked_item_id"] == store.item
    assert by[466]["merged_into_item"] == store.item


def test_week_from_mail_same_rules(store):
    wk = build_week(store, NOW, TZ, days=21)
    assert [m["mail_id"] for m in wk["from_mail"]] == [409]
    essay = next(i for i in wk["upcoming"] if i["untrusted_title"] == "Reflection Drafts")
    assert essay["mail_confirms"] == [466]


def test_newer_mail_with_other_date_is_a_conflict(store):
    # Moodle tarihi sonradan değişmediyse ve en yeni mail başka gün söylüyorsa: sessizce seçme, çakışma göster.
    store.conn.execute("UPDATE items SET due_at = '2026-12-01T20:59:00Z' WHERE id = ?", (store.item,))
    up = call(store, "list_upcoming", days=21)
    [m] = [m for m in up["mail_items"] if m["mail_id"] == 466]
    assert m["conflict"] is True and m["date_from"] == "2026-11-29" and m["moodle_due_local"].startswith("2026-12-01")
    essay = next(i for i in up["items"] if i["untrusted_title"] == "Reflection Drafts")
    assert essay["mail_conflicts"] == [{"mail_id": 466, "mail_date": "2026-11-29"}]


def test_moodle_change_after_mail_wins(store):
    store.conn.execute("UPDATE items SET due_at = '2026-12-01T20:59:00Z' WHERE id = ?", (store.item,))
    store.conn.execute("""INSERT INTO changes(at, source, entity, entity_id, course_id, kind, old, new)
                          VALUES ('2026-11-25T10:00:00Z', 'moodle', 'item', ?, ?, 'due_changed', '{}', '{}')""",
                       (store.item, store.ids["HCIV 102"]))
    up = call(store, "list_upcoming", days=21)
    assert not any(m["mail_id"] in (390, 466) for m in up["mail_items"])


def test_course_overview_includes_mail_items(store):
    """Madde 11c: get_course_overview o dersin mail görevlerini de içerir (aynı bağlama kuralları)."""
    ov = call(store, "get_course_overview", course="HCIV 101")
    assert [m["mail_id"] for m in ov["upcoming"]["mail_items"]] == [409]
    ov2 = call(store, "get_course_overview", course="HCIV 102")
    assert ov2["upcoming"]["mail_items"] == [] and ov2["upcoming"]["hidden_mail_items"] == 2
    essay = next(i for i in ov2["upcoming"]["items"] if i["untrusted_title"] == "Reflection Drafts")
    assert essay["mail_confirms"] == [466]


def test_mail_before_first_sync_sighting_still_conflicts(store):
    # Gerçek 4 Aralık yapısı: mail 11:14'te "11 Aralık öğlen" der, sync ödevi 12:38'de ilk kez görür, Moodle'da
    # 13 Aralık yazar ve tarih hiç değişmemiştir. İlk görülme zamanı hocanın düzenleme zamanı değildir: çakışma.
    c = store.conn
    item = c.execute("""INSERT INTO items(source, external_id, kind, module, course_id, title, due_at, status,
                        content_hash, first_seen, last_seen) VALUES ('moodle', 'assign:220', 'assignment', 'assign',
                        ?, 'Video Project Scripts', '2026-12-12T21:00:00Z', 'new', 'h', '2026-12-04T09:38:00Z',
                        '2026-12-04T09:38:00Z')""", (store.ids["HCIV 101"],)).lastrowid
    c.execute("""INSERT INTO mails(id, uidvalidity, uid, from_addr, subject, date, body_text, course_id, category,
                 first_seen, last_seen) VALUES (665, 1, 665, 'Hoca <hoca@bilkent.edu.tr>', ?, ?, ?, ?, 'ders', ?, ?)""",
              ("[AIRS: ALLCLSMAIL] Moodle tab for video scripts", "2026-12-04T08:14:00Z",
               "Please upload your video project scripts on Moodle by noon on 11th of December Friday at the latest.",
               store.ids["HCIV 101"], "2026-12-04T08:14:00Z", "2026-12-04T08:14:00Z"))
    M.scan_mails(store, TZ, NOW)
    when = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
    up = build_registry().call("list_upcoming", json.dumps({"days": 7}),
                               ToolContext(store=store, clock=lambda: when, tz=TZ))
    [m] = [m for m in up["mail_items"] if m["mail_id"] == 665]
    assert m["conflict"] is True and m["linked_item_id"] == item
    assert (m["date_from"], m["due_time"]) == ("2026-12-11", "12:00")
    assert m["moodle_due_local"].startswith("2026-12-13T00:00")
