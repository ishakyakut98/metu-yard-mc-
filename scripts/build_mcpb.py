"""Claude Desktop eklentisi (.mcpb) üretir: dist/odtu-asistan-<sürüm>.mcpb

Adımlar: (isteğe bağlı) UI derlemesi → build/mcpb/ altına paket ağacı (manifest, pyproject,
uv.lock, src/, server.py, icon) → `npx @anthropic-ai/mcpb validate` ve `pack`.
Manifest'teki tool listesi sunucunun gerçek tool listesinden üretilir (tek kaynak).

    uv run python scripts/build_mcpb.py [--skip-ui] [--no-pack]
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STAGE = ROOT / "build" / "mcpb"
MCPB = ["npx", "-y", "@anthropic-ai/mcpb@2.1.2"]


def _run(cmd: list[str], cwd: Path) -> None:
    print("$", " ".join(cmd))
    subprocess.run(cmd, cwd=cwd, check=True, shell=sys.platform == "win32")


def tool_list() -> list[dict[str, str]]:
    from odtu_asistan.harness.tools import Level
    from odtu_asistan.interfaces.mcp_server import SYNC_TOOL, mcp_tools
    from odtu_asistan.tools.read import build_registry

    tools = mcp_tools(build_registry(Level.DRAFT)) + [SYNC_TOOL]
    # Manifest kısa açıklama ister: ilk cümle.
    return [{"name": t.name, "description": (t.description or "").split(". ")[0].strip()[:200]} for t in tools]


def manifest(version: str) -> dict:
    data = json.loads((ROOT / "packaging" / "mcpb" / "manifest.template.json").read_text(encoding="utf-8"))
    data["version"] = version
    data["tools"] = tool_list()
    return data


def stage(version: str) -> Path:
    if not list((ROOT / "src" / "odtu_asistan" / "ui_dist").glob("*.html")):
        raise SystemExit("ui_dist boş: önce `cd ui && npm run build` (ya da --skip-ui olmadan çalıştır)")
    shutil.rmtree(STAGE, ignore_errors=True)
    STAGE.mkdir(parents=True)
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(ROOT / "src" / "odtu_asistan", STAGE / "src" / "odtu_asistan", ignore=ignore)
    for name in ("pyproject.toml", "uv.lock", "README.md"):
        shutil.copy2(ROOT / name, STAGE / name)
    shutil.copy2(ROOT / "packaging" / "mcpb" / "server.py", STAGE / "server.py")
    shutil.copy2(ROOT / "packaging" / "icon.png", STAGE / "icon.png")
    (STAGE / "manifest.json").write_text(json.dumps(manifest(version), indent=2, ensure_ascii=False) + "\n",
                                         encoding="utf-8")
    return STAGE


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-ui", action="store_true", help="UI'ı yeniden derleme (ui_dist hazır)")
    ap.add_argument("--no-pack", action="store_true", help="Yalnızca build/mcpb/ ağacını kur")
    args = ap.parse_args()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    if not args.skip_ui:
        _run(["npm", "ci"], ROOT / "ui")
        _run(["npm", "run", "build"], ROOT / "ui")
    staged = stage(version)
    print(f"Paket ağacı: {staged}")
    if args.no_pack:
        return
    out = ROOT / "dist" / f"odtu-asistan-{version}.mcpb"
    out.parent.mkdir(exist_ok=True)
    _run([*MCPB, "validate", "manifest.json"], staged)
    _run([*MCPB, "pack", ".", str(out)], staged)
    print(f"Eklenti: {out}")


if __name__ == "__main__":
    main()
