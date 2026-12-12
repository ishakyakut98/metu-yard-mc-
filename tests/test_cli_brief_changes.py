"""`odtu changes`, `odtu brief` ve arka plan sync'inin bildirimi."""

import sys
import logging
from datetime import timedelta

import pytest
from typer.testing import CliRunner

from odtu_asistan.harness.llm import LLMError
from odtu_asistan.interfaces import cli
from odtu_asistan.notify import RecordingNotifier
from odtu_asistan.secrets import MOODLE_TOKEN, MemorySecretStore
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store

from .conftest import FAKE_TOKEN, FakeMoodle
from .fake_llm import ScriptedModel, say
from .harness_world import ASK_AT, SYNC_AT, no_sleep, sync  # noqa: F401
from .moodle_world import BASE, DAY, T0, assignment, file_entry, standard_world

runner = CliRunner()
SECOND = SYNC_AT + timedelta(minutes=30)


def _changed_world():
    w = standard_world()
    w.assignments[0]["duedate"] = T0 + 5 * DAY
    w.assignments.append(assignment(58, 101, "HW2", T0 + 2 * DAY))
    w.contents[101][2]["contents"].append(file_entry("lab2.pdf", created=T0))
    return w


@pytest.fixture
def env(isolated_home, monkeypatch):
    monkeypatch.setattr(cli, "utc_now", lambda: ASK_AT)
    return isolated_home


@pytest.fixture
def changed(env):
    store = Store(connect(env / "data.db"))
    sync(standard_world(), store, at=SYNC_AT)
    sync(_changed_world(), store, at=SECOND)
    return store


@pytest.fixture
def notifier(monkeypatch):
    rec = RecordingNotifier()
    monkeypatch.setattr(cli, "_notifier", lambda: rec)
    return rec


def _drop_file_handlers():
    root = logging.getLogger()
    for h in list(root.handlers):
        if isinstance(h, logging.FileHandler):
            root.removeHandler(h)
            h.close()


def test_changes_lists_and_marks_seen(changed):
    result = runner.invoke(cli.app, ["changes"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "görülmemiş değişiklikleri: 3 (önemli 2)" in out
    assert "! 01.01 03:30  HW1 (ödev): son tarih 04.01 03:00 → 06.01 03:00" in out
    assert "yeni: HW2 (ödev), son tarih 03.01 03:00" in out
    assert "yeni: lab2.pdf" in out

    again = runner.invoke(cli.app, ["changes"])
    assert "görülmemiş değişiklikleri: 0" in again.output and "  yok" in again.output
    every = runner.invoke(cli.app, ["changes", "--all", "--course", "ctis365"])
    assert "değişiklikleri: 3" in every.output


def test_changes_unknown_course(changed):
    result = runner.invoke(cli.app, ["changes", "--course", "XYZ 999"])
    assert result.exit_code == 1


def test_brief_template(changed):
    result = runner.invoke(cli.app, ["brief"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert out.startswith("Günlük özet — Per 01.01 04:00")
    assert "Moodle teslimleri, 7 gün (3)" in out
    assert "CTIS 365 · ödev · HW2 — 1 gün 23 saat kaldı" in out
    assert "Süresi geçmiş, teslim edilmemiş" not in out  # HW0 14 günden eski
    assert "Diğer değişiklikler (3, önemli 2)" in out
    assert "Moodle verisi: 01.01 03:30 (0.5 saat önce)" in out
    assert "Sınavlar, 14 gün (0)" in out and "Açıklanan notlar (0)" in out
    assert "SAIS" not in out and "Bugünkü dersler" not in out and "GPA:" not in out  # SAIS yok: gürültü yok
    assert out.index("Sınavlar") < out.index("Açıklanan notlar") < out.index("Moodle teslimleri")
    # Gösterilen değişiklikler görüldü sayılır.
    assert "Diğer değişiklikler (0, önemli 0)" in runner.invoke(cli.app, ["brief"]).output


def test_brief_model_and_fallback(changed, monkeypatch):
    (changed.conn.execute("SELECT 1"))  # store açık kalsın
    cfg = cli.load_settings().config_path
    cfg.write_text('[llm]\nmodel = "bonsai-2:latest"\n', encoding="utf-8")
    model = ScriptedModel([say("Bugün: HW2 yarın teslim.")])
    monkeypatch.setattr(cli, "_chat_model", lambda settings, http: model)
    result = runner.invoke(cli.app, ["brief", "--model"])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("Bugün: HW2 yarın teslim.")
    assert "Moodle verisi" in result.output and "Moodle teslimleri, 7 gün" not in result.output
    [req] = model.requests
    assert req.tools is None and '"untrusted_title": "HW2"' in req.messages[1]["content"]

    monkeypatch.setattr(cli, "_chat_model", lambda settings, http: ScriptedModel([LLMError("connect")]))
    result = runner.invoke(cli.app, ["brief", "--model"])
    assert result.exit_code == 0
    assert "Model özeti yazılamadı (connect)" in result.output and "Moodle teslimleri, 7 gün" in result.output


def test_brief_model_without_model_configured(changed):
    result = runner.invoke(cli.app, ["brief", "--model"])
    assert result.exit_code == 0 and "model ayarlı değil" in result.output


def test_brief_notify_writes_file_and_notifies(changed, env, notifier, monkeypatch):
    # Moodle verisi 30 dk önce: brief öncesi sync gerekmez.
    monkeypatch.setattr(cli, "_http_client", lambda: (_ for _ in ()).throw(AssertionError("sync yok")))
    try:
        result = runner.invoke(cli.app, ["brief", "--notify"])
    finally:
        _drop_file_handlers()
    assert result.exit_code == 0, result.output
    assert result.stdout == ""
    [(title, body)] = notifier.sent
    assert title == "Bilkent: günlük özet"
    assert body.startswith("3 teslim (ilki 1 gün 23 saat sonra), 2 önemli değişiklik")
    path = env / "briefs" / "2026-01-01.txt"
    assert "Diğer değişiklikler (3" in path.read_text(encoding="utf-8")
    assert sys.platform == "win32" or (path.stat().st_mode & 0o077) == 0
    # --notify görüldü damgası atmaz.
    assert "Diğer değişiklikler (3" in runner.invoke(cli.app, ["brief"]).output


def test_brief_notify_syncs_stale_data_without_extra_notification(env, notifier, monkeypatch):
    store = Store(connect(env / "data.db"))
    sync(standard_world(), store, at=SYNC_AT - timedelta(hours=5))
    fake = FakeMoodle(routes=_changed_world().routes())
    monkeypatch.setattr(cli, "_secret_store", lambda: MemorySecretStore({MOODLE_TOKEN: FAKE_TOKEN}))
    monkeypatch.setattr(cli, "_http_client", lambda: fake.client())
    try:
        result = runner.invoke(cli.app, ["brief", "--notify"])
    finally:
        _drop_file_handlers()
    assert result.exit_code == 0, result.output
    assert fake.requests  # eski veri: önce sync
    assert len(notifier.sent) == 1 and notifier.sent[0][0] == "Bilkent: günlük özet"
    assert "2 önemli değişiklik" in notifier.sent[0][1]
    stamped = store.conn.execute("SELECT COUNT(*) FROM changes WHERE notified_at IS NULL").fetchone()[0]
    assert stamped == 0  # özet bildirimi kapsadı; sonraki sync tekrar bildirmez


def test_background_sync_notifies_once(env, notifier, monkeypatch):
    store = Store(connect(env / "data.db"))
    sync(standard_world(), store, at=SYNC_AT)
    fake = FakeMoodle(routes=_changed_world().routes())
    monkeypatch.setattr(cli, "_secret_store", lambda: MemorySecretStore({MOODLE_TOKEN: FAKE_TOKEN}))
    monkeypatch.setattr(cli, "_http_client", lambda: fake.client())
    try:
        assert runner.invoke(cli.app, ["sync", "--background"]).exit_code == 0
        assert runner.invoke(cli.app, ["sync", "--background"]).exit_code == 0
    finally:
        _drop_file_handlers()
    assert len(notifier.sent) == 1 and notifier.sent[0][0] == "Bilkent: 2 önemli değişiklik"
    assert "bildirim: 2 önemli değişiklik" in (env / "logs" / "sync.log").read_text(encoding="utf-8")


def test_background_sync_respects_notify_disabled(env, notifier, monkeypatch):
    (env).mkdir(parents=True, exist_ok=True)
    (env / "config.toml").write_text("[notify]\nenabled = false\n", encoding="utf-8")
    store = Store(connect(env / "data.db"))
    sync(standard_world(), store, at=SYNC_AT)
    fake = FakeMoodle(routes=_changed_world().routes())
    monkeypatch.setattr(cli, "_secret_store", lambda: MemorySecretStore({MOODLE_TOKEN: FAKE_TOKEN}))
    monkeypatch.setattr(cli, "_http_client", lambda: fake.client())
    try:
        assert runner.invoke(cli.app, ["sync", "--background"]).exit_code == 0
    finally:
        _drop_file_handlers()
    assert notifier.sent == []


def test_interactive_sync_mentions_changes_and_stamps(env, notifier, monkeypatch):
    env.mkdir(parents=True, exist_ok=True)
    (env / "config.toml").write_text(f'[moodle]\nbase_url = "{BASE}"\n', encoding="utf-8")
    store = Store(connect(env / "data.db"))
    sync(standard_world(), store, at=SYNC_AT)
    fake = FakeMoodle(routes=_changed_world().routes())
    monkeypatch.setattr(cli, "_secret_store", lambda: MemorySecretStore({MOODLE_TOKEN: FAKE_TOKEN}))
    monkeypatch.setattr(cli, "_http_client", lambda: fake.client())
    result = runner.invoke(cli.app, ["sync"])
    assert result.exit_code == 0, result.output
    assert "görülmemiş değişiklik 3 (önemli 2) — `odtu changes`" in result.output
    assert notifier.sent == []
    assert store.conn.execute("SELECT COUNT(*) FROM changes WHERE notified_at IS NULL").fetchone()[0] == 0
