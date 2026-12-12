from collections import Counter

from typer.testing import CliRunner

from odtu_asistan.connectors.moodle_functions import READ_FUNCTIONS
from odtu_asistan.connectors.moodle_people_probe import PROBE_FUNCTIONS
from odtu_asistan.interfaces import cli
from odtu_asistan.secrets import MOODLE_TOKEN, MemorySecretStore

from .conftest import FAKE_TOKEN, FakeMoodle, load_fixture
from .test_cli_setup_doctor import CONTENT_MARKERS, assert_no_secrets, full_routes

runner = CliRunner()

SELF_ID = load_fixture("site_info.json")["userid"]


def _user(uid, name, role, **extra):
    return {"id": uid, "fullname": name, "email": f"{name.lower()}@SECRETMAIL.example",
            "roles": [{"roleid": 1, "shortname": role, "name": role}], **extra}


def _routes(*, functions=PROBE_FUNCTIONS, search_error=None):
    routes = full_routes()
    info = load_fixture("site_info.json")
    info["functions"] = info["functions"] + [{"name": f, "version": "1"} for f in functions]
    routes["core_webservice_get_site_info"] = info
    routes["core_enrol_get_enrolled_users"] = [
        _user(SELF_ID, "SECRETME", "student"),
        _user(60, "SECRETTEACHER", "editingteacher", description="SECRETBIO"),
        _user(61, "SECRETCLASSMATE", "student", city="SECRETCITY",
              customfields=[{"type": "text", "value": "SECRETCUSTOM", "name": "Dept", "shortname": "dept"}]),
    ]
    routes["core_user_get_course_user_profiles"] = lambda form: [
        _user(int(form[f"userlist[{i}][userid]"]), f"SECRETPROFILE{i}", "student")
        for i in range(3) if f"userlist[{i}][userid]" in form]
    routes["core_message_get_member_info"] = [
        {"id": 60, "fullname": "SECRETTEACHER", "isonline": None, "showonlinestatus": False}]
    routes["core_enrol_search_users"] = [_user(61, "SECRETCLASSMATE", "student")]
    routes["core_search_get_search_areas_list"] = {"areas": [{"id": "mod_forum-post", "name": "SECRETAREA"}],
                                                   "warnings": []}
    if search_error:
        routes["core_search_get_results"] = {"exception": "moodle_exception", "errorcode": search_error,
                                             "message": "x"}
    else:
        routes["core_search_get_results"] = {"totalcount": 1, "warnings": [], "results": [
            {"itemid": 1, "componentname": "mod_forum", "areaname": "post", "title": "SECRETHIT",
             "content": "<b>SECRETSNIPPET</b>", "docurl": "https://x/SECRETURL", "courseurl": "https://x"}]}
    return routes


def _run(monkeypatch, routes):
    fake = FakeMoodle(routes=routes)
    monkeypatch.setattr(cli, "_secret_store", lambda: MemorySecretStore({MOODLE_TOKEN: FAKE_TOKEN}))
    monkeypatch.setattr(cli, "_http_client", lambda: fake.client())
    monkeypatch.setattr("odtu_asistan.connectors.moodle_people_probe.time.sleep", lambda s: None)
    result = runner.invoke(cli.app, ["doctor", "--people"])
    return fake, result


def test_people_probe_budget_buckets_and_no_values(monkeypatch, caplog):
    fake, result = _run(monkeypatch, _routes())
    assert result.exit_code == 0, result.output

    called = Counter(fake.form(r)["wsfunction"] for r in fake.requests)
    courses = load_fixture("users_courses.json")
    assert called == Counter({
        "core_webservice_get_site_info": 1,
        "core_enrol_get_users_courses": 1,
        "core_enrol_get_enrolled_users": len(courses),
        "core_user_get_course_user_profiles": 1,
        "core_message_get_member_info": 1,
        "core_enrol_search_users": 1,
        "core_search_get_search_areas_list": 1,
        "core_search_get_results": 1,
    })
    assert set(called) <= READ_FUNCTIONS

    # Tüm alanlar istenir: userfields seçeneği gönderilmez.
    for form in fake.calls("core_enrol_get_enrolled_users"):
        assert not any(k.startswith("options") for k in form)
    # Profil: ben + bir kadro + bir öğrenci, tek istekte.
    (prof,) = fake.calls("core_user_get_course_user_profiles")
    assert {prof["userlist[0][userid]"], prof["userlist[1][userid]"], prof["userlist[2][userid]"]} == \
        {str(SELF_ID), "60", "61"}
    (search,) = fake.calls("core_search_get_results")
    assert search["filters[courseids][0]"] == "101" and search["filters[courseids][1]"] == "102"

    out = result.output
    assert f"toplam istek: {1 + len(courses) + 5}" in out  # site_info hariç
    assert "[kadro]" in out and "[öğrenci]" in out and "[ben]" in out
    assert "email: str" in out and "customfields: list[object]" in out
    for marker in (*CONTENT_MARKERS, "SECRETME", "SECRETTEACHER", "SECRETCLASSMATE", "SECRETMAIL", "SECRETBIO",
                   "SECRETCITY", "SECRETCUSTOM", "SECRETPROFILE", "SECRETAREA", "SECRETHIT", "SECRETSNIPPET",
                   "SECRETURL", "Dept"):
        assert marker not in out, marker
        assert marker not in caplog.text, marker
    assert_no_secrets(out, caplog)


def test_people_probe_reports_disabled_search_and_missing_functions(monkeypatch):
    fake, result = _run(monkeypatch, _routes(functions=(f for f in PROBE_FUNCTIONS
                                                         if f != "core_message_get_member_info"),
                                             search_error="globalsearchdisabled"))
    assert result.exit_code == 0, result.output
    assert not fake.calls("core_message_get_member_info")
    assert "core_message_get_member_info  (atlandı: token'da yok)" in result.output
    assert "globalsearchdisabled×1" in result.output
