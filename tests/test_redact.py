import logging

from odtu_asistan.logs import MASK, RedactingFilter, redact


def test_query_values_are_masked():
    url = "https://moodle.example.test/webservice/rest/server.php?wstoken=abc123&wsfunction=foo"
    out = redact(f"HTTP Request: GET {url} 200")
    assert "abc123" not in out
    assert "foo" not in out  # tüm sorgu değerleri maskelenir
    assert f"wstoken={MASK}" in out
    assert "server.php?" in out


def test_ical_style_url_masked():
    out = redact("https://m.test/calendar/export_execute.php?userid=5&authtoken=SECRETX&preset_what=all")
    assert "SECRETX" not in out


def test_authorization_and_cookie_headers_masked():
    out = redact("Authorization: Bearer sk-live-SECRET\nCookie: MoodleSession=SESSIONSECRET; other=1")
    assert "sk-live-SECRET" not in out
    assert "SESSIONSECRET" not in out
    assert out.count(MASK) == 2


def test_key_value_forms_masked():
    out = redact('password=hunter2 {"token": "tok-SECRET", "userprivateaccesskey": "pk-SECRET"}')
    for secret in ("hunter2", "tok-SECRET", "pk-SECRET"):
        assert secret not in out


def test_plain_text_untouched():
    text = "CTIS 365 (All Sections) ödev teslimi 14 Kasım"
    assert redact(text) == text


def test_redact_idempotent():
    once = redact("x?token=abc&b=c")
    assert redact(once) == once


def test_logging_filter_masks_args():
    record = logging.LogRecord(
        "httpx", logging.INFO, __file__, 1,
        "HTTP Request: %s %s", ("POST", "https://m.test/login/token.php?password=hunter2"), None,
    )
    assert RedactingFilter().filter(record)
    assert "hunter2" not in record.getMessage()
