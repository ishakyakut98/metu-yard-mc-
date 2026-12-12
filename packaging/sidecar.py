"""Masaüstü uygulamasının sidecar'ı (PyInstaller giriş noktası): `odtu` CLI'nin kendisi.

Tauri bunu `api --watch-parent` ile başlatır; MCP sync tool'u gibi alt süreçler de aynı ikiliyi
(`sys.executable`) `sync`, `stars sync` argümanlarıyla çağırır.
"""

import multiprocessing

from odtu_asistan.interfaces.cli import app

if __name__ == "__main__":
    multiprocessing.freeze_support()
    app(prog_name="odtu")
