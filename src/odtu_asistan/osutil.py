"""İşletim sistemine göre değişen küçük işler (pano)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys


def _clipboard_command(platform: str) -> tuple[list[str], str] | None:
    """(komut, metin kodlaması); uygun araç yoksa None."""
    if platform == "darwin":
        return ["pbcopy"], "utf-8"
    if platform == "win32":
        return ["clip"], "utf-16-le"  # clip.exe Unicode'u UTF-16 olarak okur
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("wl-copy"):
        return ["wl-copy"], "utf-8"
    if shutil.which("xclip"):
        return ["xclip", "-selection", "clipboard"], "utf-8"
    if shutil.which("xsel"):
        return ["xsel", "--clipboard", "--input"], "utf-8"
    return None


def copy_to_clipboard(text: str, platform: str | None = None) -> bool:
    found = _clipboard_command(platform or sys.platform)
    if found is None:
        return False
    cmd, encoding = found
    try:
        subprocess.run(cmd, input=text.encode(encoding), check=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return True
