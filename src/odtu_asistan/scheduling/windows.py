"""Windows: Görev Zamanlayıcı (`schtasks`), `\\OdtuAsistan\\` klasöründe iki görev.

- sync: oturum açılınca ve her [sync] interval_minutes dakikada bir `odtu sync --background`
- brief: her gün [brief] time'da `odtu brief --notify`; kaçarsa ilk fırsatta (StartWhenAvailable)

Görevler yalnızca bu kullanıcı oturumundayken ve yönetici yetkisi olmadan çalışır. Konsol
penceresi açılmasın diye mümkünse `pythonw.exe -m odtu_asistan` çalıştırılır. Görev XML'i
veri dizinindeki `tasks/` altında da tutulur (durum ve kaldırma için).
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from odtu_asistan.config import HOME_ENV, Settings, resolve_home
from odtu_asistan.scheduling.common import (
    BRIEF_ARGS,
    SYNC_ARGS,
    Runner,
    ScheduleStatus,
    odtu_executable,
    run_cmd,
)

FOLDER = "\\OdtuAsistan\\"
SYNC_LABEL = "sync"
BRIEF_LABEL = "brief"
LABELS = (SYNC_LABEL, BRIEF_LABEL)
NAME = "Görev Zamanlayıcı"

_NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"


def _run(cmd: Sequence[str]) -> subprocess.CompletedProcess:
    return run_cmd(cmd)


def _runner(run: Runner | None) -> Runner:
    return run or _run


def task_name(label: str) -> str:
    return FOLDER + label


def tasks_dir() -> Path:
    return resolve_home() / "tasks"


def plist_path(directory: Path | None = None, label: str = SYNC_LABEL) -> Path:
    return (directory or tasks_dir()) / f"{label}.xml"


def command_line(executable: str | None = None) -> tuple[str, list[str]]:
    """(program, önek argümanlar). Verilmezse pencere açmayan pythonw tercih edilir."""
    if executable:
        return executable, []
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if pythonw.exists():
        return str(pythonw), ["-m", "odtu_asistan"]
    return odtu_executable(), []


def _user() -> str:
    domain = os.environ.get("USERDOMAIN", "")
    user = os.environ.get("USERNAME", "")
    return f"{domain}\\{user}" if domain else user


def _task_xml(description: str, triggers: str, program: str, args: Sequence[str]) -> str:
    arguments = subprocess.list2cmdline(list(args))
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        f'<Task version="1.2" xmlns="{_NS}">\n'
        f"  <RegistrationInfo><Description>{escape(description)}</Description></RegistrationInfo>\n"
        f"  <Triggers>\n{triggers}  </Triggers>\n"
        '  <Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType>'
        "<RunLevel>LeastPrivilege</RunLevel></Principal></Principals>\n"
        "  <Settings>\n"
        "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
        "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
        "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
        "    <StartWhenAvailable>true</StartWhenAvailable>\n"
        "    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>\n"
        "    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>\n"
        "    <Priority>7</Priority>\n"
        "  </Settings>\n"
        '  <Actions Context="Author"><Exec>'
        f"<Command>{escape(program)}</Command><Arguments>{escape(arguments)}</Arguments>"
        "</Exec></Actions>\n"
        "</Task>\n"
    )


def build_tasks(settings: Settings, executable: str | None = None, *,
                now: datetime | None = None) -> dict[str, str]:
    program, prefix = command_line(executable)
    start = (now or datetime.now()).replace(microsecond=0).isoformat()
    interval = f"PT{settings.sync.tick_minutes}M"
    repeat = (f"<Repetition><Interval>{interval}</Interval>"
              "<StopAtDurationEnd>false</StopAtDurationEnd></Repetition>")
    sync_triggers = (
        f"    <LogonTrigger><Enabled>true</Enabled><UserId>{escape(_user())}</UserId>{repeat}</LogonTrigger>\n"
        f"    <TimeTrigger><Enabled>true</Enabled><StartBoundary>{start}</StartBoundary>{repeat}</TimeTrigger>\n")
    brief_start = f"2026-01-01T{settings.brief.hour:02d}:{settings.brief.minute:02d}:00"
    brief_triggers = (
        f"    <CalendarTrigger><Enabled>true</Enabled><StartBoundary>{brief_start}</StartBoundary>"
        "<ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger>\n")
    return {
        SYNC_LABEL: _task_xml("ODTÜ Asistan arka plan sync'i", sync_triggers, program, [*prefix, *SYNC_ARGS]),
        BRIEF_LABEL: _task_xml("ODTÜ Asistan sabah özeti", brief_triggers, program, [*prefix, *BRIEF_ARGS]),
    }


def install(settings: Settings, *, directory: Path | None = None, run: Runner | None = None,
            executable: str | None = None) -> list[Path]:
    run = _runner(run)
    if os.environ.get(HOME_ENV):
        # Görev Zamanlayıcı ortam değişkeni taşımaz; görev varsayılan veri dizinini kullanırdı.
        raise RuntimeError(f"{HOME_ENV} ayarlıyken Windows görevi kurulamaz (görev bu değişkeni görmez).")
    target = directory or tasks_dir()
    target.mkdir(parents=True, exist_ok=True)
    paths = []
    for label, xml in build_tasks(settings, executable).items():
        path = plist_path(target, label)
        path.write_text(xml, encoding="utf-16")
        res = run(["schtasks", "/Create", "/TN", task_name(label), "/XML", str(path), "/F"])
        if res.returncode != 0:
            raise RuntimeError(f"schtasks /Create {label} başarısız ({res.returncode}): "
                               f"{(res.stderr or res.stdout or '').strip()}")
        paths.append(path)
    return paths


def uninstall(*, directory: Path | None = None, run: Runner | None = None) -> bool:
    run = _runner(run)
    removed = False
    for label in LABELS:
        res = run(["schtasks", "/Delete", "/TN", task_name(label), "/F"])
        removed = removed or res.returncode == 0
        path = plist_path(directory, label)
        if path.exists():
            path.unlink()
            removed = True
    return removed


_INFO = ("$i = Get-ScheduledTaskInfo -TaskPath '\\OdtuAsistan\\' -TaskName $args[0]; "
         "\"son sonuç = $($i.LastTaskResult); sonraki = $($i.NextRunTime.ToString('s'))\"")


def status(*, directory: Path | None = None, run: Runner | None = None) -> list[ScheduleStatus]:
    run = _runner(run)
    out = []
    for label in LABELS:
        path = plist_path(directory, label)
        res = run(["schtasks", "/Query", "/TN", task_name(label)])
        detail = ""
        if res.returncode == 0:
            info = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _INFO, label])
            if info.returncode == 0:
                detail = (info.stdout or "").strip()
        out.append(ScheduleStatus(label=label, installed=path.exists(), loaded=res.returncode == 0,
                                  plist=path, detail=detail))
    return out
