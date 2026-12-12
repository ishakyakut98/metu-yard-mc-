import httpx
import pytest
from typer.testing import CliRunner

from odtu_asistan.config import load_settings
from odtu_asistan.harness.llm import make_llm_http_client
from odtu_asistan.interfaces import cli
from odtu_asistan.secrets import MemorySecretStore
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store

from .fake_llm import ScriptedModel, call, say, tools
from .harness_world import ASK_AT, SYNC_AT, no_sleep, sync  # noqa: F401
from .moodle_world import standard_world

runner = CliRunner()


def write_config(home, body):
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(body, encoding="utf-8")


@pytest.fixture
def env(isolated_home, monkeypatch):
    write_config(isolated_home, '[llm]\nmodel = "qwen-test"\n')
    monkeypatch.setattr(cli, "_secret_store", lambda: MemorySecretStore())
    monkeypatch.setattr(cli, "utc_now", lambda: ASK_AT)
    return isolated_home


def synced(home):
    store = Store(connect(home / "data.db"))
    sync(standard_world(), store, at=SYNC_AT)
    return store


def use_model(monkeypatch, model):
    monkeypatch.setattr(cli, "_chat_model", lambda settings, http: model)


def test_ask_happy_path(env, monkeypatch):
    store = synced(env)
    model = ScriptedModel([tools(call("list_upcoming", days=7)), say("Bu hafta: Quiz 1 ve HW1.")])
    use_model(monkeypatch, model)

    result = runner.invoke(cli.app, ["ask", "Bu hafta ne var?"])
    assert result.exit_code == 0, result.output
    assert "→ list_upcoming(days=7)" in result.stderr
    assert "→" not in result.stdout  # ilerleme stderr'e, cevap stdout'a
    assert "Bu hafta: Quiz 1 ve HW1." in result.stdout
    assert "Moodle verisi: son sync 01.01 03:00 (1.0 saat önce)" in result.stdout
    assert model.requests[0].messages[1]["content"] == "Bu hafta ne var?"
    assert store.conn.execute("SELECT COUNT(*) FROM traces").fetchone()[0] == 4


def test_ask_shows_tool_errors(env, monkeypatch):
    synced(env)
    use_model(monkeypatch, ScriptedModel([tools(call("list_upcoming", course="MATH 999")), say("yok")]))
    result = runner.invoke(cli.app, ["ask", "?"])
    assert result.exit_code == 0
    assert "✗ course_not_found" in result.stderr


def test_ask_without_sync_warns(env, monkeypatch):
    use_model(monkeypatch, ScriptedModel([say("Veri yok.")]))
    result = runner.invoke(cli.app, ["ask", "?"])
    assert result.exit_code == 0
    assert "Moodle henüz sync edilmedi" in result.stdout


def test_ask_stale_data_warns(env, monkeypatch):
    synced(env)
    monkeypatch.setattr(cli, "utc_now", lambda: SYNC_AT.replace(hour=9))
    use_model(monkeypatch, ScriptedModel([say("ok")]))
    result = runner.invoke(cli.app, ["ask", "?"])
    assert "eski, `odtu sync` önerilir" in result.stdout


def test_ask_without_model_config(isolated_home):
    result = runner.invoke(cli.app, ["ask", "?"])
    assert result.exit_code == 1
    assert "Model ayarlı değil" in result.stdout and "odtu model use" in result.stdout


def test_ask_remote_model_refused(env, monkeypatch):
    write_config(env, '[llm]\nmodel = "m"\nbase_url = "https://api.example.com/v1"\n')
    result = runner.invoke(cli.app, ["ask", "?"])
    assert result.exit_code == 1
    assert "allow_remote = true" in result.stdout


def test_ask_cloud_model_refused(env):
    write_config(env, '[llm]\nmodel = "gemma4:31b-cloud"\n')
    result = runner.invoke(cli.app, ["ask", "?"])
    assert result.exit_code == 1
    assert "bulut modeli" in result.stdout and "allow_remote = true" in result.stdout


def test_ask_unreachable_server(env, monkeypatch):
    def refuse(request):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(cli, "_llm_http_client",
                        lambda s: make_llm_http_client(s.llm, transport=httpx.MockTransport(refuse)))
    result = runner.invoke(cli.app, ["ask", "?"])
    assert result.exit_code == 1
    assert "Model sunucusuna ulaşılamadı (http://localhost:11434/v1)" in result.stdout


def test_ask_model_not_found(env, monkeypatch):
    def missing(request):
        return httpx.Response(404, json={"error": {"message": "model \"qwen-test\" not found"}})

    monkeypatch.setattr(cli, "_llm_http_client",
                        lambda s: make_llm_http_client(s.llm, transport=httpx.MockTransport(missing)))
    result = runner.invoke(cli.app, ["ask", "?"])
    assert result.exit_code == 1
    assert "not found" in result.stdout and "ollama list" in result.stdout


def test_llm_settings_parsing(isolated_home):
    write_config(isolated_home, '[llm]\nmodel = "  "\nbase_url = "http://localhost:1234/v1/"\n'
                                'allow_remote = "yes"\ntimeout = 30\n')
    llm = load_settings().llm
    assert llm.model is None and llm.base_url == "http://localhost:1234/v1"
    assert llm.allow_remote is False  # yalnızca gerçek true açar
    assert llm.timeout == 30.0
    assert load_settings().unknown_keys == ()


@pytest.mark.parametrize("interactive", [False, True])
def test_ask_shows_write_tool_only_in_a_terminal(env, monkeypatch, interactive):
    synced(env)
    monkeypatch.setattr(cli, "_is_interactive", lambda: interactive)
    model = ScriptedModel([say("tamam")])
    use_model(monkeypatch, model)
    result = runner.invoke(cli.app, ["ask", "ödevi yükle"])
    assert result.exit_code == 0, result.output
    names = set(model.requests[0].tool_names)
    assert "download_files" in names
    assert ("submit_assignment" in names) is interactive
