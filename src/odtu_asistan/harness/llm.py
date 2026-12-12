"""Model istemcisi: tek protokol, OpenAI uyumlu `chat/completions` + tool calling.

Varsayılan Ollama (`localhost:11434/v1`). Ollama'da `tool_calls[].function.arguments`
bir JSON string olarak gelir; yanıtta ayrıca `reasoning` alanı olabilir (yok sayılır).

Uzak model kapısı: config.toml'da `[llm] allow_remote = true` yoksa istemci
yalnızca gerçekten bu bilgisayarda çalışan bir modelle kurulur. Uzak sayılanlar:
- adresi localhost olmayan sunucu;
- adı `:cloud` / `-cloud` ile biten model (Ollama bulut modelleri);
- Ollama'nın `/api/tags` ya da `/api/show` yanıtında `remote_host` taşıyan model. Bu modeller
  adres localhost olsa da isteği ollama.com'a aktarır.
Kapıyı açmanın başka yolu yoktur (`odtu model use` da yalnızca bu satırı, kullanıcı onay
verince yazar).

Sağlayıcılar (OpenAI, Gemini, Anthropic, OpenRouter) aynı protokolü konuşur; adres ve key'in
keychain'deki yeri `providers.PROVIDERS`'tan gelir. Gemini 3 tool çağrılarında
`extra_content.google.thought_signature` döner ve sonraki istekte aynen geri istenir: bu alan
`ToolCall.extra` olarak taşınır, agent onu geri koyar.

Geçici hatalar (429, 5xx; ör. Gemini'nin "high demand" 503'ü) `RETRY_DELAYS` kadar beklenip
yeniden denenir; sağlayıcının `Retry-After` süresi `RETRY_AFTER_MAX`'ı aşmıyorsa o kullanılır.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from odtu_asistan.config import LlmSettings
from odtu_asistan.harness.providers import Provider, get_provider
from odtu_asistan.logs import MASK, redact
from odtu_asistan.secrets import SecretStore

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
USER_AGENT = "odtu-asistan/0.1"
DETAIL_MAX = 200
CLOUD_NAME_RE = re.compile(r"[:-]cloud$", re.IGNORECASE)
# Geçici sayılan durumlar ve denemeler arası bekleme (sn). Testler monkeypatch ile değiştirir.
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
RETRY_DELAYS: tuple[float, ...] = (2.0, 5.0)
RETRY_AFTER_MAX = 20.0


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str  # ham JSON string; ayrıştırma ve doğrulama registry'nin işi
    # Sağlayıcıya özgü, aynen geri gönderilmesi gereken alan (Gemini: extra_content).
    extra: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ChatResponse:
    content: str | None
    tool_calls: tuple[ToolCall, ...] = ()
    tokens: int | None = None


class ChatModel(Protocol):
    def complete(self, messages: list[dict[str, Any]],
                 tools: list[dict[str, Any]] | None) -> ChatResponse: ...


class LLMError(Exception):
    """Model çağrısı başarısız. Mesajda istek/yanıt gövdesi ya da key bulunmaz."""

    def __init__(self, code: str, detail: str | None = None) -> None:
        self.code = code
        self.detail = detail
        super().__init__(code if not detail else f"{code}: {detail}")


class RemoteLLMNotAllowed(LLMError):
    pass


def is_local(url: str) -> bool:
    try:
        host = httpx.URL(url).host
    except (httpx.InvalidURL, TypeError):
        return False
    return host.strip("[]").lower() in LOCAL_HOSTS


def _tagged(name: str) -> str:
    """Ollama'da etiketsiz ad ':latest' demektir."""
    return name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"


def _get_json(http: httpx.Client, method: str, url: str, **kw: Any) -> Any:
    try:
        resp = http.request(method, url, **kw)
        return resp.json() if resp.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


def ollama_remote_host(http: httpx.Client, base_url: str, model: str) -> str | None:
    """Ollama'ya modelin uzak bir sunucuya bağlı olup olmadığını sorar.

    Bulut modelleri `/api/tags` listesinde `remote_host` taşır; `/api/show` bu
    alanı her zaman vermez (Ollama 2026-11'de bulut modelleri için boş döndü),
    o yüzden ikisine de bakılır. Sunucu Ollama değilse ya da cevap vermezse
    None döner: bunu ad kontrolü tamamlar (sohbet çağrısı da zaten hata verir).
    """
    root = re.sub(r"/v1/?$", "", base_url.rstrip("/"))
    want = _tagged(model)
    tags = _get_json(http, "GET", f"{root}/api/tags")
    for entry in (tags.get("models") if isinstance(tags, Mapping) else None) or []:
        if not isinstance(entry, Mapping):
            continue
        names = {_tagged(str(entry.get(k))) for k in ("name", "model") if entry.get(k)}
        if want in names and entry.get("remote_host"):
            return str(entry["remote_host"])
    show = _get_json(http, "POST", f"{root}/api/show", json={"model": model})
    host = show.get("remote_host") if isinstance(show, Mapping) else None
    return str(host) if host else None


def make_llm_http_client(settings: LlmSettings,
                         transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(
        timeout=settings.timeout,
        headers={"User-Agent": USER_AGENT},
        follow_redirects=False,  # yönlendirme uzak bir adrese kaçış olabilir
        transport=transport,
    )


class OpenAICompatModel:
    def __init__(self, settings: LlmSettings, http: httpx.Client,
                 secrets: SecretStore | None = None) -> None:
        if not settings.model:
            raise LLMError("no_model")
        provider = get_provider(settings.provider)
        if provider is None:
            raise LLMError("unknown_provider", redact(settings.provider)[:DETAIL_MAX])
        if not settings.allow_remote:
            if not is_local(settings.base_url):
                raise RemoteLLMNotAllowed("remote_not_allowed")
            if CLOUD_NAME_RE.search(settings.model):
                raise RemoteLLMNotAllowed("cloud_model")
            remote_host = ollama_remote_host(http, settings.base_url, settings.model)
            if remote_host:
                raise RemoteLLMNotAllowed("cloud_model", redact(remote_host)[:DETAIL_MAX])
        if provider.needs_key and not (secrets and secrets.get(provider.key_name)):
            raise LLMError("no_key", provider.name)
        self.provider = provider
        self.model = settings.model
        self.url = settings.base_url.rstrip("/") + "/chat/completions"
        self._http = http
        self._secrets = secrets

    def _key(self) -> str | None:
        return self._secrets.get(self.provider.key_name) if self._secrets else None

    def complete(self, messages: list[dict[str, Any]],
                 tools: list[dict[str, Any]] | None) -> ChatResponse:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "stream": False}
        if tools:
            body["tools"] = tools
        key = self._key()
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        for delay in (*RETRY_DELAYS, None):
            try:
                resp = self._http.post(self.url, json=body, headers=headers)
            except httpx.TimeoutException:
                raise LLMError("timeout") from None
            except httpx.TransportError:
                raise LLMError("connect") from None
            if resp.status_code not in RETRY_STATUSES or delay is None:
                break
            time.sleep(_retry_after(resp, delay))

        if resp.status_code != 200:
            raise LLMError(f"http_{resp.status_code}", _error_detail(resp, key))
        try:
            data = resp.json()
        except ValueError:
            raise LLMError("bad_json") from None
        return parse_response(data)


def _retry_after(resp: httpx.Response, default: float) -> float:
    """Sunucu makul bir `Retry-After` (saniye) verdiyse o, yoksa varsayılan bekleme."""
    try:
        value = float(resp.headers.get("retry-after", ""))
    except ValueError:
        return default
    return value if 0 <= value <= RETRY_AFTER_MAX else default


def _error_detail(resp: httpx.Response, key: str | None) -> str | None:
    """Sunucunun kısa hata mesajı (ör. 'model does not support tools'); maskelenir, kısaltılır.

    Bazı sunucular key'i hata mesajında geri yansıtır ('Incorrect API key provided: sk-…');
    redact() bu kalıbı tanımadığı için key'in kendisi ayrıca silinir. Gemini'nin OpenAI uyumlu
    ucu hatayı bir listenin içinde döner (`[{"error": {...}}]`); ilk eleman açılır.
    """
    try:
        data = resp.json()
    except ValueError:
        return None
    if isinstance(data, list) and data:
        data = data[0]
    err = data.get("error") if isinstance(data, Mapping) else None
    msg = err.get("message") if isinstance(err, Mapping) else err
    if not isinstance(msg, str) or not msg.strip():
        return None
    msg = msg.strip()
    if key:
        msg = msg.replace(key, MASK)
    return redact(msg)[:DETAIL_MAX]


def parse_response(data: Any) -> ChatResponse:
    choices = data.get("choices") if isinstance(data, Mapping) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
        raise LLMError("bad_response")
    msg = choices[0].get("message")
    if not isinstance(msg, Mapping):
        raise LLMError("bad_response")

    calls: list[ToolCall] = []
    for i, tc in enumerate(msg.get("tool_calls") or []):
        fn = tc.get("function") if isinstance(tc, Mapping) else None
        if not isinstance(fn, Mapping) or not fn.get("name"):
            continue
        args = fn.get("arguments")
        if isinstance(args, (dict, list)):  # bazı sunucular nesne döner
            args = json.dumps(args, ensure_ascii=False)
        extra = tc.get("extra_content")
        calls.append(ToolCall(id=str(tc.get("id") or f"call_{i}"), name=str(fn["name"]),
                              arguments=args if isinstance(args, str) else "",
                              extra=dict(extra) if isinstance(extra, Mapping) and extra else None))

    content = msg.get("content")
    usage = data.get("usage")
    tokens = usage.get("total_tokens") if isinstance(usage, Mapping) else None
    return ChatResponse(
        content=content if isinstance(content, str) else None,
        tool_calls=tuple(calls),
        tokens=int(tokens) if isinstance(tokens, int) else None,
    )


def list_models(http: httpx.Client, provider: Provider, key: str | None,
                base_url: str | None = None) -> list[str]:
    """Sağlayıcının `/models` listesi (sıralı, tekrarsız). Key'i doğrulamak için de kullanılır.

    Gemini kimlikleri `models/` önekiyle gelebilir; sohbet çağrısı öneksiz adı da kabul ettiği
    için önek atılır. OpenRouter yüzlerce model döner: yalnızca tool destekleyenler kalır.
    """
    url = (base_url or provider.base_url).rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    for name, value in provider.list_headers:
        if "{key}" in value and not key:
            continue
        headers[name] = value.replace("{key}", key or "")
    try:
        resp = http.get(url, headers=headers)
    except httpx.TimeoutException:
        raise LLMError("timeout") from None
    except httpx.TransportError:
        raise LLMError("connect") from None
    if resp.status_code != 200:
        raise LLMError(f"http_{resp.status_code}", _error_detail(resp, key))
    try:
        data = resp.json()
    except ValueError:
        raise LLMError("bad_json") from None
    entries = data.get("data") if isinstance(data, Mapping) else None
    if not isinstance(entries, list):
        raise LLMError("bad_response")

    ids: set[str] = set()
    for entry in entries:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("id"), str):
            continue
        params = entry.get("supported_parameters")
        if provider.filter_tools and isinstance(params, list) and "tools" not in params:
            continue
        model_id = entry["id"].strip().removeprefix("models/")
        if model_id:
            ids.add(model_id)
    return sorted(ids)
