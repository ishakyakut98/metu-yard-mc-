"""`odtu week`, `course`, `features`, `sync --background` ve kilit."""

import sys
import logging

import pytest
from typer.testing import CliRunner

from odtu_asistan.interfaces import cli
from odtu_asistan.scheduling.lock import sync_lock
from odtu_asistan.secrets import MOODLE_TOKEN, MemorySecretStore
from odtu_asistan.services.features import COMMANDS
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store

from .conftest import FAKE_TOKEN, FakeMoodle
from .harness_world import ASK_AT, SYNC_AT, no_sleep, sync  # noqa: F401
from .moodle_world import standard_world

runner = CliRunner()


@pytest.fixture
def env(isolated_home, monkeypatch):
    monkeypatch.setattr(cli, "utc_now", lambda: ASK_AT)
    return isolated_home


@pytest.fixture
def synced(env):
    store = Store(connect(env / "data.db"))
    sync(standard_world(), store, at=SYNC_AT)
    return store


def test_week_prints_all_sections(synced):
    result = runner.invoke(cli.app, ["week"])
    assert result.exit_code == 0, result.output
    out = result.output
    for header in ("Yaklaşan teslim, quiz ve sınavlar (2)", "Yeni notlar", "Yeni duyurular (1)", "Derslere eklenenler"):
        assert header in out, header
    assert "Cmt 03.01 03:00  HCIV 101 · quiz · Quiz 1 — 1 gün 23 saat kaldı" in out
    assert "CTIS 365 · ödev · HW1 — 2 gün 23 saat kaldı · taslak (gönderilmedi)" in out
    assert "Midterm room" in out
    assert "Moodle verisi: son sync 01.01 03:00 (1.0 saat önce)" in out


def test_week_without_sync_says_so(env):
    result = runner.invoke(cli.app, ["week"])
    assert result.exit_code == 0, result.output
    assert "Moodle henüz sync edilmedi" in result.output


def test_course_prints_everything_and_no_student_names(synced):
    result = runner.invoke(cli.app, ["course", "ctis365"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert out.startswith("CTIS 365 — CTIS 365 (All Sections)")
    assert "Prof. Ayşe Hoca (Teacher)" in out and "Ali Asistan (TA (editing))" in out
    assert "Katılımcılar: 3 öğrenci" in out and "Grubum: Section 2" in out
    assert "HW0: 85.00 (aralık 0–100, 85.00 %, ağırlık 20,00 %)" in out
    assert "yorum: İyi iş" in out
    assert "= Ders toplamı: 85.00" in out
    assert "SINIF ARKADASI" not in out


def test_course_not_found_lists_courses(synced):
    result = runner.invoke(cli.app, ["course", "MATH 999"])
    assert result.exit_code == 1
    assert "eşleşen ders yok" in result.output and "CTIS 365" in result.output


def test_course_ambiguous_lists_candidates(synced):
    result = runner.invoke(cli.app, ["course", "c"])  # ctis365 ve hciv101 ikisi de 'c' içeriyor
    assert result.exit_code == 1
    assert "birden çok ders eşleşti" in result.output and "HCIV 101" in result.output


def test_features_lists_commands_tools_and_sources(env):
    result = runner.invoke(cli.app, ["features"])
    assert result.exit_code == 0, result.output
    for text in ("odtu week", "odtu course", "get_week", "list_features", "odtu exams", "SAIS (açık"):
        assert text in result.output, text


def test_features_commands_match_typer_app():
    registered = {c.name or c.callback.__name__ for c in cli.app.registered_commands if not c.hidden}
    registered |= {g.name for g in cli.app.registered_groups if not g.hidden}
    assert registered == set(COMMANDS)


# -- sync --background ve kilit ------------------------------------------------------

@pytest.fixture
def moodle(env, monkeypatch):
    fake = FakeMoodle(routes=standard_world().routes())
    monkeypatch.setattr(cli, "_secret_store", lambda: MemorySecretStore({MOODLE_TOKEN: FAKE_TOKEN}))
    monkeypatch.setattr(cli, "_http_client", lambda: fake.client())
    return fake


def _drop_file_handlers():
    root = logging.getLogger()
    for h in list(root.handlers):
        if isinstance(h, logging.FileHandler):
            root.removeHandler(h)
            h.close()


def test_background_sync_is_silent_and_logs(moodle, env):
    try:
        result = runner.invoke(cli.app, ["sync", "--background"])
    finally:
        _drop_file_handlers()
    assert result.exit_code == 0, result.output
    assert result.stdout == ""
    log = (env / "logs" / "sync.log").read_text(encoding="utf-8")
    assert "moodle sync ok" in log
    assert FAKE_TOKEN not in log and "SINIF ARKADASI" not in log
    assert sys.platform == "win32" or ((env / "logs" / "sync.log").stat().st_mode & 0o077) == 0


def test_sync_skips_when_locked(moodle, env):
    with sync_lock(env) as got:
        assert got
        fg = runner.invoke(cli.app, ["sync"])
        try:
            bg = runner.invoke(cli.app, ["sync", "--background"])
        finally:
            _drop_file_handlers()
    assert fg.exit_code == 1 and "Başka bir sync sürüyor" in fg.output
    assert bg.exit_code == 0 and bg.stdout == ""
    assert moodle.requests == []  # kilit tutulurken Moodle'a hiç istek gitmedi
    # Kilit bırakılınca sync çalışır.
    assert runner.invoke(cli.app, ["sync"]).exit_code == 0


def test_lock_released_after_use(env):
    with sync_lock(env) as first:
        assert first
    with sync_lock(env) as second:
        assert second
