import sys
import json
import stat

import httpx
import pytest
from typer.testing import CliRunner

from odtu_asistan.config import load_settings
from odtu_asistan.harness.llm import make_llm_http_client
from odtu_asistan.harness.providers import PROVIDERS
from odtu_asistan.interfaces import cli
from odtu_asistan.secrets import LLM_API_KEY, MemorySecretStore

runner = CliRunner()
GOOD_KEY = "AIza-FAKE-GOOD-KEY-0123456789"
BAD_KEY = "sk-FAKE-BAD-KEY-9876543210"
GEMINI_MODELS = {"object": "list", "data": [{"id": "models/gemini-3.8-flash"}, {"id": "models/gemini-3.8-pro"}]}


class ProviderServer:
    """Sahte sağlayıcı: GET /models doğru key'le liste, yanlışla 401 (key'i hata mesajında yansıtır)."""

    def __init__(self, models=GEMINI_MODELS, down=False, tags=None):
        self.models = models
        self.down = down
        self.tags = tags or {"models": []}
        self.requests: list[httpx.Request] = []

    def handler(self, request):
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("refused")
        if request.url.path == "/api/tags":
            return httpx.Response(200, json=self.tags)
        if request.url.path == "/api/show":
            return httpx.Response(200, json={})
        if request.url.path.endswith("/models"):
            auth = request.headers.get("authorization", "")
            if auth and auth != f"Bearer {GOOD_KEY}":
                return httpx.Response(401, json={"error": {"message": f"API key not valid: {auth[7:]}"}})
            return httpx.Response(200, json=self.models)
        return httpx.Response(404)


@pytest.fixture
def secrets(monkeypatch):
    store = MemorySecretStore()
    monkeypatch.setattr(cli, "_secret_store", lambda: store)
    return store


@pytest.fixture
def server(monkeypatch):
    srv = ProviderServer()
    monkeypatch.setattr(cli, "_llm_http_client",
                        lambda s: make_llm_http_client(s.llm, transport=httpx.MockTransport(srv.handler)))
    return srv


def paste(monkeypatch, key):
    asked = []
    monkeypatch.setattr(cli, "_getpass", lambda prompt: asked.append(prompt) or key)
    return asked


def config_text(home):
    return (home / "config.toml").read_text(encoding="utf-8")


def test_use_gemini_happy_path(isolated_home, secrets, server, monkeypatch):
    isolated_home.mkdir(parents=True)
    (isolated_home / "config.toml").write_text(
        'timezone = "Europe/Istanbul"\n\n[llm]\n# yorum kalır\nmodel = "bonsai-2:latest"\n'
        'base_url = "http://localhost:11434/v1"\ntimeout = 60\n\n[sync]\ninterval_minutes = 90\n',
        encoding="utf-8")
    asked = paste(monkeypatch, f"  {GOOD_KEY}\n")

    result = runner.invoke(cli.app, ["model", "use", "gemini"], input="1\ny\n")
    assert result.exit_code == 0, result.output
    assert asked and "görünmez" in asked[0]
    assert "gemini-3.8-flash" in result.stdout and "models/" not in result.stdout
    assert "Google Gemini sunucularına" in result.stdout
    assert GOOD_KEY not in result.output

    assert secrets.get(PROVIDERS["gemini"].key_name) == GOOD_KEY
    assert secrets.get(LLM_API_KEY) is None
    settings = load_settings()
    assert (settings.llm.provider, settings.llm.model, settings.llm.allow_remote) == (
        "gemini", "gemini-3.8-flash", True)
    assert settings.llm.base_url == PROVIDERS["gemini"].base_url
    assert settings.llm.timeout == 60.0 and settings.sync.interval_minutes == 90
    text = config_text(isolated_home)
    assert "# yorum kalır" in text and "base_url" not in text and GOOD_KEY not in text
    assert sys.platform == "win32" or stat.S_IMODE((isolated_home / "config.toml").stat().st_mode) == 0o600
    assert server.requests[0].url == "https://generativelanguage.googleapis.com/v1beta/openai/models"


def test_use_declined_saves_nothing(isolated_home, secrets, server, monkeypatch):
    paste(monkeypatch, GOOD_KEY)
    result = runner.invoke(cli.app, ["model", "use", "gemini", "--model", "gemini-3.8-pro"], input="\n")
    assert result.exit_code == 0, result.output
    assert "Değişiklik yapılmadı" in result.stdout
    assert secrets.get(PROVIDERS["gemini"].key_name) is None
    assert not (isolated_home / "config.toml").exists()


def test_use_rejected_key_saves_nothing(isolated_home, secrets, server, monkeypatch):
    paste(monkeypatch, BAD_KEY)
    result = runner.invoke(cli.app, ["model", "use", "openai"])
    assert result.exit_code == 1
    assert "key'i kabul etmedi" in result.stdout and "API key not valid" in result.stdout
    assert BAD_KEY not in result.output  # sunucunun yansıttığı key maskelenir
    assert secrets.get(PROVIDERS["openai"].key_name) is None
    assert not (isolated_home / "config.toml").exists()


def test_use_reuses_stored_key_and_new_key_replaces(isolated_home, secrets, server, monkeypatch):
    secrets.set(PROVIDERS["openai"].key_name, GOOD_KEY)
    asked = paste(monkeypatch, "unused")
    result = runner.invoke(cli.app, ["model", "use", "openai", "-m", "gpt-x"], input="y\n")
    assert result.exit_code == 0, result.output
    assert asked == []  # kayıtlı key soruldu değil, kullanıldı
    assert "listesinde yok" in result.stdout

    paste(monkeypatch, BAD_KEY)
    result = runner.invoke(cli.app, ["model", "use", "openai", "--new-key", "-m", "gpt-x"], input="y\n")
    assert result.exit_code == 1
    assert secrets.get(PROVIDERS["openai"].key_name) == GOOD_KEY


def test_use_with_unreachable_provider_asks_model_name(isolated_home, secrets, server, monkeypatch):
    server.down = True
    paste(monkeypatch, GOOD_KEY)
    result = runner.invoke(cli.app, ["model", "use", "anthropic"], input="claude-sonnet-5-5\ny\n")
    assert result.exit_code == 0, result.output
    assert "Model listesi alınamadı" in result.stdout and "İnternet" in result.stdout
    assert load_settings().llm.model == "claude-sonnet-5-5"


def test_long_model_list_is_filtered(isolated_home, secrets, server, monkeypatch):
    server.models = {"data": [{"id": f"vendor/model-{i}", "supported_parameters": ["tools"]} for i in range(40)]
                     + [{"id": "google/gemini-flash", "supported_parameters": ["tools"]},
                        {"id": "no-tools/flash", "supported_parameters": ["temperature"]}]}
    paste(monkeypatch, GOOD_KEY)
    result = runner.invoke(cli.app, ["model", "use", "openrouter"], input="flash\n1\ny\n")
    assert result.exit_code == 0, result.output
    assert "no-tools/flash" not in result.stdout  # tool desteklemeyen listelenmez
    assert load_settings().llm.model == "google/gemini-flash"


def test_use_local_ollama_turns_remote_off(isolated_home, secrets, server, monkeypatch):
    isolated_home.mkdir(parents=True)
    (isolated_home / "config.toml").write_text(
        '[llm]\nprovider = "gemini"\nmodel = "gemini-3.8-flash"\nallow_remote = true\n', encoding="utf-8")
    server.models = {"data": [{"id": "bonsai-2:latest"}]}
    result = runner.invoke(cli.app, ["model", "use", "ollama", "-m", "bonsai-2:latest"])
    assert result.exit_code == 0, result.output
    assert "Onaylıyor" not in result.stdout
    llm = load_settings().llm
    assert (llm.provider, llm.model, llm.allow_remote) == ("ollama", "bonsai-2:latest", False)
    assert llm.base_url == "http://localhost:11434/v1"


def test_use_ollama_cloud_model_needs_confirm(isolated_home, secrets, server):
    result = runner.invoke(cli.app, ["model", "use", "ollama", "-m", "gemma4:31b-cloud"], input="y\n")
    assert result.exit_code == 0, result.output
    assert "ollama.com" in result.stdout
    assert load_settings().llm.allow_remote is True


def test_unknown_provider(isolated_home, secrets):
    result = runner.invoke(cli.app, ["model", "use", "mistral"])
    assert result.exit_code == 1
    assert "Bilinmeyen sağlayıcı" in result.stdout and "gemini" in result.stdout


def test_insecure_keychain_refused(isolated_home, monkeypatch, server):
    class Plain(MemorySecretStore):
        def is_secure(self):
            return False

    monkeypatch.setattr(cli, "_secret_store", lambda: Plain())
    paste(monkeypatch, GOOD_KEY)
    result = runner.invoke(cli.app, ["model", "key", "gemini"])
    assert result.exit_code == 1 and "keychain" in result.stdout


def test_key_forget_and_status(isolated_home, secrets, server, monkeypatch):
    paste(monkeypatch, GOOD_KEY)
    result = runner.invoke(cli.app, ["model", "key", "gemini"])
    assert result.exit_code == 0, result.output
    assert secrets.get(PROVIDERS["gemini"].key_name) == GOOD_KEY

    result = runner.invoke(cli.app, ["--debug", "model", "status"])
    assert result.exit_code == 0, result.output
    assert "✓ gemini: var" in result.stdout and "- openai: yok" in result.stdout
    assert GOOD_KEY not in result.output and GOOD_KEY[-4:] not in result.output

    result = runner.invoke(cli.app, ["model", "forget", "gemini"])
    assert result.exit_code == 0 and "silindi" in result.stdout
    assert secrets.get(PROVIDERS["gemini"].key_name) is None


def test_key_rejected_not_stored(isolated_home, secrets, server, monkeypatch):
    paste(monkeypatch, BAD_KEY)
    result = runner.invoke(cli.app, ["model", "key", "gemini"])
    assert result.exit_code == 1
    assert secrets.get(PROVIDERS["gemini"].key_name) is None


def test_key_for_ollama_refused(isolated_home, secrets):
    result = runner.invoke(cli.app, ["model", "key", "ollama"])
    assert result.exit_code == 1 and "istemez" in result.stdout


def test_ask_hosted_provider_without_key(isolated_home, secrets):
    isolated_home.mkdir(parents=True)
    (isolated_home / "config.toml").write_text(
        '[llm]\nprovider = "gemini"\nmodel = "gemini-3.8-flash"\nallow_remote = true\n', encoding="utf-8")
    result = runner.invoke(cli.app, ["ask", "?"])
    assert result.exit_code == 1
    assert "API key yok" in result.stdout and "odtu model use gemini" in result.stdout


def test_ask_hosted_provider_without_consent(isolated_home, secrets):
    isolated_home.mkdir(parents=True)
    (isolated_home / "config.toml").write_text(
        '[llm]\nprovider = "openai"\nmodel = "gpt-x"\n', encoding="utf-8")
    secrets.set(PROVIDERS["openai"].key_name, GOOD_KEY)
    result = runner.invoke(cli.app, ["ask", "?"])
    assert result.exit_code == 1
    assert "odtu model use openai" in result.stdout


def test_ask_rejected_key_message(isolated_home, secrets, monkeypatch):
    isolated_home.mkdir(parents=True)
    (isolated_home / "config.toml").write_text(
        '[llm]\nprovider = "openai"\nmodel = "gpt-x"\nallow_remote = true\n', encoding="utf-8")
    secrets.set(PROVIDERS["openai"].key_name, BAD_KEY)

    def handler(request):
        assert request.headers["authorization"] == f"Bearer {BAD_KEY}"
        assert str(request.url) == "https://api.openai.com/v1/chat/completions"
        return httpx.Response(401, json={"error": {"message": f"Incorrect API key provided: {BAD_KEY}"}})

    monkeypatch.setattr(cli, "_llm_http_client",
                        lambda s: make_llm_http_client(s.llm, transport=httpx.MockTransport(handler)))
    result = runner.invoke(cli.app, ["ask", "?"])
    assert result.exit_code == 1
    assert "API key reddedildi" in result.stdout and "odtu model key openai" in result.stdout
    assert BAD_KEY not in result.output


def test_doctor_model_section(isolated_home, secrets):
    isolated_home.mkdir(parents=True)
    (isolated_home / "config.toml").write_text(
        '[llm]\nprovider = "gemini"\nmodel = "gemini-3.8-flash"\nallow_remote = true\n', encoding="utf-8")
    result = runner.invoke(cli.app, ["doctor"])
    assert "Google Gemini: gemini-3.8-flash" in result.stdout
    assert "gemini API key'i yok" in result.stdout


def test_written_config_is_valid_toml_with_quotes(isolated_home, secrets, server):
    result = runner.invoke(cli.app, ["model", "use", "ollama", "-m", 'we"ird\\name'])
    assert result.exit_code == 0, result.output
    assert load_settings().llm.model == 'we"ird\\name'
    assert json.loads(config_text(isolated_home).split("model = ", 1)[1].splitlines()[0]) == 'we"ird\\name'
