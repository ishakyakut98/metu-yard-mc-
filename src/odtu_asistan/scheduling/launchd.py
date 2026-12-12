"""macOS launchd: iki LaunchAgent.

- sync: `odtu sync --background`, belirli aralıklarla ([sync] interval_minutes)
- brief: `odtu brief --notify`, her gün belirli saatte ([brief] time)

Uzun yaşayan daemon yok (mimari §4.6). Plist kullanıcının LaunchAgents dizinine
yazılır ve `launchctl bootstrap gui/<uid>` ile yüklenir. Kurulum kullanıcının
açık komutuyla yapılır (`odtu schedule install`); hiçbir şey kendiliğinden kurulmaz.
"""

from __future__ import annotations

import os
import plistlib
import subprocess
from collections.abc import Sequence
from pathlib import Path

from odtu_asistan.config import HOME_ENV, Settings
from odtu_asistan.scheduling.common import (
    BRIEF_ARGS,
    SYNC_ARGS,
    Runner,
    ScheduleStatus,
    odtu_executable,
    run_cmd,
)

SYNC_LABEL = "tr.odtu-asistan.sync"
BRIEF_LABEL = "tr.odtu-asistan.brief"
LABEL = SYNC_LABEL
LABELS = (SYNC_LABEL, BRIEF_LABEL)
NAME = "launchd"


def _run(cmd: Sequence[str]) -> subprocess.CompletedProcess:
    return run_cmd(cmd)


def agents_dir() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def plist_path(directory: Path | None = None, label: str = SYNC_LABEL) -> Path:
    return (directory or agents_dir()) / f"{label}.plist"


def _base(settings: Settings, label: str, args: list[str], log_prefix: str) -> dict:
    settings.logs_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    plist: dict = {
        "Label": label,
        "ProgramArguments": args,
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "StandardOutPath": str(settings.logs_dir / f"{log_prefix}.out.log"),
        "StandardErrorPath": str(settings.logs_dir / f"{log_prefix}.err.log"),
    }
    if os.environ.get(HOME_ENV):
        plist["EnvironmentVariables"] = {HOME_ENV: str(settings.home)}
    return plist


def build_plist(settings: Settings, executable: str) -> dict:
    plist = _base(settings, SYNC_LABEL, [executable, *SYNC_ARGS], "launchd")
    # Bilgisayar uykudaysa launchd kaçan aralığı uyanınca bir kez çalıştırır.
    plist["StartInterval"] = settings.sync.tick_minutes * 60
    plist["RunAtLoad"] = True
    return plist


def build_brief_plist(settings: Settings, executable: str) -> dict:
    plist = _base(settings, BRIEF_LABEL, [executable, *BRIEF_ARGS], "launchd-brief")
    # Takvim zamanı kaçarsa (uyku) launchd uyanınca bir kez çalıştırır.
    plist["StartCalendarInterval"] = {"Hour": settings.brief.hour, "Minute": settings.brief.minute}
    return plist


def build_plists(settings: Settings, executable: str) -> dict[str, dict]:
    return {SYNC_LABEL: build_plist(settings, executable), BRIEF_LABEL: build_brief_plist(settings, executable)}


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _runner(run: Runner | None) -> Runner:
    # Varsayılan çağrı anında çözülür (tanım anında değil): testler `_run`'ı değiştirebilsin.
    return run or _run


def install(settings: Settings, *, directory: Path | None = None, run: Runner | None = None,
            executable: str | None = None) -> list[Path]:
    run = _runner(run)
    exe = executable or odtu_executable()
    paths = []
    for label, data in build_plists(settings, exe).items():
        path = plist_path(directory, label)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Önce eskisini boşalt (aralık/saat değişmiş olabilir); yüklü değilse hata önemsiz.
        run(["launchctl", "bootout", f"{_domain()}/{label}"])
        with path.open("wb") as f:
            plistlib.dump(data, f)
        os.chmod(path, 0o644)
        res = run(["launchctl", "bootstrap", _domain(), str(path)])
        if res.returncode != 0:
            raise RuntimeError(f"launchctl bootstrap {label} başarısız ({res.returncode}): "
                               f"{(res.stderr or '').strip()}")
        paths.append(path)
    return paths


def uninstall(*, directory: Path | None = None, run: Runner | None = None) -> bool:
    run = _runner(run)
    removed = False
    for label in LABELS:
        path = plist_path(directory, label)
        run(["launchctl", "bootout", f"{_domain()}/{label}"])
        if path.exists():
            path.unlink()
            removed = True
    return removed


def installed_interval(directory: Path | None = None) -> int | None:
    """Kurulu sync plist'inin aralığı (dakika); kurulu değil/okunamıyorsa None."""
    try:
        with plist_path(directory).open("rb") as fh:
            value = plistlib.load(fh).get("StartInterval")
    except (OSError, plistlib.InvalidFileException, ValueError):
        return None
    return int(value) // 60 if isinstance(value, int) else None


def status(*, directory: Path | None = None, run: Runner | None = None) -> list[ScheduleStatus]:
    run = _runner(run)
    out = []
    for label in LABELS:
        path = plist_path(directory, label)
        res = run(["launchctl", "print", f"{_domain()}/{label}"])
        detail = ""
        if res.returncode == 0:
            for line in (res.stdout or "").splitlines():
                line = line.strip()
                if line.startswith(("state =", "last exit code =", "run interval =")):
                    detail += ("; " if detail else "") + line
        out.append(ScheduleStatus(label=label, installed=path.exists(), loaded=res.returncode == 0,
                                  plist=path, detail=detail))
    return out
