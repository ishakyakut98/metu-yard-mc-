"""Değişiklik yakalama (M2): sahte Moodle dünyasında ardışık sync'ler `changes` satırları üretir."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from odtu_asistan.connectors.base import SyncContext
from odtu_asistan.connectors.moodle import MoodleConnector
from odtu_asistan.notify import RecordingNotifier, notify_changes
from odtu_asistan.secrets import MOODLE_TOKEN, MemorySecretStore
from odtu_asistan.services.changes import build_changes, describe_change
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import GradeRecord, ItemRecord, Store
from odtu_asistan.timeutil import to_iso

from .conftest import FAKE_TOKEN, FakeMoodle
from .moodle_world import (
    BASE,
    DAY,
    T0,
    assignment,
    discussion,
    file_entry,
    grade_item,
    standard_world,
)

NOW = datetime.fromtimestamp(T0, UTC)
LATER = NOW + timedelta(hours=2)
TZ = "Europe/Istanbul"


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("odtu_asistan.connectors.moodle_sync.time.sleep", lambda s: None)


@pytest.fixture
def store():
    return Store(connect(":memory:"))


def run(world, store, now):
    fake = FakeMoodle(routes=world.routes())
    with fake.client() as http:
        MoodleConnector(BASE, MemorySecretStore({MOODLE_TOKEN: FAKE_TOKEN}), http).sync(
            SyncContext(store=store, clock=lambda: now))


def changes(store):
    return [dict(r) for r in store.conn.execute("SELECT * FROM changes ORDER BY id")]


def by_kind(store):
    out = {}
    for c in changes(store):
        out.setdefault(c["kind"], []).append(c)
    return out


def test_baseline_records_no_changes(store):
    run(standard_world(), store, NOW)
    assert changes(store) == []
    run(standard_world(), store, LATER)  # aynı veri: yine değişiklik yok
    assert changes(store) == []


def test_due_change_new_items_and_grade(store):
    world = standard_world()
    run(world, store, NOW)
    world.assignments[0]["duedate"] = T0 + 5 * DAY                       # HW1 ertelendi
    world.assignments.append(assignment(58, 101, "HW2", T0 + 10 * DAY))  # yeni ödev
    world.contents[101][2]["contents"].append(file_entry("lab2.pdf", created=T0 + DAY))
    world.discussions[901].append(discussion(3002, "Lab cancelled", "<p>x</p>", T0 + DAY))
    world.grades[101][1] = grade_item(802, "HW1", raw=90.0, cmid=5055)  # not girildi
    run(world, store, LATER)

    kinds = by_kind(store)
    due = kinds["due_changed"][0]
    assert json.loads(due["old"]) == {"due_at": "2026-01-04T00:00:00Z"}
    assert json.loads(due["new"]) == {"due_at": "2026-01-06T00:00:00Z"}
    assert due["at"] == to_iso(LATER) and due["source"] == "moodle" and due["course_id"] is not None
    new_titles = {store.conn.execute("SELECT title FROM items WHERE id = ?", (c["entity_id"],)).fetchone()[0]
                  for c in kinds["new"]}
    assert {"HW2", "lab2.pdf", "Lab cancelled"} <= new_titles
    posted = kinds["grade_posted"][0]
    assert posted["entity"] == "grade" and json.loads(posted["new"])["grade_raw"] == 90.0
    assert all(c["seen_at"] is None and c["notified_at"] is None for c in changes(store))


def test_removed_and_restored(store):
    world = standard_world()
    run(world, store, NOW)
    hw1 = world.assignments.pop(0)
    run(world, store, LATER)
    removed = by_kind(store)["removed"]
    assert len(removed) == 1 and json.loads(removed[0]["old"]) == {"due_at": "2026-01-04T00:00:00Z"}
    world.assignments.insert(0, hw1)
    run(world, store, LATER + timedelta(hours=2))
    assert len(by_kind(store)["restored"]) == 1


def test_dropped_course_emits_removed(store):
    world = standard_world()
    run(world, store, NOW)
    world.courses = world.courses[:1]
    run(world, store, LATER)
    removed = by_kind(store)["removed"]
    assert removed and all(c["entity"] == "item" for c in removed)


def test_status_and_grade_change_fields(store):
    rec = ItemRecord(source="moodle", external_id="assign:1", kind="assignment", title="HW",
                     due_at="2026-01-05T00:00:00Z", status="new", body="a")
    store.upsert_item(rec, "2026-01-01T00:00:00Z", baseline=True)
    store.upsert_item(ItemRecord(**{**rec.__dict__, "status": "submitted", "body": "b"}),
                      "2026-01-02T00:00:00Z", baseline=False)
    [c] = changes(store)
    assert c["kind"] == "updated"
    assert json.loads(c["new"]) == {"fields": ["body", "status"], "status": "submitted"}
    assert json.loads(c["old"]) == {"status": "new"}  # gövde değeri saklanmaz

    g = GradeRecord(source="moodle", external_id="g:1", course_id=None, title="Quiz", grade_raw=7.0,
                    grade_text="7,00")
    store.upsert_grade(g, "2026-01-01T00:00:00Z", baseline=True)
    store.upsert_grade(GradeRecord(**{**g.__dict__, "grade_raw": 9.0, "grade_text": "9,00"}),
                       "2026-01-03T00:00:00Z", baseline=False)
    last = changes(store)[-1]
    assert last["kind"] == "grade_changed"
    assert json.loads(last["old"])["grade"] == "7,00" and json.loads(last["new"])["grade"] == "9,00"


def test_build_changes_importance_and_grouping(store):
    world = standard_world()
    run(world, store, NOW)
    world.assignments[0]["duedate"] = T0 + 5 * DAY
    world.contents[101][2]["contents"].append(file_entry("lab2.pdf", created=T0 + DAY))
    run(world, store, LATER)

    data = build_changes(store, LATER, TZ)
    assert data["total"] == 2 and data["important"] == 1
    [group] = data["groups"]
    assert group["course"] == "CTIS 365"
    first, second = group["items"]
    assert first["important"] and first["change"] == "due_changed"   # önemliler önce
    assert describe_change(first) == "HW1 (ödev): son tarih 04.01 03:00 → 06.01 03:00"
    assert not second["important"] and describe_change(second).startswith("yeni: lab2.pdf")

    with store.transaction():
        store.mark_changes_seen(data["ids"], to_iso(LATER))
    assert build_changes(store, LATER, TZ)["total"] == 0
    assert build_changes(store, LATER, TZ, unseen_only=False)["total"] == 2


def test_removed_past_deadline_is_not_important(store):
    world = standard_world()
    run(world, store, NOW)
    world.assignments = [a for a in world.assignments if a["name"] != "HW0"]  # son tarihi geçmişti
    run(world, store, LATER)
    data = build_changes(store, LATER, TZ)
    assert data["total"] == 1 and data["important"] == 0


# -- bildirim -------------------------------------------------------------------------

def test_notify_groups_and_stamps(store):
    world = standard_world()
    run(world, store, NOW)
    world.assignments[0]["duedate"] = T0 + 5 * DAY
    world.assignments.append(assignment(58, 101, "HW2", T0 + 10 * DAY))
    world.contents[101][2]["contents"].append(file_entry("lab2.pdf", created=T0 + DAY))
    run(world, store, LATER)

    rec = RecordingNotifier()
    assert notify_changes(store, rec, LATER, TZ) == 2
    [(title, body)] = rec.sent
    assert title == "Bilkent: 2 önemli değişiklik"
    assert "CTIS 365 · HW1 (ödev): son tarih" in body and "HW2" in body and "lab2.pdf" not in body
    assert all(c["notified_at"] for c in changes(store))  # önemsiz olan da damgalandı
    assert notify_changes(store, rec, LATER, TZ) == 0 and len(rec.sent) == 1


def test_notify_failure_keeps_unstamped(store):
    world = standard_world()
    run(world, store, NOW)
    world.assignments[0]["duedate"] = T0 + 5 * DAY
    run(world, store, LATER)

    class Broken:
        def send(self, title, body):
            return False

    assert notify_changes(store, Broken(), LATER, TZ) == 0
    assert all(c["notified_at"] is None for c in changes(store))


def test_notify_only_unimportant_sends_nothing(store):
    world = standard_world()
    run(world, store, NOW)
    world.contents[101][2]["contents"].append(file_entry("lab2.pdf", created=T0 + DAY))
    run(world, store, LATER)
    rec = RecordingNotifier()
    assert notify_changes(store, rec, LATER, TZ) == 0
    assert rec.sent == [] and all(c["notified_at"] for c in changes(store))


def test_mac_notifier_passes_text_as_argv(monkeypatch):
    from odtu_asistan import notify

    calls = []

    class Done:
        returncode = 0

    monkeypatch.setattr(notify, "_run", lambda cmd: calls.append(cmd) or Done())
    evil = 'HW" & (do shell script "rm -rf ~") & "'
    assert notify.MacNotifier().send(f"Bilkent\t{evil}", "satır 1\nsatır\x07 2")
    [cmd] = calls
    assert cmd[:3] == ["osascript", "-e", notify._SCRIPT]
    assert evil not in cmd[2] and "argv" in cmd[2]           # betik sabit, metin argüman
    assert cmd[3] == f"Bilkent {evil}" and cmd[4] == "satır 1\nsatır 2"


def test_mac_notifier_clips_long_text(monkeypatch):
    from odtu_asistan import notify

    calls = []
    monkeypatch.setattr(notify, "_run", lambda cmd: calls.append(cmd) or type("R", (), {"returncode": 1})())
    assert notify.MacNotifier().send("t" * 500, "b" * 1000) is False
    assert len(calls[0][3]) == notify.TITLE_MAX and calls[0][3].endswith("…")
    assert len(calls[0][4]) == notify.BODY_MAX


# -- tool'lar ---------------------------------------------------------------------------

def _tool(store, name, at, **args):
    from odtu_asistan.harness.tools import ToolContext
    from odtu_asistan.tools.read import build_registry

    ctx = ToolContext(store=store, clock=lambda: at, tz=TZ)
    return build_registry().call(name, json.dumps(args), ctx)


def test_list_changes_tool_does_not_mark_seen(store):
    world = standard_world()
    run(world, store, NOW)
    world.assignments[0]["duedate"] = T0 + 5 * DAY
    run(world, store, LATER)

    r = _tool(store, "list_changes", LATER, unseen_only=True)
    body = r
    assert body["total"] == 1 and body["important"] == 1 and "ids" not in body
    item = body["groups"][0]["items"][0]
    assert item["change"] == "due_changed" and item["due_new_local"] == "2026-01-06T03:00+03:00"
    assert body["freshness"]["moodle"]["last_sync_local"] == "2026-01-01T05:00+03:00"
    assert store.conn.execute("SELECT seen_at FROM changes").fetchone()[0] is None

    r = _tool(store, "list_changes", LATER, course="HCIV 101")
    body = r
    assert body["total"] == 0 and body["course"] == "HCIV 101"


def test_sync_status_tool(store):
    run(standard_world(), store, NOW)
    r = _tool(store, "sync_status", LATER)
    body = r
    assert body["last_runs"]["moodle"]["ok"] is True and body["last_runs"]["moodle"]["baseline"] is True
    assert body["freshness"]["moodle"]["stale"] is False and "stars" not in body["freshness"]
