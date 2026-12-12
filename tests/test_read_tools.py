import json
from datetime import timedelta

import pytest

from odtu_asistan.store import read
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.tools.read import BODY_MAX, build_registry, humanize

from .harness_world import ASK_AT, SYNC_AT, ctx_at, item_id, no_sleep, sync  # noqa: F401
from .moodle_world import DAY, T0, assignment, file_entry, module, standard_world


@pytest.fixture
def store():
    s = Store(connect(":memory:"))
    sync(standard_world(), s)
    return s


def call(store, name, at=ASK_AT, **args):
    return build_registry().call(name, json.dumps(args), ctx_at(store, at))


def titles(result):
    return [i["untrusted_title"] for i in result["items"]]


# -- list_upcoming -------------------------------------------------------------

def test_upcoming_default_week(store):
    r = call(store, "list_upcoming")
    assert r["now_local"] == "2026-01-01T04:00+03:00"
    assert r["course"] is None and r["window"]["days"] == 7
    assert titles(r) == ["Quiz 1", "HW1"]  # tarihe göre; geçmiş HW0/Essay yok

    quiz, hw1 = r["items"]
    assert quiz["course"] == "HCIV 101" and quiz["kind"] == "quiz"
    assert quiz["due_local"] == "2026-01-03T03:00+03:00" and quiz["opens_local"] == "2026-01-02T03:00+03:00"
    assert "submitted" not in quiz
    assert hw1["course"] == "CTIS 365"
    assert hw1["due_local"] == "2026-01-04T03:00+03:00"
    assert hw1["remaining"] == "2 gün 23 saat" and hw1["overdue"] is False
    assert hw1["status"] == "draft" and hw1["submitted"] is False
    assert hw1["url"].endswith("/mod/assign/view.php?id=5055")
    assert "untrusted_body" not in hw1  # listelerde gövde yok


def test_upcoming_window_edges(store):
    assert titles(call(store, "list_upcoming", days=1)) == []
    assert titles(call(store, "list_upcoming", days=2)) == ["Quiz 1"]
    # sınır dahil: tam son tarih anında hâlâ listede
    at = SYNC_AT + timedelta(days=3)
    assert titles(call(store, "list_upcoming", at=at, days=1)) == ["HW1"]
    assert titles(call(store, "list_upcoming", at=at + timedelta(seconds=1), days=1)) == []


@pytest.mark.parametrize("query,expected", [
    ("ctis365", ["HW1"]), ("CTIS 365", ["HW1"]), ("ctis-365", ["HW1"]),
    ("hciv", ["Quiz 1"]), ("All Sections", ["HW1"]), (None, ["Quiz 1", "HW1"]),
])
def test_upcoming_course_filter(store, query, expected):
    assert titles(call(store, "list_upcoming", course=query)) == expected


def test_unknown_and_ambiguous_course(store):
    err = call(store, "list_upcoming", course="MATH 101")["error"]
    assert err["code"] == "course_not_found" and sorted(err["courses"]) == ["CTIS 365", "HCIV 101"]
    err = call(store, "list_upcoming", course="c")["error"]
    assert err["code"] == "course_ambiguous" and sorted(err["courses"]) == ["CTIS 365", "HCIV 101"]


def test_upcoming_excludes_removed(store):
    w = standard_world()
    w.assignments = [a for a in w.assignments if a["id"] != 55]
    sync(w, store, at=SYNC_AT + timedelta(minutes=30))
    assert titles(call(store, "list_upcoming")) == ["Quiz 1"]


def test_days_bounds(store):
    for bad in (0, 61, "çok"):
        assert call(store, "list_upcoming", days=bad)["error"]["code"] == "invalid_arguments"


# -- list_course_updates ---------------------------------------------------------------

def test_updates_after_baseline_use_source_dates(store):
    r = call(store, "list_course_updates")
    got = titles(r)
    # Kaynağın tarih verdiği baseline kayıtları: dosyalar (T0) ve duyuru (T0 - 1 gün).
    assert set(got) == {"Week 1 Slides", "Lab Files", "lab1.pdf", "lab1/data.csv", "Midterm room"}
    assert got[-1] == "Midterm room"  # en yeni önce
    # Tarihsiz baseline kayıtları (url, page, ödevler, quiz) listede yok ama sayılıyor.
    assert "6 kaydın" in r["note"]
    assert r["truncated"] is False

    files = {i["untrusted_title"]: i for i in r["items"]}
    assert files["lab1/data.csv"]["untrusted_folder"] == "Lab Files"
    assert files["lab1/data.csv"]["module"] == "file"
    assert files["Midterm room"]["kind"] == "announcement"
    assert files["Midterm room"]["added_local"] == "2025-12-31T03:00+03:00"


def test_updates_window_and_course(store):
    assert "Midterm room" not in titles(call(store, "list_course_updates", days=1))
    assert titles(call(store, "list_course_updates", course="hciv")) == []


def test_updates_after_baseline_use_first_seen(store):
    w = standard_world()
    # Kaynak tarihi çok eski ama derse yeni açılmış dosya: öğrenci için yeni.
    w.contents[101].append(module(9, "resource", "Week 2 Slides", [file_entry("w2.pdf", created=T0 - 100 * DAY)]))
    w.assignments.append(assignment(58, 102, "HW2", T0 + 10 * DAY))
    later = SYNC_AT + timedelta(days=2)
    sync(w, store, at=later)

    r = call(store, "list_course_updates", at=later + timedelta(hours=1), days=1)
    assert titles(r) == ["HW2", "Week 2 Slides"]  # aynı an: sonra eklenen önce
    for it in r["items"]:
        assert it["added_local"] == "2026-01-03T03:00+03:00"


def test_updates_truncated(store):
    up = read.course_updates(store.conn, "2025-12-01T00:00:00Z", "2026-01-02T00:00:00Z", limit=2)
    assert len(up.rows) == 2 and up.truncated
    up = read.course_updates(store.conn, "2025-12-01T00:00:00Z", "2026-01-02T00:00:00Z", limit=5)
    assert len(up.rows) == 5 and not up.truncated


# -- get_item --------------------------------------------------------------------------------

def test_get_item_assignment_body_is_untrusted(store):
    r = call(store, "get_item", id=item_id(store, "assign:55"))
    it = r["item"]
    assert it["untrusted_title"] == "HW1" and it["untrusted_body"] == "Do this"
    assert it["body_truncated"] is False and it["submitted"] is False
    assert "body" not in it and "title" not in it
    assert r["freshness"]["moodle"]["stale"] is False


def test_get_item_folder_lists_files(store):
    it = call(store, "get_item", id=item_id(store, "cm:3"))["item"]
    assert [f["untrusted_title"] for f in it["files"]] == ["lab1.pdf", "lab1/data.csv"]
    assert it["files_total"] == 2


def test_get_item_overdue_and_submitted(store):
    # Teslim edilmiş ödev son tarihi geçse de gecikmiş sayılmaz (madde 2); teslim edilmemiş olan sayılır.
    it = call(store, "get_item", id=item_id(store, "assign:57"))["item"]
    assert it["overdue"] is False and "overdue_by" not in it
    assert it["submitted"] is True and it["submitted_late"] is None   # teslim zamanı fake'te yok
    old = call(store, "get_item", id=item_id(store, "assign:56"))["item"]
    assert old["overdue"] is True and old["overdue_by"] == "30 gün 1 saat"


def test_get_item_long_body_truncated():
    s = Store(connect(":memory:"))
    w = standard_world()
    w.assignments[0]["intro"] = "<p>" + "x" * (BODY_MAX + 500) + "</p>"
    sync(w, s)
    it = call(s, "get_item", id=item_id(s, "assign:55"))["item"]
    assert len(it["untrusted_body"]) == BODY_MAX and it["body_truncated"] is True


def test_get_item_missing(store):
    assert call(store, "get_item", id=99999)["error"]["code"] == "item_not_found"
    assert call(store, "get_item")["error"]["code"] == "invalid_arguments"


# -- tazelik -----------------------------------------------------------------------------------

def test_freshness_fresh_and_stale(store):
    f = call(store, "list_upcoming")["freshness"]["moodle"]
    assert f == {"last_sync_local": "2026-01-01T03:00+03:00", "age_hours": 1.0, "stale": False}
    f = call(store, "list_upcoming", at=SYNC_AT + timedelta(hours=7))["freshness"]["moodle"]
    assert f["stale"] is True and f["age_hours"] == 7.0


def test_freshness_never_synced():
    r = call(Store(connect(":memory:")), "list_upcoming")
    assert r["items"] == []
    f = r["freshness"]["moodle"]
    assert f["last_sync_local"] is None and f["stale"] is True and "odtu sync" in f["note"]


def test_freshness_reports_failed_attempt(store):
    w = standard_world()
    w.failing = {"core_enrol_get_users_courses": "servererror"}
    sync(w, store, at=SYNC_AT + timedelta(minutes=30))
    f = call(store, "list_upcoming")["freshness"]["moodle"]
    assert f["last_sync_local"] == "2026-01-01T03:00+03:00" and f["last_attempt_failed"] is True


# -- yardımcılar -----------------------------------------------------------------------------

@pytest.mark.parametrize("delta,text", [
    (timedelta(minutes=5), "5 dakika"),
    (timedelta(hours=3), "3 saat"),
    (timedelta(hours=3, minutes=15), "3 saat 15 dakika"),
    (timedelta(days=2), "2 gün"),
    (timedelta(days=2, hours=23, minutes=59), "2 gün 23 saat"),
])
def test_humanize(delta, text):
    assert humanize(delta) == text
