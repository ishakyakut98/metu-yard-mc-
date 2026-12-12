"""Zamanlayıcıların ortak parçaları (launchd, Windows Görev Zamanlayıcı, systemd).

Her arka uç aynı iki işi kurar: `odtu sync --background` (aralıklı ve oturum açılınca) ve
`odtu brief --notify` (her gün [brief] time). Hiçbiri kendiliğinden kurulmaz; kurulum
kullanıcının açık komutuyla yapılır (`odtu schedule install`).
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

Runner = Callable[[Sequence[str]], subprocess.CompletedProcess]

EXECUTABLE_NAMES = ("odtu", "odtu-asistan")
SYNC_ARGS = ("sync", "--background")
BRIEF_ARGS = ("brief", "--notify")


def run_cmd(cmd: Sequence[str]) -> subprocess.CompletedProcess:
    return subprocess.run(list(cmd), capture_output=True, text=True, check=False)


@dataclass(frozen=True)
class ScheduleStatus:
    label: str
    installed: bool
    loaded: bool
    plist: Path  # iş tanımının dosyası (plist, görev XML'i ya da systemd birimi)
    detail: str = ""


def odtu_executable() -> str:
    """Çalışan `odtu` komutunun mutlak yolu (venv ya da `uv tool` betiği; Windows'ta .exe)."""
    argv0 = Path(sys.argv[0])
    if argv0.stem in EXECUTABLE_NAMES and argv0.exists():
        return str(argv0.resolve())
    for name in EXECUTABLE_NAMES:
        found = shutil.which(name)
        if found:
            return str(Path(found).resolve())
    raise FileNotFoundError("odtu komutu bulunamadı; `uv tool install odtu-asistan` ile kurun "
                            "ya da depoda `uv run odtu schedule install` çalıştırın")


def is_ephemeral(executable: str) -> bool:
    """uvx'in önbellekteki geçici ortamı mı (ör. ~/.cache/uv/archive-v0/...)? Bu yol kalıcı değildir."""
    return any(part.startswith("archive-v") for part in Path(executable).parts)
