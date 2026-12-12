"""İzin listeleri ve okuma/yazma çağrı yollarının kapı testleri."""

from pathlib import Path

import pytest

from odtu_asistan.connectors import moodle_functions
from odtu_asistan.connectors.moodle import (
    MoodleClient,
    MoodleForbiddenFunction,
    MoodleWriteRejected,
    WriteRequest,
)
from odtu_asistan.connectors.moodle_functions import (
    FORBIDDEN_FUNCTIONS,
    READ_FUNCTIONS,
    WRITE_FUNCTIONS,
    check_invariants,
    is_forbidden,
    is_writable,
)

from .conftest import FAKE_TOKEN, FIXTURES

BASE = "https://moodle.example.test/current"
FAKE_WRITE = "local_test_fake_write"


def view_functions() -> list[str]:
    path = FIXTURES / "moodle" / "bilkent_view_functions.txt"
    return [ln.strip() for ln in Path(path).read_text().splitlines() if ln.strip() and not ln.startswith("#")]


# -- listelerin kendisi -----------------------------------------------------

def test_write_list_is_exactly_the_submission_flow():
    assert WRITE_FUNCTIONS == {"mod_assign_save_submission", "mod_assign_submit_for_grading",
                               "core_files_delete_draft_files"}
    assert moodle_functions.WRITE_ENDPOINTS == {"webservice/upload.php"}


@pytest.mark.parametrize("name", ["mod_assign_start_submission", "mod_assign_remove_submission",
                                  "mod_assign_save_grade", "mod_assign_lock_submissions",
                                  "mod_forum_add_discussion_post", "core_message_send_instant_messages"])
def test_dangerous_writes_stay_closed(name):
    assert not is_writable(name)


def test_lists_do_not_overlap_and_contain_no_forbidden():
    assert not (READ_FUNCTIONS & WRITE_FUNCTIONS)
    assert not any(is_forbidden(f) for f in READ_FUNCTIONS | WRITE_FUNCTIONS)


@pytest.mark.parametrize("name", view_functions())
def test_every_bilkent_view_function_is_forbidden(name):
    assert is_forbidden(name)
    assert name not in READ_FUNCTIONS
    assert name not in WRITE_FUNCTIONS


@pytest.mark.parametrize("name", sorted(FORBIDDEN_FUNCTIONS))
def test_named_forbidden_functions(name):
    assert is_forbidden(name)
    assert name not in READ_FUNCTIONS | WRITE_FUNCTIONS


def test_autologin_key_is_never_allowed():
    assert is_forbidden("tool_mobile_get_autologin_key")


def test_discussion_posts_not_readable():
    assert "mod_forum_get_discussion_posts" not in READ_FUNCTIONS


def test_invariant_check_rejects_bad_lists():
    with pytest.raises(RuntimeError):
        check_invariants(frozenset({"a"}), frozenset({"a"}))
    with pytest.raises(RuntimeError):
        check_invariants(frozenset({"mod_resource_view_resource"}), frozenset())
    with pytest.raises(RuntimeError):
        check_invariants(frozenset(), frozenset({"tool_mobile_get_autologin_key"}))


# -- okuma yolu -------------------------------------------------------------

@pytest.mark.parametrize("name", [
    "mod_assign_save_submission",          # yazma
    "core_message_send_instant_messages",  # yazma
    "mod_resource_view_resource",          # görüntüleme kaydı
    "tool_mobile_get_autologin_key",       # oturum anahtarı
    "tool_mobile_call_external_functions", # baypas sarmalayıcısı
    "mod_forum_get_discussion_posts",      # okundu işareti doğrulanmadı
    "core_course_check_updates",           # kullanılmıyor
])
def test_read_path_rejects_without_sending(fake_moodle_factory, name):
    fake = fake_moodle_factory()
    with fake.client() as http, pytest.raises(MoodleForbiddenFunction) as excinfo:
        MoodleClient(BASE, http, token=FAKE_TOKEN).call(name)
    assert excinfo.value.errorcode == "notallowed"
    assert fake.requests == []


def test_read_path_rejects_write_listed_name(fake_moodle_factory, monkeypatch):
    monkeypatch.setattr(moodle_functions, "WRITE_FUNCTIONS", frozenset({FAKE_WRITE}))
    fake = fake_moodle_factory(routes={FAKE_WRITE: {}})
    with fake.client() as http, pytest.raises(MoodleForbiddenFunction):
        MoodleClient(BASE, http, token=FAKE_TOKEN).call(FAKE_WRITE)
    assert fake.requests == []


# -- yazma yolu -------------------------------------------------------------

def approve_yes(request):
    return True


def test_write_rejected_when_not_in_write_list(fake_moodle_factory):
    fake = fake_moodle_factory(routes={FAKE_WRITE: {}})
    with fake.client() as http, pytest.raises(MoodleForbiddenFunction):
        MoodleClient(BASE, http, token=FAKE_TOKEN).write(WriteRequest(FAKE_WRITE), approve_yes)
    assert fake.requests == []


def test_write_path_rejects_read_listed_name(fake_moodle_factory):
    fake = fake_moodle_factory()
    with fake.client() as http, pytest.raises(MoodleForbiddenFunction):
        MoodleClient(BASE, http, token=FAKE_TOKEN).write(
            WriteRequest("mod_assign_get_assignments"), approve_yes)
    assert fake.requests == []


@pytest.fixture
def patched_write(monkeypatch):
    monkeypatch.setattr(moodle_functions, "WRITE_FUNCTIONS", frozenset({FAKE_WRITE}))


@pytest.mark.parametrize("approve, code", [
    (None, "noapproval"),
    (lambda r: False, "rejected"),
    (lambda r: "yes", "rejected"),   # True dışında hiçbir değer onay sayılmaz
    (lambda r: 1, "rejected"),
    (lambda r: None, "rejected"),
])
def test_write_requires_explicit_true_approval(fake_moodle_factory, patched_write, approve, code):
    fake = fake_moodle_factory(routes={FAKE_WRITE: {}})
    with fake.client() as http, pytest.raises(MoodleWriteRejected) as excinfo:
        MoodleClient(BASE, http, token=FAKE_TOKEN).write(WriteRequest(FAKE_WRITE), approve)
    assert excinfo.value.errorcode == code
    assert fake.requests == []


def test_write_approver_sees_full_request(fake_moodle_factory, patched_write):
    seen = []
    fake = fake_moodle_factory(routes={FAKE_WRITE: {"ok": True}})
    req = WriteRequest(FAKE_WRITE, {"x": 1}, preview="Tam içerik burada")
    with fake.client() as http:
        result = MoodleClient(BASE, http, token=FAKE_TOKEN).write(req, lambda r: seen.append(r) or True)
    assert seen == [req]
    assert result == {"ok": True}
    assert len(fake.requests) == 1


@pytest.mark.parametrize("name", ["tool_mobile_get_autologin_key", "mod_assign_view_assign"])
def test_forbidden_rejected_even_if_patched_into_write_list(fake_moodle_factory, monkeypatch, name):
    # check_invariants modül yüklenirken çalışır; yama sonradan yapılsa bile kapı reddeder.
    monkeypatch.setattr(moodle_functions, "WRITE_FUNCTIONS", frozenset({name}))
    fake = fake_moodle_factory(routes={name: {}})
    with fake.client() as http, pytest.raises(MoodleForbiddenFunction):
        MoodleClient(BASE, http, token=FAKE_TOKEN).write(WriteRequest(name), approve_yes)
    assert fake.requests == []


def test_client_has_no_list_injection_point():
    import inspect

    params = inspect.signature(MoodleClient.__init__).parameters
    assert set(params) == {"self", "base_url", "http", "token"}
