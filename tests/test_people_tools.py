"""Adım 4: search_people, get_person, refresh_person, search_local ve CLI karşılıkları."""

import json
from collections import Counter
from datetime import timedelta

import pytest
from typer.testing import CliRunner

from odtu_asistan.connectors import moodle_live
from odtu_asistan.connectors.moodle import MoodleClient
from odtu_asistan.connectors.moodle_functions import READ_FUNCTIONS
from odtu_asistan.connectors.moodle_live import LIVE_FUNCTIONS, LiveError, LiveMoodle
from odtu_asistan.harness.tools import ToolContext
from odtu_asistan.interfaces import cli
from odtu_asistan.secrets import MOODLE_TOKEN, MemorySecretStore
from odtu_asistan.services.people import snippet
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.text import fold
from odtu_asistan.tools.read import build_registry

from .conftest import FAKE_TOKEN, FakeMoodle
from .harness_world import ASK_AT, SYNC_AT, ctx_at, no_sleep, sync  # noqa: F401
from .moodle_world import BASE, assignment, module, person, standard_world

runner = CliRunner()


@pytest.fixture
def world():
    w = standard_world()
    w.people[101].append(person(9, "Çağrı IŞIK", "student", email="cagri.isik@ug.bilkent.test"))
    w.contents[101].append(module(40, "page", "Proje Raporu Şablonu"))
    w.assignments.append(assignment(70, 101, "Lab 3", int(SYNC_AT.timestamp()) + 86400,
                                    intro="<p>Bu labda <b>Docker Compose</b> kullanılacak.</p>"))
    return w


@pytest.fixture
def store(world):
    s = Store(connect(":memory:"))
    sync(world, s)
    return s


def call(store, name, ctx=None, **args):
    return build_registry().call(name, json.dumps(args), ctx or ctx_at(store, ASK_AT))


def pid(store, name):
    return store.conn.execute("SELECT id FROM people WHERE fullname = ?", (name,)).fetchone()["id"]


# -- fold ----------------------------------------------------------------------------

def test_fold_is_turkish_insensitive():
    assert fold("Çağrı IŞIK") == fold("cagri isik") == "cagri isik"
    assert fold("İSTANBUL") == fold("istanbul")


# -- search_people ---------------------------------------------------------------------

def test_search_people_by_name_turkish_insensitive(store):
    out = call(store, "search_people", query="cagri isik")
    assert out["total"] == 1
    (p,) = out["people"]
    assert p["name"] == "Çağrı IŞIK" and p["email"] == "cagri.isik@ug.bilkent.test" and p["kind"] == "öğrenci"
    assert p["courses"][0]["course"] == "CTIS 365"
    assert "freshness" in out and out["roster_refreshed_local"]


def test_search_people_course_and_role_filters(store):
    out = call(store, "search_people", course="ctis365", role="staff")
    assert [p["name"] for p in out["people"]] == ["Ali Asistan", "Can Okutman", "Prof. Ayşe Hoca"]
    out = call(store, "search_people", course="CTIS 365")
    kinds = [p["kind"] for p in out["people"]]
    assert kinds == sorted(kinds, key=["kadro", "tanınmayan", "öğrenci"].index)  # kadro önce
    me = [p for p in out["people"] if p.get("me")]
    assert [p["name"] for p in me] == ["Deniz Örnek"]
    bir = next(p for p in out["people"] if p["name"] == "SINIF ARKADASI BIR")
    assert bir["courses"][0]["untrusted_groups"] == ["Section 2"]


def test_search_people_requires_some_filter_and_truncates(store, monkeypatch):
    assert call(store, "search_people")["error"]["code"] == "query_required"
    assert call(store, "search_people", course="yok")["error"]["code"] == "course_not_found"
    monkeypatch.setattr("odtu_asistan.store.read.PEOPLE_LIMIT", 3)
    from odtu_asistan.services import people as svc
    out = svc.build_people(store, ASK_AT, "Europe/Istanbul", course=None, kind="öğrenci", limit=3)
    assert out["count"] == 3 and out["truncated"] and out["total"] > 3


# -- get_person ------------------------------------------------------------------------

def test_get_person_full_profile_and_untrusted_fields(store):
    out = call(store, "get_person", id=pid(store, "Prof. Ayşe Hoca"))
    p = out["person"]
    assert p["email"] == "ayse@bilkent.test" and p["city"] == "Ankara"
    assert p["untrusted_description"] == "Ofis: B-204"
    assert p["untrusted_custom_fields"] == [{"name": "Bölüm", "value": "CTIS"}]
    assert p["courses"][0]["roles"] == ["Teacher"]
    assert p["live_profile"] is None
    bir = call(store, "get_person", id=pid(store, "SINIF ARKADASI BIR"))["person"]
    assert bir["other_courses"] == [{"shortname": "MATH 101", "untrusted_name": "MATH 101 Calculus"}]
    assert call(store, "get_person", id=9999)["error"]["code"] == "person_not_found"


# -- refresh_person (kural 2a) ----------------------------------------------------------

def live_ctx(store, world):
    fake = FakeMoodle(routes=world.routes())
    http = fake.client()
    live = LiveMoodle(MoodleClient(BASE, http, token=FAKE_TOKEN), store, clock=lambda: ASK_AT)
    return ToolContext(store=store, clock=lambda: ASK_AT, tz="Europe/Istanbul", live=live), fake


def test_refresh_person_calls_only_live_functions_and_stores(store, world):
    world.profiles[1] = {"timezone": "Europe/Istanbul", "suspended": False,
                         "customfields": [{"shortname": "dept", "name": "Bölüm", "value": "CTIS",
                                           "displayvalue": "Bilgisayar Teknolojisi"}]}
    world.online[1] = True
    ctx, fake = live_ctx(store, world)
    out = call(store, "refresh_person", ctx, id=pid(store, "Prof. Ayşe Hoca"))
    p = out["person"]
    assert p["live_profile"]["online"] is True and p["live_profile"]["timezone"] == "Europe/Istanbul"
    assert p["live_profile"]["profile_url"].endswith("id=1")
    assert p["untrusted_custom_fields"] == [{"name": "Bölüm", "value": "Bilgisayar Teknolojisi"}]
    called = Counter(fake.form(r)["wsfunction"] for r in fake.requests)
    assert called == Counter({"core_user_get_course_user_profiles": 1, "core_message_get_member_info": 1})
    (prof,) = fake.calls("core_user_get_course_user_profiles")
    assert prof["userlist[0][userid]"] == "1" and prof["userlist[0][courseid]"] == "101"
    (info,) = fake.calls("core_message_get_member_info")
    assert info["referenceuserid"] == "4242"


def test_refresh_person_budget_unknown_and_unavailable(store, world, monkeypatch):
    monkeypatch.setattr(moodle_live, "MAX_REFRESHES", 2)
    ctx, fake = live_ctx(store, world)
    ali = pid(store, "Ali Asistan")
    assert "person" in call(store, "refresh_person", ctx, id=ali)
    assert call(store, "refresh_person", ctx, id=9999)["error"]["code"] == "person_not_found"
    assert "person" in call(store, "refresh_person", ctx, id=ali)
    assert call(store, "refresh_person", ctx, id=ali)["error"]["code"] == "live_budget"
    assert len(fake.calls("core_user_get_course_user_profiles")) == 2
    # Canlı bağlam yoksa tool depoya yönlendirir.
    assert call(store, "refresh_person", id=ali)["error"]["code"] == "live_unavailable"


def test_refresh_person_moodle_error_is_clean_and_member_info_optional(store, world):
    ctx, _ = live_ctx(store, world)
    world.failing["core_message_get_member_info"] = "nopermissions"
    ctx, _ = live_ctx(store, world)
    out = call(store, "refresh_person", ctx, id=pid(store, "Ali Asistan"))
    assert out["person"]["live_profile"]["online"] is None
    world.failing["core_user_get_course_user_profiles"] = "nopermissions"
    ctx, _ = live_ctx(store, world)
    err = call(store, "refresh_person", ctx, id=pid(store, "Ali Asistan"))["error"]
    assert err["code"] == "moodle_error" and "nopermissions" in err["message"]


def test_live_functions_are_a_readable_subset(store, world, monkeypatch):
    assert LIVE_FUNCTIONS <= READ_FUNCTIONS
    assert LIVE_FUNCTIONS == {"core_user_get_course_user_profiles", "core_message_get_member_info",
                              "core_course_get_contents", "mod_assign_get_assignments",
                              "mod_assign_get_submission_status"}
    # Liste çağrı anında okunur: daraltılınca istek gitmez.
    monkeypatch.setattr(moodle_live, "LIVE_FUNCTIONS", frozenset({"core_message_get_member_info"}))
    ctx, fake = live_ctx(store, world)
    with pytest.raises(LiveError) as exc:
        ctx.live.refresh_person(pid(store, "Ali Asistan"))
    assert exc.value.code == "not_live" and not fake.requests


# -- search_local ------------------------------------------------------------------------

def test_search_local_items_and_people(store):
    out = call(store, "search_local", query="docker compose")
    (it,) = out["items"]["items"]
    assert it["untrusted_title"] == "Lab 3" and "Docker Compose" in it["untrusted_snippet"]
    out = call(store, "search_local", query="proje raporu", course="CTIS 365")
    assert [i["untrusted_title"] for i in out["items"]["items"]] == ["Proje Raporu Şablonu"]
    out = call(store, "search_local", query="asistan")
    assert [p["name"] for p in out["people"]["people"]] == ["Ali Asistan"]
    assert "Moodle" in out["note"]
    assert call(store, "search_local", query="x")["error"]["code"] == "invalid_arguments"


def test_snippet_maps_folded_match_to_original_text():
    body = "Giriş. " + "x" * 200 + " Çalışma ÖDEVİ burada."
    s = snippet(body, "odevi")
    assert "ÖDEVİ" in s and s.startswith("…")
    assert snippet("abc", "zzz") is None and snippet(None, "a") is None


# -- CLI ---------------------------------------------------------------------------------

@pytest.fixture
def cli_env(isolated_home, monkeypatch, world):
    monkeypatch.setattr(cli, "utc_now", lambda: ASK_AT)
    s = Store(connect(isolated_home / "data.db"))
    sync(world, s, at=SYNC_AT)
    return s


def test_cli_people_course_staff(cli_env):
    result = runner.invoke(cli.app, ["people", "ctis365", "--role", "kadro"])
    assert result.exit_code == 0, result.output
    assert "Prof. Ayşe Hoca <ayse@bilkent.test>" in result.output
    assert "SINIF ARKADASI" not in result.output
    assert runner.invoke(cli.app, ["people"]).exit_code == 1
    assert runner.invoke(cli.app, ["people", "--role", "x"]).exit_code == 1


def test_cli_person_by_name_ambiguous_and_refresh(cli_env, monkeypatch, world):
    result = runner.invoke(cli.app, ["person", "ayse hoca"])
    assert result.exit_code == 0, result.output
    assert "Ofis: B-204" in result.output and "--refresh" in result.output

    result = runner.invoke(cli.app, ["person", "sinif arkadasi"])
    assert result.exit_code == 1 and "id ile seçin" in result.output

    assert runner.invoke(cli.app, ["person", "ali", "--refresh"]).exit_code == 1  # token yok

    world.online[2] = True
    fake = FakeMoodle(routes=world.routes())
    monkeypatch.setattr(cli, "_secret_store", lambda: MemorySecretStore({MOODLE_TOKEN: FAKE_TOKEN}))
    monkeypatch.setattr(cli, "_http_client", lambda: fake.client())
    result = runner.invoke(cli.app, ["person", str(pid(cli_env, "Ali Asistan")), "--refresh"])
    assert result.exit_code == 0, result.output
    assert "Moodle'dan tazelendi" in result.output and "çevrimiçi" in result.output
    assert FAKE_TOKEN not in result.output
    assert len(fake.requests) == 2


def test_cli_search(cli_env):
    result = runner.invoke(cli.app, ["search", "docker"])
    assert result.exit_code == 0, result.output
    assert "Lab 3" in result.output and "Docker Compose" in result.output
    assert runner.invoke(cli.app, ["search", "x"]).exit_code == 1


def test_ask_has_no_live_context_without_token(cli_env):
    # conftest'teki boş keychain: canlı yol kurulmaz.
    assert cli._live_moodle(cli.load_settings(), cli_env, None) is None  # type: ignore[arg-type]


def test_refresh_after_roster_change_keeps_profile_columns(store, world):
    ctx, _ = live_ctx(store, world)
    ali = pid(store, "Ali Asistan")
    call(store, "refresh_person", ctx, id=ali)
    sync(world, store, at=SYNC_AT + timedelta(hours=25))
    row = store.conn.execute("SELECT profile_fetched_at, online FROM people WHERE id = ?", (ali,)).fetchone()
    assert row["profile_fetched_at"] is not None and row["online"] == 0
