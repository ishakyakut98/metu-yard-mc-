"""Adım 4: tam katılımcı listesi (roster) sync'i."""

import json
from datetime import timedelta

import pytest

from odtu_asistan.connectors.moodle_people import parse_roster, person_kind
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store

from .moodle_world import T0, person, standard_world
from .test_moodle_sync import NOW, run


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr("odtu_asistan.connectors.moodle_sync.time.sleep", lambda s: None)


@pytest.fixture
def store():
    return Store(connect(":memory:"))


def people(store):
    return {r["fullname"]: r for r in store.conn.execute("SELECT * FROM people")}


def members(store, code):
    return {r["fullname"]: r for r in store.conn.execute(
        """SELECT p.fullname, m.* FROM course_members m JOIN people p ON p.id = m.person_id
           JOIN courses c ON c.id = m.course_id WHERE c.code = ?""", (code,))}


def test_roster_stored_with_profile_fields(store):
    result, _ = run(standard_world(), store)
    assert result.ok
    got = people(store)
    assert len(got) == 9  # 7 + 2 kişi, kullanıcı dahil
    ayse = got["Prof. Ayşe Hoca"]
    assert ayse["email"] == "ayse@bilkent.test" and ayse["city"] == "Ankara"
    assert ayse["description"] == "Ofis: B-204"  # HTML düz metne
    assert json.loads(ayse["customfields"]) == [{"shortname": "dept", "name": "Bölüm", "value": "CTIS"}]
    assert ayse["lastaccess"] == "2026-01-01T00:00:00Z"
    assert ayse["profile_fetched_at"] is None

    bir = got["SINIF ARKADASI BIR"]
    assert bir["lastaccess"] is None  # 0 = hiç girmedi
    others = {r["shortname"] for r in store.conn.execute(
        "SELECT shortname FROM person_courses WHERE person_id = ?", (bir["id"],))}
    assert others == {"CTIS 365", "MATH 101"}

    m = members(store, "CTIS 365")
    assert m["Prof. Ayşe Hoca"]["kind"] == "kadro" and m["Prof. Ayşe Hoca"]["roles"] == "editingteacher"
    assert m["Ali Asistan"]["kind"] == "kadro" and m["Ali Asistan"]["role_names"] == "TA (editing)"
    assert m["SINIF ARKADASI BIR"]["kind"] == "öğrenci"
    assert json.loads(m["SINIF ARKADASI BIR"]["groups"]) == ["Section 2"]
    assert m["GIZEMLI ROL"]["kind"] == "tanınmayan"
    assert result.counts["members"] == 9


def test_roster_refresh_replaces_members_and_drops_orphans(store):
    world = standard_world()
    run(world, store)
    world.people[101] = [p for p in world.people[101] if p["fullname"] != "SINIF ARKADASI IKI"]
    world.people[101][0]["email"] = "yeni@bilkent.test"
    # 24 saat dolmadan tazelenmez.
    run(world, store, NOW + timedelta(hours=2))
    assert "SINIF ARKADASI IKI" in people(store)
    run(world, store, NOW + timedelta(hours=25))
    got = people(store)
    assert "SINIF ARKADASI IKI" not in got
    assert got["Prof. Ayşe Hoca"]["email"] == "yeni@bilkent.test"
    assert "SINIF ARKADASI IKI" not in members(store, "CTIS 365")


def test_person_in_two_courses_survives_one_course_refresh(store):
    world = standard_world()
    world.people[102].append(person(4, "SINIF ARKADASI BIR", "student"))
    run(world, store)
    world.people[101] = [p for p in world.people[101] if p["id"] != 4]
    run(world, store, NOW + timedelta(hours=25))
    assert "SINIF ARKADASI BIR" in people(store)
    assert "SINIF ARKADASI BIR" not in members(store, "CTIS 365")
    assert "SINIF ARKADASI BIR" in members(store, "HCIV 101")


def test_failed_people_call_keeps_roster(store):
    world = standard_world()
    run(world, store)
    world.failing["core_enrol_get_enrolled_users:101"] = "nopermissions"
    run(world, store, NOW + timedelta(hours=25))
    assert len(members(store, "CTIS 365")) == 7


def test_parse_roster_tolerates_bad_rows_and_dedupes():
    entries = parse_roster([
        person(1, "A", "editingteacher", "student"), person(1, "A", "editingteacher"),
        {"id": 0, "fullname": "yok"}, {"id": 2}, "bozuk",
        {"id": 3, "fullname": "C &amp; D", "roles": [], "lastaccess": T0,
         "customfields": [{"shortname": "x", "value": ""}, "bozuk"]},
    ])
    assert [(e.userid, e.fullname) for e in entries] == [(1, "A"), (3, "C & D")]
    assert entries[1].customfields == () and entries[1].kind == "tanınmayan"


def test_person_kind_prefers_staff():
    assert person_kind(["student", "ta_editing"]) == "kadro"
    assert person_kind(["student", "auditor"]) == "öğrenci"
    assert person_kind(["auditor"]) == "tanınmayan"
    assert person_kind([]) == "tanınmayan"


def test_course_without_roster_is_refreshed_before_24h(store):
    # 0003 migration'ından önce sync edilmiş depo: kadro taze ama roster boş.
    world = standard_world()
    run(world, store)
    store.conn.execute("DELETE FROM course_members")
    _, fake = run(world, store, NOW + timedelta(hours=1))
    assert sorted(f["courseid"] for f in fake.calls("core_enrol_get_enrolled_users")) == ["101", "102"]
    assert len(members(store, "CTIS 365")) == 7
    _, fake = run(world, store, NOW + timedelta(hours=2))
    assert not fake.calls("core_enrol_get_enrolled_users")
