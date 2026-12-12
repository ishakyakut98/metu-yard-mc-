"""Linux: systemd kullanıcı zamanlayıcıları (`systemctl --user`).

- sync: `odtu-asistan-sync.timer` → oturum (kullanıcı yöneticisi) başlayınca ve her
  [sync] interval_minutes dakikada bir `odtu sync --background`
- brief: `odtu-asistan-brief.timer` → her gün [brief] time'da `odtu brief --notify`;
  bilgisayar kapalıysa açılınca bir kez (Persistent=true)

Birimler `~/.config/systemd/user/` altına yazılır. systemd yoksa kurulum, yerine konabilecek
crontab satırlarını söyleyerek durur; crontab'a kendiliğinden bir şey yazılmaz.
"""

from __future__ import annotations

import os
import shutil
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

SYNC_LABEL = "odtu-asistan-sync"
BRIEF_LABEL = "odtu-asistan-brief"
LABELS = (SYNC_LABEL, BRIEF_LABEL)
NAME = "systemd"


def _run(cmd: Sequence[str]) -> subprocess.CompletedProcess:
    return run_cmd(cmd)


def _runner(run: Runner | None) -> Runner:
    return run or _run


def units_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / "systemd" / "user"


def plist_path(directory: Path | None = None, label: str = SYNC_LABEL) -> Path:
    """Zamanlayıcı birimi (status/uninstall launchd ile aynı adla çağırır)."""
    return (directory or units_dir()) / f"{label}.timer"


def _quote(arg: str) -> str:
    # systemd ExecStart: her argüman çift tırnakta; ters bölü, tırnak ve % kaçırılır.
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def _service(settings: Settings, executable: str, args: Sequence[str], what: str) -> str:
    lines = [
        "[Unit]",
        f"Description=ODTÜ Asistan {what}",
        "",
        "[Service]",
        "Type=oneshot",
        "ExecStart=" + " ".join(_quote(a) for a in [executable, *args]),
        "Nice=10",
        "IOSchedulingClass=idle",
    ]
    if os.environ.get(HOME_ENV):
        lines.append("Environment=" + _quote(f"{HOME_ENV}={settings.home}"))
    return "\n".join(lines) + "\n"


def build_units(settings: Settings, executable: str) -> dict[str, str]:
    """Dosya adı → içerik."""
    interval = settings.sync.tick_minutes
    return {
        f"{SYNC_LABEL}.service": _service(settings, executable, SYNC_ARGS, "sync"),
        f"{SYNC_LABEL}.timer": (
            "[Unit]\nDescription=ODTÜ Asistan arka plan sync'i\n\n"
            f"[Timer]\nOnStartupSec=2min\nOnUnitActiveSec={interval}min\nUnit={SYNC_LABEL}.service\n\n"
            "[Install]\nWantedBy=timers.target\n"),
        f"{BRIEF_LABEL}.service": _service(settings, executable, BRIEF_ARGS, "sabah özeti"),
        f"{BRIEF_LABEL}.timer": (
            "[Unit]\nDescription=ODTÜ Asistan sabah özeti\n\n"
            f"[Timer]\nOnCalendar=*-*-* {settings.brief.hour:02d}:{settings.brief.minute:02d}:00\n"
            f"Persistent=true\nUnit={BRIEF_LABEL}.service\n\n"
            "[Install]\nWantedBy=timers.target\n"),
    }


def cron_lines(settings: Settings, executable: str) -> list[str]:
    """systemd olmayan sistemler için elle eklenebilecek crontab satırları."""
    exe = executable.replace(" ", "\\ ")
    every = settings.sync.tick_minutes
    sync_spec = f"*/{every} * * * *" if every < 60 else f"0 */{max(1, every // 60)} * * *"
    return [f"{sync_spec} {exe} {' '.join(SYNC_ARGS)}",
            f"{settings.brief.minute} {settings.brief.hour} * * * {exe} {' '.join(BRIEF_ARGS)}"]


def has_systemctl() -> bool:
    return shutil.which("systemctl") is not None


def _systemctl(run: Runner, *args: str) -> subprocess.CompletedProcess:
    return run(["systemctl", "--user", *args])


def install(settings: Settings, *, directory: Path | None = None, run: Runner | None = None,
            executable: str | None = None) -> list[Path]:
    run = _runner(run)
    exe = executable or odtu_executable()
    if run is _run and not has_systemctl():
        raise RuntimeError("systemd bulunamadı. Bunun yerine `crontab -e` ile şu satırları ekleyebilirsin:\n  "
                           + "\n  ".join(cron_lines(settings, exe)))
    target = directory or units_dir()
    target.mkdir(parents=True, exist_ok=True)
    for name, text in build_units(settings, exe).items():
        (target / name).write_text(text, encoding="utf-8")
    res = _systemctl(run, "daemon-reload")
    if res.returncode != 0:
        raise RuntimeError(f"systemctl --user daemon-reload başarısız ({res.returncode}): "
                           f"{(res.stderr or '').strip()}")
    paths = []
    for label in LABELS:
        res = _systemctl(run, "enable", "--now", f"{label}.timer")
        if res.returncode != 0:
            raise RuntimeError(f"systemctl --user enable {label}.timer başarısız ({res.returncode}): "
                               f"{(res.stderr or '').strip()}")
        paths.append(plist_path(target, label))
    return paths


def uninstall(*, directory: Path | None = None, run: Runner | None = None) -> bool:
    run = _runner(run)
    target = directory or units_dir()
    removed = False
    for label in LABELS:
        _systemctl(run, "disable", "--now", f"{label}.timer")
        for suffix in (".timer", ".service"):
            path = target / f"{label}{suffix}"
            if path.exists():
                path.unlink()
                removed = True
    _systemctl(run, "daemon-reload")
    return removed


def status(*, directory: Path | None = None, run: Runner | None = None) -> list[ScheduleStatus]:
    run = _runner(run)
    out = []
    for label in LABELS:
        path = plist_path(directory, label)
        res = _systemctl(run, "show", f"{label}.timer", "--property=ActiveState,LastTriggerUSec,NextElapseUSecRealtime")
        props = dict(line.split("=", 1) for line in (res.stdout or "").splitlines() if "=" in line)
        loaded = res.returncode == 0 and props.get("ActiveState") == "active"
        detail = "; ".join(f"{k} = {v}" for k, v in (("son", props.get("LastTriggerUSec")),
                                                     ("sonraki", props.get("NextElapseUSecRealtime"))) if v)
        out.append(ScheduleStatus(label=label, installed=path.exists(), loaded=loaded, plist=path, detail=detail))
    return out
