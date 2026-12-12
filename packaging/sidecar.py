"""Masaüstü uygulamasının sidecar'ı (PyInstaller giriş noktası): `odtu` CLI'nin kendisi.

Tauri bunu `api --watch-parent` ile başlatır; MCP sync tool'u gibi alt süreçler de aynı ikiliyi
(`sys.executable`) `sync`, `stars sync` argümanlarıyla çağırır.
"""

import multiprocessing
import sys

# Windows konsolu/borusu cp1252 olabilir; Türkçe çıktı UnicodeEncodeError ile çökmesin.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from odtu_asistan.interfaces.cli import app  # noqa: E402

if __name__ == "__main__":
    multiprocessing.freeze_support()
    app(prog_name="odtu")
