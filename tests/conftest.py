from __future__ import annotations

import os

# GitHub Actions'ta Typer yardım çıktısını zorla renklendirir; ANSI kodları metin aramalarını böler.
# Typer bunu import anında okur, o yüzden en başta.
os.environ.setdefault("_TYPER_FORCE_DISABLE_TERMINAL", "1")

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

import httpx
import pytest

from odtu_asistan.connectors.moodle import make_http_client

FIXTURES = Path(__file__).parent / "fixtures"
FAKE_TOKEN = "FAKETOKEN-0123456789abcdef"
FAKE_PASSWORD = "hunter2-FAKEPASSWORD"


def load_fixture(name: str) -> Any:
    return json.loads((FIXTURES / "moodle" / name).read_text(encoding="utf-8"))


class FakeMoodle:
    """httpx.MockTransport arkasında sahte bir Moodle.

    `routes` wsfunction → yanıt (JSON nesnesi ya da istek alıp yanıt dönen
    fonksiyon). Gelen tüm istekler `requests` listesine kaydedilir.
    """

    def __init__(
        self,
        routes: dict[str, Any] | None = None,
        token_response: Any = None,
    ) -> None:
        self.routes = routes or {}
        self.token_response = token_response if token_response is not None else load_fixture("token_ok.json")
        self.requests: list[httpx.Request] = []
        # webservice/pluginfile.php/<yol> → (içerik, content-type)
        self.files: dict[str, tuple[bytes, str]] = {}
        # webservice/upload.php: itemid → [(dosya adı, içerik)]
        self.drafts: dict[int, list[tuple[str, bytes]]] = {}
        self.upload_error: dict[str, Any] | None = None
        self._next_itemid = 880_000

    def form(self, request: httpx.Request) -> dict[str, str]:
        return dict(parse_qsl(request.content.decode()))

    def calls(self, wsfunction: str) -> list[dict[str, str]]:
        return [
            self.form(r) for r in self.requests
            if r.url.path.endswith("server.php") and self.form(r).get("wsfunction") == wsfunction
        ]

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path.endswith("login/token.php"):
            return httpx.Response(200, json=self.token_response)
        if request.url.path.endswith("webservice/rest/server.php"):
            form = self.form(request)
            if form.get("wstoken") != FAKE_TOKEN:
                return httpx.Response(200, json=load_fixture("ws_invalidtoken.json"))
            fn = form.get("wsfunction", "")
            if fn not in self.routes:
                return httpx.Response(200, json={
                    "exception": "webservice_access_exception",
                    "errorcode": "accessexception",
                    "message": "Access control exception",
                })
            route = self.routes[fn]
            body = route(form) if callable(route) else route
            return httpx.Response(200, json=body)
        if "/webservice/pluginfile.php/" in request.url.path:
            return self._pluginfile(request)
        if request.url.path.endswith("webservice/upload.php"):
            return self._upload(request)
        return httpx.Response(404, text="not found")

    def _pluginfile(self, request: httpx.Request) -> httpx.Response:
        form = self.form(request)
        if "token" not in form:
            return httpx.Response(200, json={"error": "A required parameter (token) was missing",
                                             "errorcode": "missingparam"})
        if form["token"] != FAKE_TOKEN:
            return httpx.Response(200, json={"error": "Invalid token - token not found",
                                             "errorcode": "invalidtoken"})
        key = request.url.path.split("/webservice/pluginfile.php/", 1)[1]
        if key not in self.files:
            return httpx.Response(404, json={"error": "Sorry, the requested file could not be found",
                                             "errorcode": "filenotfound"})
        body, ctype = self.files[key]
        return httpx.Response(200, content=body, headers={"content-type": ctype})

    def _upload(self, request: httpx.Request) -> httpx.Response:
        fields, files = parse_multipart(request)
        if fields.get("token") != FAKE_TOKEN:
            return httpx.Response(200, json={"error": "Invalid token", "errorcode": "invalidtoken"})
        if self.upload_error is not None:
            return httpx.Response(200, json=self.upload_error)
        itemid = int(fields.get("itemid") or 0)
        if not itemid:
            self._next_itemid += 1
            itemid = self._next_itemid
        name, content = files["file_1"]
        self.drafts.setdefault(itemid, []).append((name, content))
        return httpx.Response(200, json=[{"component": "user", "contextid": 5, "userid": "4242",
                                          "filearea": "draft", "filename": name, "filepath": "/",
                                          "itemid": itemid, "license": "allrightsreserved",
                                          "author": "Deniz", "source": "x"}])

    def uploads(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path.endswith("webservice/upload.php")]

    def client(self) -> httpx.Client:
        return make_http_client(transport=httpx.MockTransport(self.handler))


def parse_multipart(request: httpx.Request) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    """Testler için küçük multipart ayrıştırıcı: (alanlar, dosyalar)."""
    ctype = request.headers["content-type"]
    boundary = ctype.split("boundary=", 1)[1].strip('"').encode()
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes]] = {}
    for part in request.read().split(b"--" + boundary):
        if not part or part.startswith(b"--"):
            continue
        head, _, body = part.lstrip(b"\r\n").partition(b"\r\n\r\n")
        body = body[:-2] if body.endswith(b"\r\n") else body
        disp = next(ln for ln in head.decode().split("\r\n") if ln.lower().startswith("content-disposition"))
        attrs = dict(a.strip().split("=", 1) for a in disp.split(";")[1:])
        name = attrs["name"].strip('"')
        if "filename" in attrs:
            files[name] = (attrs["filename"].strip('"'), body)
        else:
            fields[name] = body.decode()
    return fields, files


@pytest.fixture
def fake_moodle_factory() -> Callable[..., FakeMoodle]:
    return FakeMoodle


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    monkeypatch.setenv("ODTU_ASISTAN_HOME", str(home))
    return home


@pytest.fixture(autouse=True)
def no_real_launchctl(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hiçbir test gerçek launchctl çalıştıramaz ya da gerçek LaunchAgents dizinine yazamaz."""
    from odtu_asistan.scheduling import launchd

    def refuse(cmd):
        raise AssertionError(f"testte gerçek launchctl çağrısı: {cmd}")

    monkeypatch.setattr(launchd, "_run", refuse)
    monkeypatch.setattr(launchd, "agents_dir", lambda: (_ for _ in ()).throw(
        AssertionError("testte gerçek ~/Library/LaunchAgents kullanımı")))
    # `odtu sync`in "eski zamanlayıcı" ipucu gerçek plist'i yalnızca okur; testte hiç bakılmaz.
    real_interval = launchd.installed_interval
    monkeypatch.setattr(launchd, "installed_interval",
                        lambda directory=None: None if directory is None else real_interval(directory))

    from odtu_asistan.scheduling import systemd, windows

    for mod in (systemd, windows):
        monkeypatch.setattr(mod, "_run", refuse)
    monkeypatch.setattr(systemd, "units_dir", lambda: (_ for _ in ()).throw(
        AssertionError("testte gerçek ~/.config/systemd/user kullanımı")))


@pytest.fixture(autouse=True)
def no_real_keychain(monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI hiçbir testte gerçek keychain'e gitmez; isteyen test kendi deposunu koyar."""
    from odtu_asistan.interfaces import cli
    from odtu_asistan.secrets import MemorySecretStore

    monkeypatch.setattr(cli, "_secret_store", lambda: MemorySecretStore())


@pytest.fixture(autouse=True)
def no_real_notifications(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hiçbir test gerçek macOS bildirimi göndermez (osascript çalışmaz)."""
    from odtu_asistan import notify

    def refuse(cmd):
        raise AssertionError(f"testte gerçek osascript çağrısı: {cmd}")

    monkeypatch.setattr(notify, "_run", refuse)


@pytest.fixture(autouse=True)
def no_real_imap(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hiçbir test gerçek mail sunucusuna bağlanmaz; isteyen test kendi sahte IMAP'ini verir."""
    from odtu_asistan.connectors import mail

    def refuse(host, port):
        raise AssertionError(f"testte gerçek IMAP bağlantısı: {host}:{port}")

    monkeypatch.setattr(mail, "IMAP_FACTORY", refuse)
