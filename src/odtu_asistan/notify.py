"""Masaüstü bildirimleri: macOS (osascript), Windows (PowerShell toast), Linux (notify-send).

Bildirim metni Moodle/SAIS'ten gelen güvenilmez başlıklar içerir. Bu yüzden hiçbir zaman
betiğin parçası olmaz: macOS'ta osascript'e **argüman** (argv), Windows'ta sabit PowerShell
betiğine **ortam değişkeni** olarak (betik onu `CreateTextNode` ile düz metin yapar), Linux'ta
notify-send'e argüman olarak verilir (gövdedeki işaretleme kaçırılır).
"""

from __future__ import annotations

import html
import logging
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Protocol

from odtu_asistan.services.changes import change_view, describe_change, is_important
from odtu_asistan.store import read
from odtu_asistan.store.repo import Store
from odtu_asistan.timeutil import to_iso

log = logging.getLogger(__name__)

TITLE_MAX = 80
BODY_MAX = 240
LOOKBACK = timedelta(days=3)  # daha eski bildirilmemiş değişiklik artık "haber" değil
LINES = 3

_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_SCRIPT = ("on run argv\n"
           "display notification (item 2 of argv) with title (item 1 of argv)\n"
           "end run")


def _clip(text: str, n: int) -> str:
    # Satırlar korunur; sekmeler tek boşluğa iner, diğer kontrol karakterleri atılır.
    text = _CTRL_RE.sub("", text.replace("\t", " "))
    text = "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())
    return text if len(text) <= n else text[: n - 1] + "…"


# Windows: sabit betik; metin yalnızca $env:BILKENT_NOTIFY_* üzerinden gelir.
TITLE_ENV = "BILKENT_NOTIFY_TITLE"
BODY_ENV = "BILKENT_NOTIFY_BODY"
_PS_APP_ID = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"
_PS_SCRIPT = (
    "$ErrorActionPreference = 'Stop'\n"
    "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
    "ContentType = WindowsRuntime] > $null\n"
    "$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
    "[Windows.UI.Notifications.ToastTemplateType]::ToastText02)\n"
    "$n = $t.GetElementsByTagName('text')\n"
    f"$n.Item(0).AppendChild($t.CreateTextNode($env:{TITLE_ENV})) > $null\n"
    f"$n.Item(1).AppendChild($t.CreateTextNode($env:{BODY_ENV})) > $null\n"
    f"[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{_PS_APP_ID}')"
    ".Show([Windows.UI.Notifications.ToastNotification]::new($t))\n"
)


def _run(cmd: Sequence[str], env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(list(cmd), capture_output=True, text=True, timeout=10, check=False, env=env)


def _send(cmd: Sequence[str], what: str, env: dict[str, str] | None = None) -> bool:
    try:
        res = _run(cmd, env) if env is not None else _run(cmd)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("bildirim gönderilemedi: %s", type(exc).__name__)
        return False
    if res.returncode != 0:
        log.warning("bildirim gönderilemedi (%s %d)", what, res.returncode)
        return False
    return True


class Notifier(Protocol):
    def send(self, title: str, body: str) -> bool: ...


class MacNotifier:
    def send(self, title: str, body: str) -> bool:
        cmd = ["osascript", "-e", _SCRIPT, _clip(title, TITLE_MAX), _clip(body, BODY_MAX)]
        return _send(cmd, "osascript")


class WindowsNotifier:
    def send(self, title: str, body: str) -> bool:
        env = {**os.environ, TITLE_ENV: _clip(title, TITLE_MAX), BODY_ENV: _clip(body, BODY_MAX)}
        cmd = ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", _PS_SCRIPT]
        return _send(cmd, "powershell", env)


class LinuxNotifier:
    def send(self, title: str, body: str) -> bool:
        # Bildirim sunucuları gövdede basit HTML işaretlemesini yorumlayabilir: kaçırılır.
        cmd = ["notify-send", "--app-name=ODTÜ Asistan", "--",
               _clip(title, TITLE_MAX), html.escape(_clip(body, BODY_MAX), quote=False)]
        return _send(cmd, "notify-send")


class NullNotifier:
    def send(self, title: str, body: str) -> bool:
        return False


def default_notifier(platform: str | None = None) -> Notifier:
    """Bu platformun bildirimcisi; gönderecek araç yoksa hiçbir şey göstermeyen NullNotifier."""
    platform = platform or sys.platform
    if platform == "darwin":
        return MacNotifier()
    if platform == "win32":
        return WindowsNotifier()
    if platform.startswith("linux") and shutil.which("notify-send"):
        return LinuxNotifier()
    return NullNotifier()


class StampOnlyNotifier:
    """Bir şey göstermez ama 'gönderildi' der: değişiklikler başka yoldan (terminal, sabah
    özeti) gösterildiğinde bildirilmiş sayılsın ve sonra ayrıca bildirim gelmesin."""

    def send(self, title: str, body: str) -> bool:
        return True


class RecordingNotifier:
    """Testler için: gönderilenleri tutar."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def send(self, title: str, body: str) -> bool:
        self.sent.append((title, body))
        return True


def notify_changes(store: Store, notifier: Notifier, now: datetime, tz: str) -> int:
    """Bildirilmemiş önemli değişiklikleri tek bildirimde toplar. Kaç tanesini bildirdiğini döner.

    Bakılan tüm satırlar (önemsizler dahil) `notified_at` ile damgalanır ki bir daha
    taranmasın. Bildirim gönderilemezse damga atılmaz; bir sonraki sync yeniden dener.
    """
    rows = read.changes(store.conn, to_iso(now - LOOKBACK), unnotified_only=True)
    if not rows:
        return 0
    important = [r for r in rows if is_important(r, now)]
    if important:
        views = [change_view(r, now, tz) for r in important]
        lines = [f"{v['course'] or '-'} · {describe_change(v)}" for v in views[:LINES]]
        if len(views) > LINES:
            lines.append(f"+{len(views) - LINES} daha — `odtu changes`")
        title = (f"Bilkent: {len(views)} önemli değişiklik" if len(views) > 1
                 else f"Bilkent: {views[0]['course'] or 'değişiklik'}")
        if not notifier.send(title, "\n".join(lines)):
            return 0
    with store.transaction():
        store.mark_changes_notified([r["id"] for r in rows], to_iso(now))
    return len(important)
