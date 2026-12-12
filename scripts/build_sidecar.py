"""Tauri sidecar'ını üretir: ui/src-tauri/binaries/odtu-api-<hedef üçlüsü>[.exe]

PyInstaller tek dosya; içinde Python, odtu_asistan (MCP Apps HTML'leri dahil), FastAPI/uvicorn
ve STARS girişi için Playwright sürücüsü vardır (tarayıcı değil: kurulu Chrome/Edge kullanılır).
Tauri, externalBin adının sonuna derlendiği platformun üçlüsünü ekler; bu yüzden ad `rustc -vV`'den alınır.

    uv run python scripts/build_sidecar.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "ui" / "src-tauri" / "binaries"
PYINSTALLER = "pyinstaller==6.22.3"


def target_triple() -> str:
    out = subprocess.run(["rustc", "-vV"], capture_output=True, text=True, check=True).stdout
    for line in out.splitlines():
        if line.startswith("host:"):
            return line.split(":", 1)[1].strip()
    raise SystemExit("rustc -vV hedef üçlüsünü vermedi")


def main() -> None:
    if not list((ROOT / "src" / "odtu_asistan" / "ui_dist").glob("*.html")):
        raise SystemExit("ui_dist boş: önce `cd ui && npm run build`")
    name = f"odtu-api-{target_triple()}"
    work = ROOT / "build" / "sidecar"
    shutil.rmtree(work, ignore_errors=True)
    cmd = [
        "uv", "run", "--extra", "app", "--with", PYINSTALLER,
        "pyinstaller", "--noconfirm", "--onefile", "--console", "--name", name,
        "--distpath", str(OUT), "--workpath", str(work / "work"), "--specpath", str(work),
        "--collect-data", "odtu_asistan",
        "--collect-submodules", "odtu_asistan",
        "--collect-submodules", "uvicorn",
        "--collect-submodules", "keyring",
        "--collect-all", "playwright",
        "--copy-metadata", "keyring",
        str(ROOT / "packaging" / "sidecar.py"),
    ]
    print("$", " ".join(cmd))
    subprocess.run(cmd, cwd=ROOT, check=True)
    exe = OUT / (name + (".exe" if sys.platform == "win32" else ""))
    print(f"Sidecar: {exe} ({exe.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
