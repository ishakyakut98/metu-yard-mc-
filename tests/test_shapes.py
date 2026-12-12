from collections import Counter

from typer.testing import CliRunner

from odtu_asistan.connectors.moodle_functions import READ_FUNCTIONS
from odtu_asistan.connectors.moodle_people import ENROLLED_USERFIELDS
from odtu_asistan.connectors.moodle_shapes import Shape
from odtu_asistan.interfaces import cli
from odtu_asistan.secrets import MOODLE_TOKEN

from .conftest import FAKE_TOKEN, load_fixture
from .test_cli_setup_doctor import CONTENT_MARKERS, assert_no_secrets, full_routes

runner = CliRunner()


def lines(shape: Shape) -> list[str]:
    return list(shape.render())


def test_shape_merges_types_presence_and_never_values():
    s = Shape()
    s.add([{"id": 1, "name": "GİZLİ-1", "due": None}, {"id": 2, "name": "GİZLİ-2", "due": 1767225600}])
    s.add([])
    out = "\n".join(lines(s))
    assert s.describe() == "list[object] uzunluk 0–2"
    assert "due: int|null  2/2" in out
    assert "id: int  2/2" in out
    assert "GİZLİ" not in out and "1767225600" not in out


def test_shape_optional_field_ratio():
    s = Shape()
    s.add({"a": 1, "b": "x"})
    s.add({"a": 2})
    out = lines(s)
    assert "a: int  2/2" in out
    assert "b: str  1/2" in out


def test_shape_nested_lists():
    s = Shape()
    s.add({"modules": [{"contents": [{"filename": "secret.pdf", "timecreated": 1}]}]})
    out = "\n".join(lines(s))
    assert "modules: list[object] uzunluk 1  1/1" in out
    assert "contents: list[object] uzunluk 1  1/1" in out
    assert "filename: str  1/1" in out
    assert "secret.pdf" not in out


def test_shape_collapses_dynamic_keys():
    s = Shape()
    s.add({"12345": {"x": 1}, "67890": {"x": 2}})
    s.add({str(i): i for i in range(60)} | {"a": 1})
    out = "\n".join(lines(s))
    assert "dinamik anahtar" in out
    assert "12345" not in out and "67890" not in out


def test_doctor_shapes_request_budget_and_no_content(monkeypatch, caplog):
    from .conftest import FakeMoodle

    routes = full_routes()
    routes["mod_quiz_get_quizzes_by_courses"] = load_fixture("quizzes.json")
    routes["gradereport_user_get_grade_items"] = {"usergrades": [{
        "courseid": 101, "userid": 7, "userfullname": "SECRETSTUDENT", "gradeitems": [
            {"id": 1, "itemname": "SECRETGRADEITEM", "itemtype": "mod", "graderaw": 87.5,
             "gradeformatted": "87.50", "feedback": "SECRETFEEDBACK"}]}], "warnings": []}
    routes["core_completion_get_activities_completion_status"] = {
        "statuses": [{"cmid": 9, "modname": "resource", "state": 1, "tracking": 1}], "warnings": []}
    routes["core_enrol_get_enrolled_users"] = [
        {"id": 50, "fullname": "SECRETCLASSMATE", "roles": [{"roleid": 5, "shortname": "student"}]}]
    routes["core_group_get_course_user_groups"] = {
        "groups": [{"id": 3, "name": "SECRETGROUP", "courseid": 101}], "warnings": []}
    fake = FakeMoodle(routes=routes)
    store_token = {MOODLE_TOKEN: FAKE_TOKEN}

    from odtu_asistan.secrets import MemorySecretStore

    monkeypatch.setattr(cli, "_secret_store", lambda: MemorySecretStore(store_token))
    monkeypatch.setattr(cli, "_http_client", lambda: fake.client())
    monkeypatch.setattr("odtu_asistan.connectors.moodle_shapes.time.sleep", lambda s: None)

    result = runner.invoke(cli.app, ["doctor", "--shapes"])
    assert result.exit_code == 0, result.output

    called = Counter(fake.form(r)["wsfunction"] for r in fake.requests)
    courses = load_fixture("users_courses.json")
    news_forums = [f for f in load_fixture("forums.json") if f["type"] == "news"]
    assert called == Counter({
        "core_webservice_get_site_info": 1,
        "core_enrol_get_users_courses": 1,
        "core_course_get_contents": len(courses),
        "mod_assign_get_assignments": 1,
        "mod_assign_get_submission_status": 1,
        "mod_forum_get_forums_by_courses": 1,
        "mod_forum_get_forum_discussions": len(news_forums),
        "mod_quiz_get_quizzes_by_courses": 1,
        "gradereport_user_get_grade_items": len(courses),
        "core_completion_get_activities_completion_status": len(courses),
        "core_enrol_get_enrolled_users": 1,
        "core_group_get_course_user_groups": 1,
    })
    assert set(called) <= READ_FUNCTIONS

    # Toplu çağrılar tüm dersleri tek istekte alır.
    (assign,) = fake.calls("mod_assign_get_assignments")
    assert assign["courseids[0]"] == "101" and assign["courseids[1]"] == "102"

    # Katılımcılardan ROSTER_FIELDS istenir; grup çağrısı tek istekte tüm dersler.
    (enrolled,) = fake.calls("core_enrol_get_enrolled_users")
    assert enrolled["options[0][name]"] == "userfields"
    assert enrolled["options[0][value]"] == ENROLLED_USERFIELDS["value"]
    (groups,) = fake.calls("core_group_get_course_user_groups")
    assert groups["courseid"] == "0"

    out = result.output
    assert f"toplam istek: {8 + 2 * len(courses) + 2}" in out  # site_info hariç
    assert "graderaw: float  " in out
    assert "shortname: str  1/1" in out
    assert "duedate: int  1/1" in out
    assert "timeopen: int  1/1" in out
    for marker in (*CONTENT_MARKERS, "SECRETQUIZ", "1767225600", "SECRETSTUDENT", "SECRETGRADEITEM",
                   "SECRETFEEDBACK", "SECRETCLASSMATE", "SECRETGROUP", "87.5"):
        assert marker not in out, marker
        assert marker not in caplog.text, marker
    assert_no_secrets(out, caplog)
