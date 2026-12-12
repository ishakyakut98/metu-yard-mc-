"""Masaüstü uygulamasının (Tauri) Python köprüsü: yalnızca 127.0.0.1'de, tek seferlik token'lı HTTP API.

- Tool'lar MCP sunucusuyla aynı kaynaktan gelir (`build_registry`, `WRITE_TOOLS`); sonuç biçimi de
  aynıdır (`content`, `structuredContent`, `isError`), böylece görünümler iki yerde aynı çalışır.
- Yazan tool'lar iki adımlıdır: ilk çağrı yalnızca `confirmation` (özet + önizleme + durum) döner;
  uygulama kullanıcıya sorar, açık "evet"te aynı çağrı `confirm: <durum>` ile tekrarlanır. Özet bu
  arada değiştiyse eski onay geçmez.
- Her istek `Authorization: Bearer <token>` ister; Host başlığı yalnızca 127.0.0.1/localhost olabilir
  (DNS rebinding'e karşı). Token ve port açılışta stdout'a tek JSON satırı olarak basılır, başka yere
  yazılmaz. Şifreler (kurulum uçları) loglanmaz, yalnızca keychain'e gider.
- Moodle'a yazan teslim (`submit_assignment`) burada da yoktur.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
from dataclasses import dataclass
from collections.abc import AsyncIterator, Callable
from typing import Any

import anyio
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from odtu_asistan.config import Settings, ensure_home, write_table_keys
from odtu_asistan.harness.tools import Level, Registry, ToolContext
from odtu_asistan.interfaces.mcp_server import EXCLUDED, SYNC_ARGS, Syncer, _run_cli, _state, run_sync
from odtu_asistan.secrets import IMAP_PASSWORD, MOODLE_TOKEN
from odtu_asistan.store import read
from odtu_asistan.tools.grades import WRITE_TOOLS, WriteTool
from odtu_asistan.tools.read import build_registry

ALLOWED_ORIGINS = ["tauri://localhost", "http://tauri.localhost", "https://tauri.localhost"]
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
DEV_ORIGIN_ENV = "BILKENT_API_DEV_ORIGIN"


class ToolCall(BaseModel):
    arguments: dict[str, Any] = {}
    confirm: str | None = None


class SyncCall(BaseModel):
    source: str = "all"


class Credentials(BaseModel):
    username: str  # mail kurulumunda adres
    password: str


def tool_body(body: dict[str, Any]) -> dict[str, Any]:
    """MCP'deki `_result` ile aynı biçim (görünümlerin `toToolResult`'u ikisini de okur)."""
    return {"content": [{"type": "text", "text": json.dumps(body, ensure_ascii=False, indent=1)}],
            "structuredContent": body, "isError": "error" in body}


@dataclass
class Setup:
    """Kurulum uçlarının bağımlılıkları (testler sahtesini verir)."""

    moodle: Any   # (username, password) -> (ok, message)
    mail: Any     # (address, password) -> (ok, message)
    stars: Any    # () -> (ok, message)
    status: Any   # () -> dict
    mcp_install: Any = None       # (client) -> (ok, message); client: claude-desktop | claude-code | antigravity
    schedule_install: Any = None  # () -> (ok, message)


# Canlı sync adımlarının arayüzdeki adı (SYNC_ARGS'taki komutlar).
STEP_LABELS = {"sync": "ODTÜClass ve mail", "stars": "SAIS", "sais": "SAIS"}
SyncStep = Callable[[list[str]], dict[str, Any]]
MCP_INSTALL_CLIENTS = ("claude-desktop", "claude-code", "antigravity")


class McpInstallCall(BaseModel):
    client: str = "claude-desktop"


def build_app(tool_ctx: ToolContext, token: str, *, setup: Setup | None = None,
              registry: Registry | None = None, writes: tuple[WriteTool, ...] = WRITE_TOOLS,
              syncer: Syncer | None = run_sync, sync_step: SyncStep | None = _run_cli) -> Any:
    registry = registry or build_registry(Level.DRAFT)
    tool_ctx.client = "app"
    # Uç fonksiyonları iş parçacığı havuzunda çalışır; tek SQLite bağlantısına erişim sırayla olur.
    db_lock = threading.Lock()
    write_by_name = {w.name: w for w in writes}

    def check(request: Request) -> None:
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
        if host not in ALLOWED_HOSTS:
            raise HTTPException(403, "host")
        got = request.headers.get("authorization", "")
        if not secrets.compare_digest(got.encode(), f"Bearer {token}".encode()):
            raise HTTPException(401, "token")

    app = FastAPI(title="ODTÜ Asistan", docs_url=None, redoc_url=None, openapi_url=None,
                  dependencies=[Depends(check)])
    # `tauri dev` ön yüzü yerel geçici sunucudan (http://localhost:1430) açar; yalnızca geliştirme
    # derlemesi bu değişkeni verir. Token yine gerekir.
    dev_origin = r"http://(localhost|127\.0\.0\.1):\d+" if os.environ.get(DEV_ORIGIN_ENV) == "1" else None
    app.add_middleware(CORSMiddleware, allow_origins=ALLOWED_ORIGINS, allow_origin_regex=dev_origin,
                       allow_methods=["GET", "POST"], allow_headers=["authorization", "content-type"])

    @app.get("/tools")
    def tools() -> dict[str, Any]:
        names = [t.name for t in registry.visible() if t.name not in EXCLUDED] + list(write_by_name)
        return {"tools": names}

    @app.get("/courses")
    def courses() -> dict[str, Any]:
        with db_lock:
            return {"courses": [{"id": c.id, "code": c.code, "name": c.name, "label": c.label}
                                for c in read.all_courses(tool_ctx.store.conn)]}

    @app.post("/tools/{name}")
    def call_tool(name: str, call: ToolCall) -> dict[str, Any]:
        with db_lock:
            return _call_tool(name, call)

    def _call_tool(name: str, call: ToolCall) -> dict[str, Any]:
        raw = json.dumps(call.arguments)
        if name in EXCLUDED:
            return tool_body({"error": {"code": "forbidden_level", "message": f"{name} uygulamadan kullanılamaz"}})
        write = write_by_name.get(name)
        if write is None:
            return tool_body(registry.call(name, raw, tool_ctx))
        pending = write.plan(raw, tool_ctx)
        if isinstance(pending, dict):
            return tool_body(pending)
        state = _state(pending)
        if call.confirm != state:
            return {"confirmation": {"summary": pending.summary, "preview": pending.preview, "state": state}}
        return tool_body({"outcome": "saved", **pending.apply()})

    @app.post("/sync")
    async def sync(call: SyncCall) -> dict[str, Any]:
        if syncer is None or call.source not in SYNC_ARGS:
            raise HTTPException(400, "source: stars | moodle | all")
        return await syncer(call.source)

    if sync_step is not None:
        @app.post("/sync/stream")
        async def sync_stream(call: SyncCall) -> StreamingResponse:
            """Sync'i adım adım yürütür; her olay bir JSON satırı (NDJSON). fetch akışıyla okunur, böylece
            token başlıkta kalır (EventSource başlık gönderemez, token URL'ye girerdi)."""
            if call.source not in SYNC_ARGS:
                raise HTTPException(400, "source: stars | moodle | all")
            steps = SYNC_ARGS[call.source]

            async def events() -> AsyncIterator[str]:
                runs = []
                for i, args in enumerate(steps):
                    label = STEP_LABELS.get(args[0], " ".join(args))
                    yield json.dumps({"phase": "start", "step": i, "steps": len(steps), "label": label},
                                     ensure_ascii=False) + "\n"
                    run = await anyio.to_thread.run_sync(sync_step, args)
                    runs.append(run)
                    last = (run.get("output") or "").strip().splitlines()[-1:] or [""]
                    yield json.dumps({"phase": "done" if run["ok"] else "error", "step": i, "steps": len(steps),
                                      "label": label, "ok": run["ok"], "message": last[0]},
                                     ensure_ascii=False) + "\n"
                yield json.dumps({"phase": "end", "ok": all(r["ok"] for r in runs), "runs": runs},
                                 ensure_ascii=False) + "\n"

            return StreamingResponse(events(), media_type="application/x-ndjson",
                                     headers={"Cache-Control": "no-store"})

    if setup is not None:
        @app.get("/setup/status")
        def setup_status() -> dict[str, Any]:
            return setup.status()

        @app.post("/setup/moodle")
        async def setup_moodle(c: Credentials) -> dict[str, Any]:
            ok, message = await anyio.to_thread.run_sync(setup.moodle, c.username.strip(), c.password)
            return {"ok": ok, "message": message}

        @app.post("/setup/mail")
        async def setup_mail(c: Credentials) -> dict[str, Any]:
            ok, message = await anyio.to_thread.run_sync(setup.mail, c.username.strip(), c.password)
            return {"ok": ok, "message": message}

        @app.post("/setup/stars")
        async def setup_stars() -> dict[str, Any]:
            ok, message = await anyio.to_thread.run_sync(setup.stars)
            return {"ok": ok, "message": message}

        if setup.mcp_install is not None:
            @app.post("/setup/mcp-install")
            async def setup_mcp_install(call: McpInstallCall) -> dict[str, Any]:
                if call.client not in MCP_INSTALL_CLIENTS:
                    raise HTTPException(400, "client: claude-desktop | claude-code | antigravity")
                ok, message = await anyio.to_thread.run_sync(setup.mcp_install, call.client)
                return {"ok": ok, "message": message}

        if setup.schedule_install is not None:
            @app.post("/setup/schedule-install")
            async def setup_schedule_install() -> dict[str, Any]:
                ok, message = await anyio.to_thread.run_sync(setup.schedule_install)
                return {"ok": ok, "message": message}

    return app


# -- gerçek kurulum adımları (CLI'daki komutların aynı servisleri) -------------------------------

def real_setup(settings: Settings) -> Setup:
    from odtu_asistan.connectors.moodle import MoodleAuthError, MoodleClient, MoodleError
    from odtu_asistan.connectors.sais import CaptureError as LoginError
    from odtu_asistan.interfaces import cli

    def moodle(username: str, password: str) -> tuple[bool, str]:
        store = cli._secret_store()
        if not store.is_secure():
            return False, f"Güvenli keychain yok ({store.backend_name()})."
        if not username or not password:
            return False, "Kullanıcı adı ve şifre boş olamaz."
        with cli._http_client() as http:
            client = MoodleClient(settings.moodle_base_url, http)
            try:
                tok = client.fetch_token(username, password)
            except MoodleAuthError as exc:
                return False, f"Token alınamadı: {exc.safe_message}"
            except MoodleError as exc:
                return False, exc.safe_message
            store.set(MOODLE_TOKEN, tok)
            try:
                info = MoodleClient(settings.moodle_base_url, http, token=tok).get_site_info()
            except MoodleError as exc:
                return True, f"Token kaydedildi ama site bilgisi alınamadı: {exc.safe_message}"
        return True, f"Bağlandı: {info.fullname}"

    def mail(address: str, password: str) -> tuple[bool, str]:
        store = cli._secret_store()
        if not store.is_secure():
            return False, f"Güvenli keychain yok ({store.backend_name()})."
        if not address or not password:
            return False, "Adres ve şifre boş olamaz."
        health = cli._mail_connector(settings, address, password).health()
        if not health.ok:
            return False, cli._MAIL_ERR_TR.get(health.summary, health.summary)
        store.set(IMAP_PASSWORD, password)
        write_table_keys(settings.config_path, "mail", {"address": address})
        return True, "Mail girişi doğrulandı ve kaydedildi."

    def stars() -> tuple[bool, str]:
        try:
            cli._stars_login(settings)
        except LoginError as exc:
            return False, {"cancelled": "Pencere kapatıldı, sayfa alınmadı.",
                           "timeout": "5 dakika içinde 'Student Information' sayfası açılmadı."}.get(
                exc.code, f"Tarayıcı açılamadı ({exc.detail})" if exc.code == "browser" else exc.code)
        return True, "SAIS verisi alındı (transkript, program, sınavlar, müfredat)."

    def mcp_install(client: str) -> tuple[bool, str]:
        from odtu_asistan.services import mcp_clients

        try:
            entry = mcp_clients.server_entry()
        except FileNotFoundError as exc:
            return False, str(exc)
        if client == "claude-code":
            claude = shutil.which("claude")
            if claude is None:
                return False, "Claude Code bulunamadı (claude komutu yok)."
            cmd = mcp_clients.claude_code_command(entry)
            res = subprocess.run([claude, *cmd[1:]], check=False, capture_output=True, text=True,
                                 stdin=subprocess.DEVNULL, timeout=60)
            return (res.returncode == 0,
                    "Claude Code'a eklendi." if res.returncode == 0 else f"claude mcp add başarısız ({res.returncode}).")
        if client == "antigravity":
            path = mcp_clients.antigravity_config_path()
            already_msg = "Antigravity'de zaten kayıtlı."
            saved_msg = "Antigravity'ye eklendi; yeni konuşma başlat ya da MCP sunucularını yenile."
        else:
            path = mcp_clients.claude_desktop_config_path()
            already_msg = "Claude Desktop'ta zaten kayıtlı."
            saved_msg = "Claude Desktop'a eklendi; Claude'u tamamen kapatıp yeniden aç."
        try:
            plan = mcp_clients.plan_desktop_install(path, entry)
        except (ValueError, json.JSONDecodeError) as exc:
            return False, f"{path.name} okunamadı ({exc}); dosyaya dokunulmadı."
        if not plan.changed:
            return True, already_msg
        mcp_clients.apply_desktop(plan)
        return True, saved_msg

    def schedule_install() -> tuple[bool, str]:
        from odtu_asistan.scheduling import backend
        from odtu_asistan.scheduling.common import odtu_executable, is_ephemeral

        sched = backend()
        if sched is None:
            return False, f"Bu işletim sisteminde arka plan işi desteklenmiyor ({sys.platform})."
        if is_ephemeral(odtu_executable()):
            return False, "uvx'in geçici ortamından arka plan işi kurulamaz; önce `uv tool install odtu-asistan`."
        try:
            sched.install(settings)
        except (FileNotFoundError, RuntimeError) as exc:
            return False, str(exc)
        return True, (f"Kuruldu: her {settings.sync.interval_minutes} dakikada sync, "
                      f"her sabah {settings.brief.time_text} özet.")

    def _config_installed(path: Any) -> bool:
        from odtu_asistan.services import mcp_clients

        try:
            plan = mcp_clients.plan_desktop_install(path, mcp_clients.server_entry())
        except Exception:  # noqa: BLE001 — durum sorgusu kurulum ekranını bozmasın
            return False
        return not plan.changed or bool(plan.existing_name)

    def _schedule_installed() -> bool | None:
        from odtu_asistan.scheduling import backend

        sched = backend()
        if sched is None:
            return None
        try:
            return any(s.installed for s in sched.status())
        except Exception:  # noqa: BLE001
            return False

    def status() -> dict[str, Any]:
        from odtu_asistan.services import mcp_clients

        store = cli._secret_store()
        claude_ok = _config_installed(mcp_clients.claude_desktop_config_path())
        antigravity_ok = _config_installed(mcp_clients.antigravity_config_path())
        return {"moodle": bool(store.get(MOODLE_TOKEN)), "mail": bool(store.get(IMAP_PASSWORD)),
                "stars_session": (settings.stars_dir / "sais.html").exists(),
                "mcp_installed": claude_ok or antigravity_ok,
                "claude_desktop_installed": claude_ok,
                "antigravity_installed": antigravity_ok,
                "schedule_installed": _schedule_installed(),
                "claude_code_available": shutil.which("claude") is not None}

    return Setup(moodle=moodle, mail=mail, stars=stars, status=status,
                 mcp_install=mcp_install, schedule_install=schedule_install)


def _watch_parent() -> None:
    """Tauri stdin'i açık tutar; kapanınca (uygulama kapandı ya da çöktü) sunucu da kapanır."""
    def run() -> None:
        with contextlib.suppress(Exception):
            while sys.stdin.read(1024):
                pass
        os._exit(0)

    threading.Thread(target=run, name="parent-watch", daemon=True).start()


def serve(settings: Settings, make_ctx: Any, *, port: int = 0, watch_parent: bool = False) -> None:
    """make_ctx: port basıldıktan SONRA çağrılır. Keychain okuması (Moodle token'ı) macOS'ta izin
    penceresi açabilir; arayüz o sırada beklemesin, çekirdeğin açıldığını hemen görsün."""
    import uvicorn

    ensure_home(settings.home)
    token = secrets.token_urlsafe(32)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    print(json.dumps({"port": sock.getsockname()[1], "token": token}), flush=True)
    if watch_parent:
        _watch_parent()
    app = build_app(make_ctx(), token, setup=real_setup(settings))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
    anyio.run(lambda: server.serve(sockets=[sock]))

