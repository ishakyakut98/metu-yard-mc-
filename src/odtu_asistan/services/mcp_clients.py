"""MCP istemcilerine (Claude Desktop, Claude Code, Antigravity) `odtu mcp`'yi kaydetmek.

Claude Desktop ve Antigravity ayar dosyalarında yalnızca `mcpServers["odtu-asistan"]` yazılır; diğer anahtarlar
ve sunucular olduğu gibi kalır, yazmadan önce `.bak` yedeği alınır. Komut mutlak yoldur
(masaüstü istemcileri PATH'i görmeyebilir). `uvx` ile geçici ortamdan çalışılıyorsa kayıt da `uvx`
üzerinden yapılır: geçici ortamın yolu önbellek temizlenince kaybolur.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from odtu_asistan.scheduling.common import odtu_executable, is_ephemeral

SERVER_NAME = "odtu-asistan"
PACKAGE = "odtu-asistan"


@dataclass(frozen=True)
class ServerEntry:
    command: str
    args: list[str]

    def as_json(self) -> dict:
        return {"command": self.command, "args": list(self.args)}


def claude_desktop_config_path(platform: str | None = None) -> Path:
    platform = platform or sys.platform
    if platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    if platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / "Claude" / "claude_desktop_config.json"
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / "Claude" / "claude_desktop_config.json"


def antigravity_config_path() -> Path:
    return Path.home() / ".gemini" / "config" / "mcp_config.json"


def server_entry(executable: str | None = None, *, uvx: str | None = None) -> ServerEntry:
    exe = executable or odtu_executable()
    if is_ephemeral(exe):
        found = uvx or shutil.which("uvx")
        if found:
            return ServerEntry(str(Path(found).resolve()), [PACKAGE, "mcp"])
    return ServerEntry(exe, ["mcp"])


def _looks_like_ours(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    command = Path(str(entry.get("command", ""))).stem
    args = [str(a) for a in entry.get("args") or []]
    return "mcp" in args and (command in ("odtu", "odtu-asistan") or PACKAGE in args)


@dataclass(frozen=True)
class DesktopPlan:
    path: Path
    config: dict          # yazılacak tam içerik
    existing_name: str | None  # aynı sunucu başka adla zaten kayıtlıysa o ad
    changed: bool


def plan_desktop_install(path: Path, entry: ServerEntry) -> DesktopPlan:
    config: dict = {}
    if path.exists():
        text = path.read_text(encoding="utf-8").strip()
        if text:
            config = json.loads(text)  # bozuk JSON'a yazılmaz: hata yukarı gider
            if not isinstance(config, dict):
                raise ValueError("ayar dosyası bir JSON nesnesi değil")
    servers = config.get("mcpServers")
    if servers is not None and not isinstance(servers, dict):
        raise ValueError("mcpServers bir JSON nesnesi değil")
    servers = dict(servers or {})
    existing = next((name for name, e in servers.items() if name != SERVER_NAME and _looks_like_ours(e)), None)
    changed = servers.get(SERVER_NAME) != entry.as_json()
    servers[SERVER_NAME] = entry.as_json()
    return DesktopPlan(path=path, config={**config, "mcpServers": servers}, existing_name=existing,
                       changed=changed)


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def apply_desktop(plan: DesktopPlan) -> None:
    _write_json(plan.path, plan.config)


def remove_desktop(path: Path) -> bool:
    if not path.exists():
        return False
    config = json.loads(path.read_text(encoding="utf-8") or "{}")
    servers = config.get("mcpServers") or {}
    if SERVER_NAME not in servers:
        return False
    servers = {k: v for k, v in servers.items() if k != SERVER_NAME}
    _write_json(path, {**config, "mcpServers": servers})
    return True


def claude_code_command(entry: ServerEntry) -> list[str]:
    return ["claude", "mcp", "add", "--scope", "user", SERVER_NAME, "--", entry.command, *entry.args]
