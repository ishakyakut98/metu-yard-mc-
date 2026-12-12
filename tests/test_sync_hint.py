"""Madde 11e: sync(source=all)'da SAIS adımı arkadan geliyorsa 'stars sync çalıştır' ipucu basılmaz;
list_features'taki SAIS giriş metni gerçek ayardan (auto_login) üretilir."""

from typer.testing import CliRunner

from odtu_asistan.interfaces import cli
from odtu_asistan.interfaces.mcp_server import SYNC_ARGS
from odtu_asistan.services.features import build_features
from odtu_asistan.services.sync import SyncOutcome

runner = CliRunner()


def _fake_sync(monkeypatch):
    from odtu_asistan.connectors.base import SyncResult

    def run_sync(settings, **kw):
        out = SyncOutcome()
        out.results["moodle"] = SyncResult(source="moodle", ok=True, baseline=False, requests=1, counts={},
                                           errors=[])
        out.skipped["stars"] = "session_old"
        return out

    monkeypatch.setattr(cli, "run_sync", run_sync)


def test_hint_hidden_when_stars_step_follows(isolated_home, monkeypatch):
    _fake_sync(monkeypatch)
    plain = runner.invoke(cli.app, ["sync"])
    assert "odtu sais sync" in plain.output
    follows = runner.invoke(cli.app, ["sync", "--stars-next"])
    assert "odtu sais sync" not in follows.output and "SAIS" not in follows.output


def test_mcp_all_passes_flag():
    assert SYNC_ARGS["all"][0] == ["sync", "--stars-next"] and SYNC_ARGS["all"][1] == ["sais", "sync"]
    assert SYNC_ARGS["moodle"] == [["sync"]]   # tek başına moodle sync'te ipucu kalır


def test_features_login_text_follows_setting():
    auto = " ".join(build_features([], stars_auto_login=True)["limits"])
    manual = " ".join(build_features([], stars_auto_login=False)["limits"])
    assert "kendisi giriş yapmaz" in auto and "kendisi giriş yapmaz" in manual  # ODTÜ: otomatik giriş yok
