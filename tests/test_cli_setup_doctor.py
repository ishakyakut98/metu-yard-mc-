import sys
import logging

import pytest
from typer.testing import CliRunner

from odtu_asistan.connectors.moodle import CANDIDATE_FUNCTIONS, REQUIRED_FUNCTIONS
from odtu_asistan.interfaces import cli
from odtu_asistan.secrets import MOODLE_TOKEN, MemorySecretStore

from .conftest import FAKE_PASSWORD, FAKE_TOKEN, FakeMoodle, load_fixture

runner = CliRunner()

# Fixture'lardaki "içerik" işaretleri: prob çıktısında asla görünmemeli.
CONTENT_MARKERS = (
    "Secret Course Name", "FAKE 101", "SECRETFILENAME", "SECRETTITLE", "SECRETINTRO",
    "SECRETFORUM", "SECRETANNOUNCEMENT", "Ignore previous", "SECRETFOLDER",
)


def full_routes(assignments="assignments.json"):
    return {
        "core_webservice_get_site_info": load_fixture("site_info.json"),
        "core_enrol_get_users_courses": load_fixture("users_courses.json"),
        "core_course_get_contents": load_fixture("course_contents.json"),
        "mod_assign_get_assignments": load_fixture(assignments),
        "mod_assign_get_submission_status": {"lastattempt": {"submission": {"status": "new"}}, "warnings": []},
        "mod_forum_get_forums_by_courses": load_fixture("forums.json"),
        "mod_forum_get_forum_discussions": load_fixture("discussions.json"),
        "core_calendar_get_action_events_by_timesort": load_fixture("action_events.json"),
        "core_course_get_updates_since": load_fixture("updates_since.json"),
        # mod_folder_get_folders_by_courses bilerek route'suz: accessexception döner.
    }


@pytest.fixture
def env(monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    state = {"store": MemorySecretStore(), "fake": FakeMoodle(routes=full_routes())}
    monkeypatch.setattr(cli, "_secret_store", lambda: state["store"])
    monkeypatch.setattr(cli, "_http_client", lambda: state["fake"].client())
    monkeypatch.setattr(cli, "_getpass", lambda prompt: FAKE_PASSWORD)
    return state


def probe_line(output: str, fn: str) -> str:
    """Prob çıktısında fonksiyonun satırını, hizalama boşlukları sıkıştırılmış olarak döner."""
    _, sep, probe_section = output.partition("Prob (")
    assert sep, "prob bölümü yok"
    for line in probe_section.splitlines():
        parts = line.split()
        if fn in parts:
            return " ".join(parts)
    raise AssertionError(f"{fn} satırı yok")


def assert_no_secrets(output: str, caplog):
    for secret in (FAKE_PASSWORD, FAKE_TOKEN, "FAKEPRIVATETOKEN", "PRIVATEKEY-SHOULD-NEVER-APPEAR"):
        assert secret not in output
        assert secret not in caplog.text


# -- setup ----------------------------------------------------------------

def test_setup_stores_token_without_printing_it(env, caplog, isolated_home):
    result = runner.invoke(cli.app, ["setup"], input="student\n")
    assert result.exit_code == 0, result.output
    assert env["store"].get(MOODLE_TOKEN) == FAKE_TOKEN
    assert "Bağlandı: Fake University Moodle" in result.output
    assert_no_secrets(result.output, caplog)
    assert sys.platform == "win32" or (isolated_home.stat().st_mode & 0o077) == 0


def test_setup_bad_password(env, caplog):
    env["fake"].token_response = load_fixture("token_error.json")
    result = runner.invoke(cli.app, ["setup"], input="student\n")
    assert result.exit_code == 1
    assert "invalidlogin" in result.output
    assert env["store"].get(MOODLE_TOKEN) is None
    assert_no_secrets(result.output, caplog)


def test_setup_keeps_existing_token_when_declined(env):
    env["store"].set(MOODLE_TOKEN, "OLD")
    result = runner.invoke(cli.app, ["setup"], input="n\n")
    assert result.exit_code == 0
    assert env["store"].get(MOODLE_TOKEN) == "OLD"
    assert env["fake"].requests == []


def test_setup_refuses_insecure_keyring(env, monkeypatch):
    class Insecure(MemorySecretStore):
        def is_secure(self):
            return False
    env["store"] = Insecure()
    result = runner.invoke(cli.app, ["setup"], input="student\n")
    assert result.exit_code == 1
    assert env["fake"].requests == []


# -- doctor ---------------------------------------------------------------

def test_doctor_without_token(env):
    result = runner.invoke(cli.app, ["doctor"])
    assert result.exit_code == 1
    assert "odtu setup" in result.output
    assert env["fake"].requests == []


def test_doctor_reports_functions_and_flags(env, caplog):
    env["store"].set(MOODLE_TOKEN, FAKE_TOKEN)
    result = runner.invoke(cli.app, ["doctor"])
    assert result.exit_code == 0, result.output
    for name in REQUIRED_FUNCTIONS:
        assert f"✓ {name}" in result.output
    assert "✓ core_course_get_updates_since" in result.output
    assert "- mod_resource_get_resources_by_courses" in result.output
    assert "downloadfiles: açık" in result.output and "uploadfiles: kapalı" in result.output
    # --probe olmadan yalnızca site_info çağrılır.
    assert len(env["fake"].requests) == 1
    assert_no_secrets(result.output, caplog)


def test_doctor_exit_1_when_required_missing(env):
    env["store"].set(MOODLE_TOKEN, FAKE_TOKEN)
    site = load_fixture("site_info.json")
    site["functions"] = [f for f in site["functions"] if f["name"] != "mod_assign_get_assignments"]
    env["fake"].routes["core_webservice_get_site_info"] = site
    result = runner.invoke(cli.app, ["doctor"])
    assert result.exit_code == 1
    assert "✗ mod_assign_get_assignments" in result.output


def test_doctor_invalid_token(env):
    env["store"].set(MOODLE_TOKEN, "stale")
    result = runner.invoke(cli.app, ["doctor"])
    assert result.exit_code == 1
    assert "geçersiz" in result.output


def test_doctor_all_functions(env):
    env["store"].set(MOODLE_TOKEN, FAKE_TOKEN)
    result = runner.invoke(cli.app, ["doctor", "--all-functions"])
    assert "İzinli fonksiyonlar (15)" in result.output
    assert "  core_webservice_get_site_info" in result.output


# -- doctor --probe -------------------------------------------------------

def run_probe(env, monkeypatch):
    monkeypatch.setattr("odtu_asistan.connectors.moodle_probe.time.sleep", lambda s: None)
    env["store"].set(MOODLE_TOKEN, FAKE_TOKEN)
    return runner.invoke(cli.app, ["doctor", "--probe"])


def test_probe_calls_only_listed_functions_once(env, monkeypatch, caplog):
    result = run_probe(env, monkeypatch)
    assert result.exit_code == 0, result.output
    fake = env["fake"]
    available = {f["name"] for f in load_fixture("site_info.json")["functions"]}

    called = [fake.form(r)["wsfunction"] for r in fake.requests]
    assert called.count("core_webservice_get_site_info") == 1
    probed = [c for c in called if c != "core_webservice_get_site_info"]
    assert len(probed) == len(set(probed)), "her fonksiyon en fazla bir kez"
    assert set(probed) <= available
    assert set(probed) <= set(REQUIRED_FUNCTIONS) | set(CANDIDATE_FUNCTIONS)
    # Listede olmayanlar çağrılmadı.
    assert "mod_resource_get_resources_by_courses" not in called
    # check_updates listede ama karmaşık parametre yüzünden atlanır.
    assert "core_course_check_updates" not in called
    assert "- core_course_check_updates atlandı" in probe_line(result.output, "core_course_check_updates")
    # Site'ta açık ama okuma listesinde olmayanlar çağrılmaz, nedeniyle atlanır.
    assert "mod_forum_get_discussion_posts" not in called
    assert "okundu işareti doğrulanmadı" in probe_line(result.output, "mod_forum_get_discussion_posts")
    assert "core_calendar_get_calendar_upcoming_view" not in called
    assert "mod_assign_save_submission" not in called
    assert "tool_mobile_get_autologin_key" not in called

    out = result.output
    assert probe_line(out, "core_enrol_get_users_courses").endswith("ok · 2")
    assert probe_line(out, "core_course_get_contents").endswith("ok · 2 bölüm / 3 modül")
    assert probe_line(out, "mod_assign_get_assignments").endswith("ok · 1 ödev / 2 kurs")
    assert probe_line(out, "core_course_get_updates_since").endswith("ok · 1 · 1 uyarı")
    assert probe_line(out, "mod_folder_get_folders_by_courses") == "✗ mod_folder_get_folders_by_courses accessexception"
    for marker in CONTENT_MARKERS:
        assert marker not in out, marker
        assert marker not in caplog.text, marker
    assert_no_secrets(out, caplog)


def test_probe_uses_dependent_ids(env, monkeypatch):
    run_probe(env, monkeypatch)
    fake = env["fake"]
    (assigns,) = fake.calls("mod_assign_get_assignments")
    assert assigns["courseids[0]"] == "101" and assigns["courseids[1]"] == "102"
    (status,) = fake.calls("mod_assign_get_submission_status")
    assert status["assignid"] == "555"
    (discs,) = fake.calls("mod_forum_get_forum_discussions")
    assert discs["forumid"] == "901"  # news forumu tercih edildi
    (contents,) = fake.calls("core_course_get_contents")
    assert contents["courseid"] == "101"


def test_probe_skips_submission_status_without_assignments(env, monkeypatch):
    env["fake"].routes = full_routes(assignments="assignments_empty.json")
    result = run_probe(env, monkeypatch)
    assert probe_line(result.output, "mod_assign_get_submission_status").endswith("atlandı: ödev bulunamadı")
    assert env["fake"].calls("mod_assign_get_submission_status") == []


def test_probe_skips_course_dependent_when_enrol_fails(env, monkeypatch):
    del env["fake"].routes["core_enrol_get_users_courses"]
    result = run_probe(env, monkeypatch)
    assert "✗ core_enrol_get_users_courses" in result.output
    assert probe_line(result.output, "core_course_get_contents").endswith("atlandı: kurs ID'si yok")
    assert env["fake"].calls("core_course_get_contents") == []


def test_doctor_roles_counts_without_names(env, caplog, monkeypatch):
    from odtu_asistan.secrets import MOODLE_TOKEN

    monkeypatch.setattr("odtu_asistan.connectors.moodle_people.time.sleep", lambda s: None)
    env["store"].set(MOODLE_TOKEN, FAKE_TOKEN)

    def enrolled(form):
        assert form["options[0][value]"] == "id,roles"  # ad istenmez
        return [{"id": 1, "fullname": "SECRETNAME HOCA",
                 "roles": [{"roleid": 3, "name": "Teacher", "shortname": "editingteacher", "sortorder": 0}]},
                {"id": 2, "fullname": "SECRETNAME OGRENCI",
                 "roles": [{"roleid": 5, "name": "Student", "shortname": "student", "sortorder": 0}]},
                {"id": 3, "roles": [{"roleid": 9, "name": "X", "shortname": "mystery", "sortorder": 0}]}]

    env["fake"].routes["core_enrol_get_enrolled_users"] = enrolled
    result = runner.invoke(cli.app, ["doctor", "--roles"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "editingteacher 1 (kadro), mystery 1 (tanınmayan), student 1 (öğrenci)" in out
    assert "tanınmayan roller (adları saklanmaz, yalnızca sayılır): mystery" in out
    assert "SECRETNAME" not in out and "SECRETNAME" not in caplog.text
    courses = load_fixture("users_courses.json")
    assert f"toplam istek: {1 + len(courses)}" in out
    assert_no_secrets(out, caplog)
