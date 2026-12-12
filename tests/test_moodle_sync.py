import json
import subprocess
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest

from odtu_asistan.connectors.base import SyncContext
from odtu_asistan.connectors.moodle import MoodleConnector
from odtu_asistan.connectors.moodle_functions import READ_FUNCTIONS
from odtu_asistan.connectors.moodle_people import ENROLLED_USERFIELDS
from odtu_asistan.secrets import MOODLE_TOKEN, MemorySecretStore
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store

from .conftest import FAKE_TOKEN, FakeMoodle
from .moodle_world import (
    BASE,
    DAY,
    T0,
    discussion,
    file_entry,
    module,
    standard_world,
)

NOW = datetime.fromtimestamp(T0, UTC)


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("odtu_asistan.connectors.moodle_sync.time.sleep", lambda s: None)


@pytest.fixture
def store():
    return Store(connect(":memory:"))


def run(world, store, now=NOW):
    fake = FakeMoodle(routes=world.routes())
    with fake.client() as http:
        conn = MoodleConnector(BASE, MemorySecretStore({MOODLE_TOKEN: FAKE_TOKEN}), http)
        result = conn.sync(SyncContext(store=store, clock=lambda: now))
    return result, fake


def items(store, **where):
    sql = "SELECT * FROM items"
    if where:
        sql += " WHERE " + " AND ".join(f"{k} = ?" for k in where)
    return {r["external_id"]: r for r in store.conn.execute(sql, tuple(where.values()))}


def active(store):
    return {k for k, r in items(store).items() if r["removed_at"] is None}


# -- baseline ----------------------------------------------------------------

def test_baseline_sync_records(store):
    result, _ = run(standard_world(), store)
    assert result.ok and result.baseline
    assert result.counts["new"] == 11

    got = items(store)
    assert set(got) == {
        "cm:2", "cm:3", "cm:3:file:/lab1.pdf", "cm:3:file:/lab1/data.csv", "cm:4", "cm:20",
        "assign:55", "assign:56", "assign:57", "quiz:77", "forum:901:discussion:3001",
    }
    # İçerikten assign/quiz/forum modülleri tekrar üretilmez; görünmez modül alınmaz.
    assert "cm:1" not in got and "cm:5" not in got and "cm:6" not in got
    assert "cm:8" not in got  # subsection yalnızca kap
    assert all(r["baseline"] == 1 for r in got.values())

    folder_id = got["cm:3"]["id"]
    assert got["cm:3:file:/lab1/data.csv"]["parent_id"] == folder_id
    assert got["cm:3:file:/lab1/data.csv"]["module"] == "file"
    assert got["cm:3:file:/lab1/data.csv"]["title"] == "lab1/data.csv"
    assert got["cm:2"]["module"] == "resource"
    assert got["cm:2"]["source_created_at"] == "2026-01-01T00:00:00Z"
    assert got["cm:4"]["source_created_at"] is None  # Moodle zaman vermiyor

    hw = got["assign:55"]
    assert hw["due_at"] == "2026-01-04T00:00:00Z"
    assert hw["body"] == "Do this"  # HTML düz metne çevrildi
    assert hw["status"] == "draft"
    assert got["assign:56"]["status"] is None  # 30 gün önce geçmiş: durum sorulmadı
    assert got["assign:57"]["status"] == "submitted"
    assert got["quiz:77"]["due_at"] == "2026-01-03T00:00:00Z"
    assert got["quiz:77"]["opens_at"] == "2026-01-02T00:00:00Z"
    ann = got["forum:901:discussion:3001"]
    assert ann["kind"] == "announcement" and ann["title"] == "Midterm room"
    assert ann["url"] == f"{BASE}/mod/forum/discuss.php?d=3001"


def test_all_times_stored_as_utc_iso(store):
    run(standard_world(), store)
    for r in store.conn.execute("SELECT due_at, opens_at, source_created_at, first_seen FROM items"):
        for v in r:
            assert v is None or (v.endswith("Z") and len(v) == 20), v


def test_courses_and_aliases(store):
    result, _ = run(standard_world(), store)
    codes = [r["code"] for r in store.conn.execute("SELECT code FROM courses ORDER BY code")]
    assert codes == ["CTIS 365", "HCIV 101"]
    aliases = {r["external_name"] for r in store.conn.execute("SELECT external_name FROM course_aliases")}
    assert aliases == {"CTIS 365 (All Sections)", "HCIV 101 (T. Örnek)"}
    assert result.per_course["CTIS 365"]["assignment"] == 2
    assert result.per_course["CTIS 365"]["resource/file"] == 2


# -- istek bütçesi -------------------------------------------------------------

def test_request_budget_exact(store):
    world = standard_world()
    result, fake = run(world, store)
    called = Counter(fake.form(r)["wsfunction"] for r in fake.requests if r.url.path.endswith("server.php"))
    files = [r for r in fake.requests if "/webservice/pluginfile.php/" in r.url.path]
    assert len(files) == 3                         # içerik indeksi: klasör/dosya modüllerindeki 3 dosya
    assert called == Counter({
        "core_webservice_get_site_info": 1,      # yalnızca ilk sync (userid)
        "core_enrol_get_users_courses": 1,
        "core_course_get_contents": 2,            # ders başına
        "mod_assign_get_assignments": 1,          # tüm dersler tek istek
        "mod_assign_get_submission_status": 2,    # yalnızca 55 (gelecek) ve 57 (5 gün önce)
        "mod_forum_get_forums_by_courses": 1,
        "mod_forum_get_forum_discussions": 2,     # yalnızca duyuru forumları
        "mod_quiz_get_quizzes_by_courses": 1,
        "gradereport_user_get_grade_items": 2,    # ders başına
        "core_enrol_get_enrolled_users": 2,       # ders başına, kadro 24 saatten eskiyse
        "core_group_get_course_user_groups": 1,   # tek istekte tüm derslerim
    })
    assert result.requests == sum(called.values()) + len(files)
    assert set(called) <= READ_FUNCTIONS
    statuses = sorted(int(f["assignid"]) for f in fake.calls("mod_assign_get_submission_status"))
    assert statuses == [55, 57]
    # Katılımcılardan ROSTER_FIELDS istenir; gruplar courseid=0 ile.
    for form in fake.calls("core_enrol_get_enrolled_users"):
        assert form["options[0][name]"] == "userfields"
        assert form["options[0][value]"] == ENROLLED_USERFIELDS["value"]
    assert fake.calls("core_group_get_course_user_groups")[0]["courseid"] == "0"

    # İkinci sync'te userid önbellekte (site_info yok), kadro taze (katılımcı ve grup yok).
    result2, fake2 = run(world, store, NOW + timedelta(hours=2))
    called2 = {fake2.form(r)["wsfunction"] for r in fake2.requests}
    assert "core_webservice_get_site_info" not in called2
    assert "core_enrol_get_enrolled_users" not in called2
    assert "core_group_get_course_user_groups" not in called2
    assert result2.requests == sum(called.values()) - 1 - 2 - 1

    # 24 saat sonra kadro yeniden çekilir.
    _, fake3 = run(world, store, NOW + timedelta(hours=25))
    assert len(fake3.calls("core_enrol_get_enrolled_users")) == 2
    assert len(fake3.calls("core_group_get_course_user_groups")) == 1


def test_status_window_boundary(store):
    world = standard_world()
    world.assignments[1]["duedate"] = T0 - 14 * DAY      # tam 14 gün: dahil
    world.assignments[2]["duedate"] = T0 - 14 * DAY - 1  # 14 günden eski: hariç
    world.assignments[0]["duedate"] = 0                   # son tarih yok: hariç
    _, fake = run(world, store)
    assert [int(f["assignid"]) for f in fake.calls("mod_assign_get_submission_status")] == [56]


# -- artımlı sync ----------------------------------------------------------------

def test_second_sync_new_file_in_folder(store):
    world = standard_world()
    run(world, store)
    later = NOW + timedelta(days=2)
    world.contents[101][2]["contents"].append(file_entry("lab2.pdf", created=T0 + 2 * DAY))
    result, _ = run(world, store, later)
    assert not result.baseline
    assert result.counts["new"] == 1
    new = items(store)["cm:3:file:/lab2.pdf"]
    assert new["first_seen"] == "2026-01-03T00:00:00Z"
    assert new["baseline"] == 0
    assert new["parent_id"] == items(store)["cm:3"]["id"]
    assert new["source_created_at"] == "2026-01-03T00:00:00Z"


def test_due_date_change_updates(store):
    world = standard_world()
    run(world, store)
    world.assignments[0]["duedate"] = T0 + 5 * DAY
    result, _ = run(world, store, NOW + timedelta(hours=1))
    assert result.counts["updated"] >= 1
    assert items(store)["assign:55"]["due_at"] == "2026-01-06T00:00:00Z"


def test_new_course_mid_semester_is_its_own_baseline(store):
    world = standard_world()
    run(world, store)
    from .moodle_world import course
    world.courses.append(course(103, "MATH 230", "MATH 230"))
    world.contents[103] = [module(40, "resource", "Old notes", [file_entry("old.pdf")])]
    run(world, store, NOW + timedelta(days=1))
    assert items(store)["cm:40"]["baseline"] == 1
    assert items(store)["cm:40"]["course_id"] is not None


def test_removed_and_restored(store):
    world = standard_world()
    run(world, store)
    del world.contents[101][1]  # Week 1 Slides kaldırıldı
    result, _ = run(world, store, NOW + timedelta(hours=1))
    assert items(store)["cm:2"]["removed_at"] == "2026-01-01T01:00:00Z"
    assert result.counts["removed"] == 1


# -- çağrı bazında silinme ------------------------------------------------------

def test_assignment_call_failure_keeps_assignments_but_removes_files(store):
    world = standard_world()
    run(world, store)
    world.failing["mod_assign_get_assignments"] = "accessexception"
    world.assignments = []                 # bu yanıt hiç görülmeyecek
    del world.contents[101][1]             # içerik çağrısı başarılı: dosya düşmeli
    result, _ = run(world, store, NOW + timedelta(hours=1))
    assert not result.ok
    assert "mod_assign_get_assignments:accessexception" in result.errors
    act = active(store)
    assert {"assign:55", "assign:56", "assign:57"} <= act
    assert "cm:2" not in act


def test_quiz_call_failure_keeps_quizzes(store):
    world = standard_world()
    run(world, store)
    world.failing["mod_quiz_get_quizzes_by_courses"] = "x"
    world.quizzes = []
    run(world, store, NOW + timedelta(hours=1))
    assert "quiz:77" in active(store)
    # Başarılı çağrıda ise silinir.
    del world.failing["mod_quiz_get_quizzes_by_courses"]
    run(world, store, NOW + timedelta(hours=2))
    assert "quiz:77" not in active(store)


def test_forum_list_failure_keeps_announcements(store):
    world = standard_world()
    run(world, store)
    world.failing["mod_forum_get_forums_by_courses"] = "x"
    world.discussions[901] = []
    _, fake = run(world, store, NOW + timedelta(hours=1))
    assert "forum:901:discussion:3001" in active(store)
    assert fake.calls("mod_forum_get_forum_discussions") == []


def test_discussions_failure_for_one_forum_keeps_its_announcements(store):
    world = standard_world()
    world.discussions[903] = [discussion(4001, "Welcome", "Hi", T0 - 2 * DAY)]
    run(world, store)
    world.failing["mod_forum_get_forum_discussions:901"] = "x"
    world.discussions = {901: [], 903: []}
    run(world, store, NOW + timedelta(hours=1))
    act = active(store)
    assert "forum:901:discussion:3001" in act       # çağrısı başarısız: dokunulmadı
    assert "forum:903:discussion:4001" not in act   # çağrısı başarılı: silindi


def test_news_forum_gone_from_list_removes_its_announcements(store):
    world = standard_world()
    run(world, store)
    world.forums = [f for f in world.forums if f["id"] != 901]
    run(world, store, NOW + timedelta(hours=1))
    assert "forum:901:discussion:3001" not in active(store)


def test_full_discussion_page_does_not_remove(store, monkeypatch):
    monkeypatch.setattr("odtu_asistan.connectors.moodle_sync.DISCUSSIONS_PER_PAGE", 1)
    world = standard_world()
    run(world, store)
    world.discussions[901] = [discussion(3002, "Newer", "x", T0)]  # sayfa dolu, eskisi görünmedi
    run(world, store, NOW + timedelta(hours=1))
    assert {"forum:901:discussion:3001", "forum:901:discussion:3002"} <= active(store)


def test_one_course_contents_failure_isolated(store):
    world = standard_world()
    run(world, store)
    world.failing["core_course_get_contents:101"] = "x"
    world.contents[101] = []
    world.contents[102] = []
    run(world, store, NOW + timedelta(hours=1))
    act = active(store)
    assert {"cm:2", "cm:3", "cm:3:file:/lab1.pdf", "cm:4"} <= act  # başarısız ders korunur
    assert "cm:20" not in act                                     # başarılı derste silinir


def test_enrol_failure_writes_nothing(store):
    world = standard_world()
    run(world, store)
    before = {k: r["removed_at"] for k, r in items(store).items()}
    world.failing["core_enrol_get_users_courses"] = "x"
    world.contents = {}
    world.assignments = []
    result, fake = run(world, store, NOW + timedelta(hours=1))
    assert not result.ok
    assert {k: r["removed_at"] for k, r in items(store).items()} == before
    assert len(fake.requests) == 1  # ders listesi yoksa başka istek atılmaz
    run_row = store.last_run("moodle")
    assert run_row["ok"] == 0 and "core_enrol_get_users_courses:x" in run_row["error"]


def test_dropped_course_items_removed(store):
    world = standard_world()
    run(world, store)
    world.courses = world.courses[:1]  # HCIV 101 bırakıldı
    run(world, store, NOW + timedelta(hours=1))
    act = active(store)
    assert "cm:20" not in act and "assign:57" not in act and "quiz:77" not in act
    assert "assign:55" in act


# -- kurallar -----------------------------------------------------------------------

def test_sync_does_not_import_harness():
    # Temiz bir süreçte: aynı test oturumunda cli (harness'ı import eder) yüklenmiş olabilir.
    code = (
        "import sys\n"
        "import odtu_asistan.connectors.moodle_sync, odtu_asistan.store.repo, "
        "odtu_asistan.store.read\n"
        "bad = [m for m in sys.modules if m.startswith(('odtu_asistan.harness', "
        "'odtu_asistan.tools', 'odtu_asistan.interfaces'))]\n"
        "assert not bad, bad\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


def test_sync_run_record_has_no_content(store):
    run(standard_world(), store)
    row = store.last_run("moodle")
    assert row["ok"] == 1 and row["baseline"] == 1 and row["requests"] == 19
    counts = json.loads(row["counts"])
    assert counts["new"] == 11
    assert "Midterm" not in row["counts"]
