"""`odtu mcp install` / `uninstall` ve `odtu init` (gerçek Claude / Antigravity ayarına dokunmadan)."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from odtu_asistan.interfaces import cli
from odtu_asistan.secrets import MOODLE_TOKEN, MemorySecretStore
from odtu_asistan.services import mcp_clients

runner = CliRunner()


@pytest.fixture
def antigravity_config(tmp_path, monkeypatch):
    path = tmp_path / ".gemini" / "config" / "mcp_config.json"
    monkeypatch.setattr(mcp_clients, "antigravity_config_path", lambda: path)
    monkeypatch.setattr(mcp_clients, "odtu_executable", lambda: "/opt/venv/bin/odtu")
    return path


@pytest.fixture
def desktop_config(tmp_path, antigravity_config, monkeypatch):
    path = tmp_path / "Claude" / "claude_desktop_config.json"
    monkeypatch.setattr(mcp_clients, "claude_desktop_config_path", lambda platform=None: path)
    return path


def test_config_paths(monkeypatch):
    monkeypatch.setenv("APPDATA", r"C:\Users\o\AppData\Roaming")
    assert mcp_clients.claude_desktop_config_path("darwin").parts[-4:] == (
        "Library", "Application Support", "Claude", "claude_desktop_config.json")
    assert mcp_clients.claude_desktop_config_path("win32").parts[-2:] == ("Claude", "claude_desktop_config.json")
    monkeypatch.setenv("XDG_CONFIG_HOME", "/x/cfg")
    assert mcp_clients.claude_desktop_config_path("linux") == Path("/x/cfg/Claude/claude_desktop_config.json")
    assert mcp_clients.antigravity_config_path().parts[-3:] == (".gemini", "config", "mcp_config.json")


def test_uvx_entry_for_ephemeral_env():
    exe = "/Users/o/.cache/uv/archive-v0/AbC/bin/odtu"
    entry = mcp_clients.server_entry(exe, uvx="/opt/homebrew/bin/uvx")
    assert entry.args == ["odtu-asistan", "mcp"] and entry.command.endswith("uvx")
    assert mcp_clients.server_entry("/opt/venv/bin/odtu").as_json() == {
        "command": "/opt/venv/bin/odtu", "args": ["mcp"]}


def test_install_keeps_other_servers_and_backs_up(desktop_config):
    desktop_config.parent.mkdir(parents=True)
    original = {"mcpServers": {"other": {"command": "x", "args": []}}, "theme": "dark"}
    desktop_config.write_text(json.dumps(original))
    result = runner.invoke(cli.app, ["mcp", "install"], input="y\n")
    assert result.exit_code == 0, result.output
    data = json.loads(desktop_config.read_text())
    assert data["theme"] == "dark" and data["mcpServers"]["other"] == {"command": "x", "args": []}
    assert data["mcpServers"]["odtu-asistan"] == {"command": "/opt/venv/bin/odtu", "args": ["mcp"]}
    assert json.loads(desktop_config.with_name("claude_desktop_config.json.bak").read_text()) == original

    again = runner.invoke(cli.app, ["mcp", "install"])
    assert "zaten kayıtlı" in again.output

    removed = runner.invoke(cli.app, ["mcp", "uninstall"])
    assert "silindi" in removed.output
    assert json.loads(desktop_config.read_text())["mcpServers"] == {"other": {"command": "x", "args": []}}


def test_install_declined_writes_nothing(desktop_config):
    result = runner.invoke(cli.app, ["mcp", "install"], input="n\n")
    assert result.exit_code == 0 and "Değişiklik yapılmadı" in result.output
    assert not desktop_config.exists()


def test_install_refuses_broken_json(desktop_config):
    desktop_config.parent.mkdir(parents=True)
    desktop_config.write_text("{bozuk")
    result = runner.invoke(cli.app, ["mcp", "install", "-y"])
    assert result.exit_code == 1 and "dokunulmadı" in result.output
    assert desktop_config.read_text() == "{bozuk"


def test_install_warns_about_existing_registration(desktop_config):
    desktop_config.parent.mkdir(parents=True)
    desktop_config.write_text(json.dumps({"mcpServers": {"odtu": {"command": "/a/.venv/bin/odtu",
                                                                     "args": ["mcp"]}}}))
    result = runner.invoke(cli.app, ["mcp", "install", "-y"])
    assert "'odtu' adıyla kayıtlı" in result.output


def test_claude_code_without_cli(desktop_config, monkeypatch):
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    result = runner.invoke(cli.app, ["mcp", "install", "--client", "claude-code"])
    assert result.exit_code == 0
    assert "claude mcp add --scope user odtu-asistan -- /opt/venv/bin/odtu mcp" in result.output


def test_init_runs_steps_in_order(isolated_home, desktop_config, monkeypatch):
    secrets = MemorySecretStore()
    secrets.set(MOODLE_TOKEN, "t")
    monkeypatch.setattr(cli, "_secret_store", lambda: secrets)
    steps = []
    monkeypatch.setattr(cli, "_run_step", lambda args: steps.append(args) or True)
    monkeypatch.setattr(cli, "schedule_backend", lambda: object())
    monkeypatch.setattr(cli.shutil, "which", lambda name: None)
    # mail: hayır, SAIS: hayır, Claude Desktop: evet, arka plan: evet
    result = runner.invoke(cli.app, ["init"], input="n\nn\ny\ny\n")
    assert result.exit_code == 0, result.output
    assert "zaten kayıtlı" in result.output
    assert steps == [["sync"], ["mcp", "install", "--client", "claude-desktop"], ["schedule", "install"]]


def test_antigravity_install_and_targeted_uninstall(desktop_config, antigravity_config):
    desktop_config.parent.mkdir(parents=True)
    desktop_config.write_text(json.dumps({"mcpServers": {"odtu-asistan": {"command": "/opt/venv/bin/odtu",
                                                                             "args": ["mcp"]}}}))
    antigravity_config.parent.mkdir(parents=True)
    original = {"mcpServers": {"other": {"url": "https://mcp.example/mcp"}}}
    antigravity_config.write_text(json.dumps(original))

    result = runner.invoke(cli.app, ["mcp", "install", "--client", "antigravity"], input="y\n")
    assert result.exit_code == 0, result.output
    data = json.loads(antigravity_config.read_text())
    assert data["mcpServers"]["other"] == {"url": "https://mcp.example/mcp"}
    assert data["mcpServers"]["odtu-asistan"] == {"command": "/opt/venv/bin/odtu", "args": ["mcp"]}
    assert json.loads(antigravity_config.with_name("mcp_config.json.bak").read_text()) == original

    again = runner.invoke(cli.app, ["mcp", "install", "--client", "antigravity"])
    assert "Antigravity: zaten kayıtlı" in again.output

    removed = runner.invoke(cli.app, ["mcp", "uninstall", "--client", "antigravity"])
    assert "Antigravity kaydı silindi" in removed.output
    assert json.loads(antigravity_config.read_text())["mcpServers"] == {"other": {"url": "https://mcp.example/mcp"}}
    # Hedefli silme Claude Desktop kaydına dokunmaz.
    assert "odtu-asistan" in json.loads(desktop_config.read_text())["mcpServers"]


def test_init_offers_antigravity_when_agy_present(isolated_home, desktop_config, monkeypatch):
    secrets = MemorySecretStore()
    secrets.set(MOODLE_TOKEN, "t")
    monkeypatch.setattr(cli, "_secret_store", lambda: secrets)
    steps = []
    monkeypatch.setattr(cli, "_run_step", lambda args: steps.append(args) or True)
    monkeypatch.setattr(cli, "schedule_backend", lambda: None)
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/local/bin/agy" if name == "agy" else None)
    # mail: hayır, SAIS: hayır, Claude Desktop: hayır, Antigravity: evet
    result = runner.invoke(cli.app, ["init"], input="n\nn\nn\ny\n")
    assert result.exit_code == 0, result.output
    assert steps == [["sync"], ["mcp", "install", "--client", "antigravity"]]


def test_run_step_invokes_real_command(isolated_home, desktop_config):
    assert cli._run_step(["mcp", "install", "-y"]) is True
    assert cli._run_step(["mcp", "install", "--client", "nope"]) is False
    assert json.loads(desktop_config.read_text())["mcpServers"]["odtu-asistan"]["args"] == ["mcp"]


def test_mcp_startup_helpers_tolerate_locked_keychain(isolated_home, monkeypatch):
    import contextlib

    from keyring.errors import KeyringError

    from odtu_asistan.config import load_settings
    from odtu_asistan.services.sync import draft_pusher
    from odtu_asistan.store.db import connect
    from odtu_asistan.store.repo import Store

    class LockedStore(MemorySecretStore):
        def get(self, key: str) -> str | None:
            raise KeyringError("locked")

    monkeypatch.setattr(cli, "_secret_store", lambda: LockedStore())
    settings = load_settings()
    store = Store(connect(":memory:"))
    with contextlib.ExitStack() as stack:
        assert cli._live_moodle(settings, store, stack) is None
    assert draft_pusher(settings, store, LockedStore()) is None
