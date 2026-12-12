"""Arka plan işleri: platforma göre launchd (macOS), Görev Zamanlayıcı (Windows), systemd (Linux)."""

from __future__ import annotations

import sys
from types import ModuleType


def backend(platform: str | None = None) -> ModuleType | None:
    """Bu platformun zamanlayıcı modülü; desteklenmiyorsa None.

    Her modül aynı yüzü sunar: `NAME`, `SYNC_LABEL`, `LABELS`, `install(settings)`,
    `uninstall()`, `status()`.
    """
    platform = platform or sys.platform
    if platform == "darwin":
        from odtu_asistan.scheduling import launchd
        return launchd
    if platform == "win32":
        from odtu_asistan.scheduling import windows
        return windows
    if platform.startswith("linux"):
        from odtu_asistan.scheduling import systemd
        return systemd
    return None
