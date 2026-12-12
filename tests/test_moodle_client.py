import httpx
import pytest

from odtu_asistan.connectors.moodle import (
    REQUIRED_FUNCTIONS,
    MoodleAPIError,
    MoodleAuthError,
    MoodleClient,
    MoodleConnector,
    MoodleError,
    flatten_params,
    make_http_client,
)
from odtu_asistan.secrets import MOODLE_TOKEN, MemorySecretStore

from .conftest import FAKE_PASSWORD, FAKE_TOKEN, load_fixture

BASE = "https://moodle.example.test/current"


def test_fetch_token_posts_credentials_in_body(fake_moodle_factory):
    fake = fake_moodle_factory()
    with fake.client() as http:
        token = MoodleClient(BASE, http).fetch_token("student", FAKE_PASSWORD)

    assert token == FAKE_TOKEN
    (req,) = fake.requests
    assert req.method == "POST"
    assert str(req.url) == f"{BASE}/login/token.php"
    assert req.url.query == b""  # şifre URL'de değil
    form = fake.form(req)
    assert form == {"username": "student", "password": FAKE_PASSWORD, "service": "moodle_mobile_app"}


def test_fetch_token_error_does_not_leak_password(fake_moodle_factory):
    fake = fake_moodle_factory(token_response=load_fixture("token_error.json"))
    with fake.client() as http, pytest.raises(MoodleAuthError) as excinfo:
        MoodleClient(BASE, http).fetch_token("student", FAKE_PASSWORD)

    assert excinfo.value.errorcode == "invalidlogin"
    assert FAKE_PASSWORD not in str(excinfo.value)
    assert FAKE_PASSWORD not in repr(excinfo.value.args)


def test_fetch_token_unexpected_response(fake_moodle_factory):
    fake = fake_moodle_factory(token_response={"something": "else"})
    with fake.client() as http, pytest.raises(MoodleAuthError) as excinfo:
        MoodleClient(BASE, http).fetch_token("student", FAKE_PASSWORD)
    assert excinfo.value.errorcode == "unexpected"


def test_call_sends_token_in_body_and_flattens(fake_moodle_factory):
    fake = fake_moodle_factory(routes={"mod_assign_get_assignments": {"courses": []}})
    with fake.client() as http:
        MoodleClient(BASE, http, token=FAKE_TOKEN).call("mod_assign_get_assignments", courseids=[3, 4])

    (req,) = fake.requests
    assert req.url.query == b""
    assert FAKE_TOKEN not in str(req.url)
    form = fake.form(req)
    assert form["wstoken"] == FAKE_TOKEN
    assert form["moodlewsrestformat"] == "json"
    assert form["courseids[0]"] == "3" and form["courseids[1]"] == "4"


def test_call_raises_api_error_on_exception_body(fake_moodle_factory):
    fake = fake_moodle_factory()
    with fake.client() as http, pytest.raises(MoodleAPIError) as excinfo:
        MoodleClient(BASE, http, token="wrong").call("core_webservice_get_site_info")
    assert excinfo.value.errorcode == "invalidtoken"


def test_call_without_token():
    with make_http_client() as http, pytest.raises(MoodleError) as excinfo:
        MoodleClient(BASE, http).call("core_webservice_get_site_info")
    assert excinfo.value.errorcode == "notoken"


@pytest.mark.parametrize(
    "response, fragment",
    [
        (httpx.Response(503, text="maintenance"), "HTTP 503"),
        (httpx.Response(200, text="<html>maintenance</html>"), "JSON olmayan"),
        (httpx.Response(303, headers={"Location": "https://elsewhere.test/"}), "yönlendirme"),
    ],
)
def test_transport_level_errors_are_safe(response, fragment):
    transport = httpx.MockTransport(lambda req: response)
    with make_http_client(transport) as http, pytest.raises(MoodleError) as excinfo:
        MoodleClient(BASE, http, token=FAKE_TOKEN).call("core_webservice_get_site_info")
    assert fragment in str(excinfo.value)
    assert FAKE_TOKEN not in str(excinfo.value)


def test_connection_error_message_has_no_secrets():
    def boom(request):
        raise httpx.ConnectError(f"failed for {request.url} body={request.content!r}")

    with make_http_client(httpx.MockTransport(boom)) as http, pytest.raises(MoodleError) as excinfo:
        MoodleClient(BASE, http).fetch_token("student", FAKE_PASSWORD)
    assert FAKE_PASSWORD not in str(excinfo.value)
    assert excinfo.value.__cause__ is None and excinfo.value.__suppress_context__


def test_site_info_keeps_only_safe_fields(fake_moodle_factory):
    fake = fake_moodle_factory(routes={"core_webservice_get_site_info": load_fixture("site_info.json")})
    with fake.client() as http:
        info = MoodleClient(BASE, http, token=FAKE_TOKEN).get_site_info()

    assert info.userid == 4242
    assert info.downloadfiles is True and info.uploadfiles is False
    assert "mod_assign_get_assignments" in info.functions
    assert "PRIVATEKEY" not in repr(info)
    assert not hasattr(info, "userprivateaccesskey")


def test_flatten_params_nested():
    assert flatten_params({
        "courseids": [1, 2],
        "tocheck": [{"contextlevel": "module", "id": 5, "since": 10}],
        "flag": True,
        "skip": None,
        "name": "x",
    }) == [
        ("courseids[0]", "1"),
        ("courseids[1]", "2"),
        ("tocheck[0][contextlevel]", "module"),
        ("tocheck[0][id]", "5"),
        ("tocheck[0][since]", "10"),
        ("flag", "1"),
        ("name", "x"),
    ]


def test_connector_health_reports_missing_required(fake_moodle_factory):
    site = load_fixture("site_info.json")
    site["functions"] = [f for f in site["functions"] if f["name"] != "mod_forum_get_forum_discussions"]
    fake = fake_moodle_factory(routes={"core_webservice_get_site_info": site})
    with fake.client() as http:
        health = MoodleConnector(BASE, MemorySecretStore({MOODLE_TOKEN: FAKE_TOKEN}), http).health()
    assert not health.ok
    assert health.details["missing_required"] == ["mod_forum_get_forum_discussions"]


def test_connector_health_all_required_present(fake_moodle_factory):
    fake = fake_moodle_factory(routes={"core_webservice_get_site_info": load_fixture("site_info.json")})
    with fake.client() as http:
        health = MoodleConnector(BASE, MemorySecretStore({MOODLE_TOKEN: FAKE_TOKEN}), http).health()
    assert health.ok
    assert set(REQUIRED_FUNCTIONS) <= health.details["site_info"].functions


def test_connector_health_invalid_token(fake_moodle_factory):
    fake = fake_moodle_factory()
    with fake.client() as http:
        health = MoodleConnector(BASE, MemorySecretStore({MOODLE_TOKEN: "stale"}), http).health()
    assert not health.ok
    assert "geçersiz" in health.summary
