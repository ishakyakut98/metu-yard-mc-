"""Moodle connector: token'lı REST web servisi istemcisi.

Kurallar:
- Çağrılabilecek fonksiyonlar `moodle_functions` modülündeki sabit listelerle
  sınırlıdır: okuma yolu `call()`, ayrı yazma yolu `write()` (onay zorunlu).
- Token ve şifre her zaman POST gövdesinde gider, URL'e hiç girmez.
- Ham yanıtlar loglanmaz; hata mesajları yalnızca Moodle'ın hata kodundan ve
  maskelenmiş mesajdan kurulur, istek gövdesini asla içermez.
- Dosya indirme (`download`) token'ı yalnızca bu sitenin
  `webservice/pluginfile.php` adreslerine gönderir. Dosya yükleme
  (`upload_draft`) `write()` ile aynı onay kuralına bağlıdır.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from odtu_asistan import __version__
from odtu_asistan.connectors import moodle_functions
from odtu_asistan.connectors.base import Health, SyncContext, SyncResult
from odtu_asistan.logs import redact
from odtu_asistan.secrets import MOODLE_TOKEN, SecretStore

log = logging.getLogger(__name__)

MOBILE_SERVICE = "moodle_mobile_app"
TOKEN_PATH = "login/token.php"
REST_PATH = "webservice/rest/server.php"
USER_AGENT = f"odtu-asistan/{__version__}"
TIMEOUT_SECONDS = 20.0
DOWNLOAD_PATH = "webservice/pluginfile.php"
# Bilkent'te ödev başına dosya sınırı 500 MB (maxsubmissionsizebytes, 2026-11-10).
MAX_DOWNLOAD_BYTES = 600 * 1024 * 1024
# Hata yanıtı JSON'u bundan büyük olmaz; JSON tipli gerçek dosyalar için de üst sınır.
_JSON_PEEK_BYTES = 64 * 1024

# M1 tasarımının dayandığı fonksiyonlar (mimari notu §4.2).
REQUIRED_FUNCTIONS: tuple[str, ...] = (
    "core_enrol_get_users_courses",
    "core_course_get_contents",
    "mod_assign_get_assignments",
    "mod_assign_get_submission_status",
    "mod_forum_get_forums_by_courses",
    "mod_forum_get_forum_discussions",
    "core_calendar_get_action_events_by_timesort",
)

# Yedek ya da "derse ne eklendi" için işe yarayabilecekler; açık olup olmadıkları
# Adım 1 tasarımını etkiler.
CANDIDATE_FUNCTIONS: tuple[str, ...] = (
    "core_course_get_updates_since",
    "core_course_check_updates",
    "mod_resource_get_resources_by_courses",
    "mod_folder_get_folders_by_courses",
    "mod_url_get_urls_by_courses",
    "mod_page_get_pages_by_courses",
    "mod_forum_get_discussion_posts",
    "core_course_get_enrolled_courses_by_timeline_classification",
    "core_calendar_get_calendar_upcoming_view",
    "mod_quiz_get_quizzes_by_courses",
)


class MoodleError(Exception):
    """Gizli bilgi içermeyen, kullanıcıya gösterilebilir Moodle hatası."""

    def __init__(self, message: str, errorcode: str | None = None) -> None:
        self.errorcode = errorcode
        self.safe_message = redact(message)
        super().__init__(self.safe_message)


class MoodleAuthError(MoodleError):
    """login/token.php hatası (yanlış şifre, servis kapalı vb.)."""


class MoodleAPIError(MoodleError):
    """webservice/rest/server.php'nin döndürdüğü exception."""


class MoodleForbiddenFunction(MoodleError):
    """İzin listesinde olmayan fonksiyon; istek hiç atılmadı."""


class MoodleWriteRejected(MoodleError):
    """Yazma isteği onaylanmadı; istek hiç atılmadı."""


@dataclass(frozen=True)
class WriteRequest:
    """Onaya sunulacak tek bir yazma isteği.

    `preview` kullanıcıya gösterilecek tam içeriktir (ör. dosya adı, boyut, ders,
    ödev, son tarih; ya da gönderilecek metnin tamamı). Onay bu metne verilir.
    """

    wsfunction: str
    params: Mapping[str, Any] = field(default_factory=dict)
    preview: str = ""


@dataclass(frozen=True)
class UploadRequest:
    """Taslak alanına tek dosya yükleme isteği (`webservice/upload.php`).

    `size` ve `sha256` onay anındaki dosyayı tanımlar; yüklemeden hemen önce
    yeniden hesaplanır, dosya değişmişse istek atılmaz. `itemid` 0 ise Moodle
    yeni bir taslak alanı açar.
    """

    path: Path
    filename: str
    size: int
    sha256: str
    itemid: int = 0


# Kullanıcıya isteği gösterip yalnızca açık onayda True döndüren geri çağrı.
Approver = Callable[[WriteRequest | UploadRequest], bool]


def file_digest(path: Path) -> tuple[int, str]:
    """(boyut, sha256 hex) — dosyayı parça parça okur."""
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            size += len(chunk)
            h.update(chunk)
    return size, h.hexdigest()


def _json_error(raw: bytes) -> tuple[str, str] | None:
    """Moodle'ın {"error": ..., "errorcode": ...} hata gövdesi ise (kod, mesaj)."""
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if isinstance(data, Mapping) and "errorcode" in data and ("error" in data or "message" in data):
        return str(data.get("errorcode") or "unknown"), str(data.get("error") or data.get("message") or "")
    return None


@dataclass(frozen=True)
class SiteInfo:
    sitename: str
    release: str
    version: str
    userid: int
    fullname: str
    downloadfiles: bool
    uploadfiles: bool
    functions: frozenset[str]

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> SiteInfo:
        # Bilerek atılanlar: userprivateaccesskey (gizli dosya erişim anahtarı),
        # userpictureurl ve diğer tüm alanlar.
        funcs = data.get("functions") or []
        return cls(
            sitename=str(data.get("sitename", "")),
            release=str(data.get("release", "")),
            version=str(data.get("version", "")),
            userid=int(data.get("userid", 0)),
            fullname=str(data.get("fullname", "")),
            downloadfiles=bool(data.get("downloadfiles", 0)),
            uploadfiles=bool(data.get("uploadfiles", 0)),
            functions=frozenset(str(f["name"]) for f in funcs if isinstance(f, Mapping) and "name" in f),
        )


def flatten_params(params: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Moodle REST form kodlaması: listeler `ad[0]`, sözlükler `ad[alt]` olur."""
    out: list[tuple[str, str]] = []

    def walk(prefix: str, value: Any) -> None:
        if isinstance(value, Mapping):
            for k, v in value.items():
                walk(f"{prefix}[{k}]", v)
        elif isinstance(value, (list, tuple)):
            for i, v in enumerate(value):
                walk(f"{prefix}[{i}]", v)
        elif isinstance(value, bool):
            out.append((prefix, "1" if value else "0"))
        elif value is None:
            return
        else:
            out.append((prefix, str(value)))

    for key, value in params.items():
        walk(key, value)
    return out


def make_http_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(
        timeout=TIMEOUT_SECONDS,
        headers={"User-Agent": USER_AGENT},
        follow_redirects=False,
        transport=transport,
    )


class MoodleClient:
    def __init__(self, base_url: str, http: httpx.Client, token: str | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self._http = http
        self._token = token

    @property
    def has_token(self) -> bool:
        return bool(self._token)

    # -- düşük seviye -----------------------------------------------------

    def _post(self, path: str, data: Iterable[tuple[str, str]] | Mapping[str, str]) -> Any:
        url = f"{self.base_url}/{path}"
        try:
            # flatten_params anahtarları benzersiz ürettiği için dict'e çevirmek güvenli.
            resp = self._http.post(url, data=dict(data))
        except httpx.TimeoutException:
            raise MoodleError("Moodle zaman aşımına uğradı.") from None
        except httpx.HTTPError as exc:
            # İstisna metni yalnızca tür adıyla verilir; istek gövdesi hiç dahil edilmez.
            raise MoodleError(f"Moodle'a bağlanılamadı ({type(exc).__name__}).") from None

        if resp.is_redirect:
            raise MoodleError(f"Moodle beklenmeyen bir yönlendirme döndürdü (HTTP {resp.status_code}).")
        if resp.status_code != 200:
            raise MoodleError(f"Moodle HTTP {resp.status_code} döndürdü.")
        try:
            return resp.json()
        except ValueError:
            raise MoodleError("Moodle JSON olmayan bir yanıt döndürdü (bakım sayfası olabilir).") from None

    # -- kimlik -----------------------------------------------------------

    def fetch_token(self, username: str, password: str) -> str:
        """Kullanıcı adı/şifreyle mobil servis token'ı alır. Şifre saklanmaz."""
        body = {"username": username, "password": password, "service": MOBILE_SERVICE}
        data = self._post(TOKEN_PATH, body)
        del body
        if isinstance(data, Mapping) and data.get("token"):
            token = str(data["token"])
            # privatetoken bilerek atılır; ihtiyacımız yok.
            self._token = token
            return token
        if isinstance(data, Mapping) and ("error" in data or "errorcode" in data):
            code = str(data.get("errorcode") or "unknown")
            msg = str(data.get("error") or "Token alınamadı.")
            raise MoodleAuthError(msg, errorcode=code)
        raise MoodleAuthError("token.php beklenmeyen bir yanıt döndürdü.", errorcode="unexpected")

    # -- web servis -------------------------------------------------------

    def call(self, wsfunction: str, **params: Any) -> Any:
        """Okuma yolu. Yalnızca READ_FUNCTIONS; diğerleri istek atılmadan reddedilir."""
        if not moodle_functions.is_readable(wsfunction):
            raise MoodleForbiddenFunction(
                f"{wsfunction} okuma listesinde değil; istek atılmadı.", errorcode="notallowed"
            )
        return self._ws(wsfunction, params)

    def write(self, request: WriteRequest, approve: Approver) -> Any:
        """Yazma yolu: yalnızca WRITE_FUNCTIONS, her çağrıda onay.

        Sıra: yasaklı mı → yazma listesinde mi → onay geri çağrısı var mı →
        onay tam olarak True mu. Hepsi geçmeden istek gitmez.
        """
        fn = request.wsfunction
        if moodle_functions.is_forbidden(fn) or not moodle_functions.is_writable(fn):
            raise MoodleForbiddenFunction(
                f"{fn} yazma listesinde değil; istek atılmadı.", errorcode="notallowed"
            )
        if not callable(approve):
            raise MoodleWriteRejected("Yazma için onay geri çağrısı gerekli.", errorcode="noapproval")
        if approve(request) is not True:
            raise MoodleWriteRejected("Yazma isteği onaylanmadı; istek atılmadı.", errorcode="rejected")
        return self._ws(fn, request.params)

    def upload_draft(self, request: UploadRequest, approve: Approver) -> list[dict[str, Any]]:
        """Taslak alanına tek dosya yükler. Sıra `write()` ile aynı: uç açık mı →
        onay geri çağrısı var mı → onay tam olarak True mu → dosya onaylandığı gibi mi."""
        endpoint = moodle_functions.UPLOAD_ENDPOINT
        if not moodle_functions.is_endpoint_writable(endpoint):
            raise MoodleForbiddenFunction(f"{endpoint} yazma listesinde değil; istek atılmadı.",
                                          errorcode="notallowed")
        if not callable(approve):
            raise MoodleWriteRejected("Yazma için onay geri çağrısı gerekli.", errorcode="noapproval")
        if approve(request) is not True:
            raise MoodleWriteRejected("Yükleme onaylanmadı; istek atılmadı.", errorcode="rejected")
        if not self._token:
            raise MoodleError("Moodle token'ı yok; önce `odtu setup` çalıştırın.", errorcode="notoken")
        try:
            size, digest = file_digest(request.path)
        except OSError:
            raise MoodleWriteRejected("Yüklenecek dosya okunamadı; istek atılmadı.", errorcode="unreadable") from None
        if (size, digest) != (request.size, request.sha256):
            raise MoodleWriteRejected("Dosya onaydan sonra değişti; istek atılmadı.", errorcode="filechanged")

        url = f"{self.base_url}/{endpoint}"
        data = {"token": self._token, "itemid": str(request.itemid), "filepath": "/"}
        log.debug("moodle upload (%d bayt)", size)
        try:
            with request.path.open("rb") as fh:
                resp = self._http.post(url, data=data,
                                       files={"file_1": (request.filename, fh, "application/octet-stream")})
        except httpx.TimeoutException:
            raise MoodleError("Moodle zaman aşımına uğradı.") from None
        except httpx.HTTPError as exc:
            raise MoodleError(f"Moodle'a bağlanılamadı ({type(exc).__name__}).") from None
        if resp.status_code != 200:
            raise MoodleError(f"Moodle HTTP {resp.status_code} döndürdü.")
        err = _json_error(resp.content)
        if err:
            raise MoodleAPIError(err[1] or "Yükleme başarısız.", errorcode=err[0])
        try:
            entries = resp.json()
        except ValueError:
            raise MoodleError("Moodle JSON olmayan bir yanıt döndürdü.") from None
        if not isinstance(entries, list) or not entries or not all(isinstance(e, Mapping) for e in entries):
            raise MoodleError("upload.php beklenmeyen bir yanıt döndürdü.", errorcode="unexpected")
        for e in entries:
            if e.get("error"):
                raise MoodleAPIError(str(e["error"]), errorcode="uploadfailed")
        return [dict(e) for e in entries]

    def download(self, fileurl: str, dest: Path, *, expected_size: int | None = None) -> int:
        """`webservice/pluginfile.php` dosyasını `dest`'e indirir; yazılan bayt sayısını döner.

        Token yalnızca bu sitenin pluginfile adresine, POST gövdesinde gider.
        Önce `dest.part`'a yazılır; boyut tutarsa yerine taşınır, aksi halde silinir.
        Moodle hataları HTTP 200 + JSON da dönebilir (invalidtoken, missingparam).
        """
        prefix = f"{self.base_url}/{DOWNLOAD_PATH}/"
        url = fileurl.split("#", 1)[0].split("?", 1)[0]
        rest = url[len(prefix):] if url.startswith(prefix) else ""
        if not rest or any(seg in ("", ".", "..") for seg in rest.split("/")[:-1]):
            raise MoodleForbiddenFunction("Bu adres Moodle dosya adresi değil; istek atılmadı.",
                                          errorcode="foreignurl")
        if not self._token:
            raise MoodleError("Moodle token'ı yok; önce `odtu setup` çalıştırın.", errorcode="notoken")

        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        try:
            with self._http.stream("POST", url, data={"token": self._token}) as resp:
                if resp.is_redirect:
                    raise MoodleError(f"Moodle beklenmeyen bir yönlendirme döndürdü (HTTP {resp.status_code}).")
                ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                if resp.status_code != 200 or ctype == "application/json":
                    head = b""
                    for chunk in resp.iter_bytes():
                        head += chunk
                        if len(head) > _JSON_PEEK_BYTES:
                            break
                    err = _json_error(head) if len(head) <= _JSON_PEEK_BYTES else None
                    if err:
                        raise MoodleAPIError(err[1] or "Dosya alınamadı.", errorcode=err[0])
                    if resp.status_code != 200:
                        raise MoodleError(f"Moodle HTTP {resp.status_code} döndürdü.")
                    if len(head) > _JSON_PEEK_BYTES:
                        raise MoodleError("JSON dosyası beklenenden büyük.", errorcode="toolarge")
                    part.write_bytes(head)
                    n = len(head)
                else:
                    n = 0
                    with part.open("wb") as fh:
                        for chunk in resp.iter_bytes():
                            n += len(chunk)
                            if n > MAX_DOWNLOAD_BYTES:
                                raise MoodleError("Dosya indirme sınırını aşıyor.", errorcode="toolarge")
                            fh.write(chunk)
            if expected_size is not None and n != expected_size:
                raise MoodleError(f"Dosya eksik indi ({n}/{expected_size} bayt).", errorcode="sizemismatch")
            part.replace(dest)
            return n
        except httpx.TimeoutException:
            raise MoodleError("Moodle zaman aşımına uğradı.") from None
        except httpx.HTTPError as exc:
            raise MoodleError(f"Moodle'a bağlanılamadı ({type(exc).__name__}).") from None
        finally:
            part.unlink(missing_ok=True)

    def _ws(self, wsfunction: str, params: Mapping[str, Any]) -> Any:
        """Ortak REST çağrısı. Yalnızca call() ve write() kullanır."""
        if not self._token:
            raise MoodleError("Moodle token'ı yok; önce `odtu setup` çalıştırın.", errorcode="notoken")
        body: list[tuple[str, str]] = [
            ("wstoken", self._token),
            ("wsfunction", wsfunction),
            ("moodlewsrestformat", "json"),
            *flatten_params(params),
        ]
        log.debug("moodle call %s", wsfunction)
        data = self._post(REST_PATH, body)
        if isinstance(data, Mapping) and "exception" in data:
            code = str(data.get("errorcode") or "unknown")
            msg = str(data.get("message") or "Moodle hata döndürdü.")
            raise MoodleAPIError(msg, errorcode=code)
        return data

    def get_site_info(self) -> SiteInfo:
        data = self.call("core_webservice_get_site_info")
        if not isinstance(data, Mapping):
            raise MoodleError("site_info beklenmeyen biçimde döndü.")
        return SiteInfo.from_json(data)


class MoodleConnector:
    name = "moodle"

    def __init__(self, base_url: str, secrets: SecretStore, http: httpx.Client) -> None:
        self._secrets = secrets
        self.base_url = base_url
        self.client = MoodleClient(base_url, http, token=secrets.get(MOODLE_TOKEN))

    def sync(self, ctx: SyncContext) -> SyncResult:
        """Moodle'ı okuyup store'a yazar. Model çağırmaz. Bkz. moodle_sync."""
        from odtu_asistan.connectors.moodle_sync import run_sync

        if not self.client.has_token:
            raise MoodleError("Moodle token'ı yok; önce `odtu setup` çalıştırın.", errorcode="notoken")
        return run_sync(self.client, ctx, self.base_url)

    def health(self) -> Health:
        if not self.client.has_token:
            return Health(False, "Moodle token'ı yok; önce `odtu setup` çalıştırın.")
        try:
            info = self.client.get_site_info()
        except MoodleAPIError as exc:
            if exc.errorcode in {"invalidtoken", "accessexception"}:
                return Health(False, "Moodle token'ı geçersiz; `odtu setup` ile yenileyin.",
                              {"errorcode": exc.errorcode})
            return Health(False, f"site_info hatası: {exc.safe_message}", {"errorcode": exc.errorcode})
        except MoodleError as exc:
            return Health(False, exc.safe_message, {"errorcode": exc.errorcode})

        missing = [f for f in REQUIRED_FUNCTIONS if f not in info.functions]
        summary = "Moodle bağlantısı tamam." if not missing else f"{len(missing)} zorunlu fonksiyon kapalı."
        return Health(not missing, summary, {"site_info": info, "missing_required": missing})
