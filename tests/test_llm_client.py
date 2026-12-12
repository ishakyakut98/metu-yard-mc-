import json

import httpx
import pytest

from odtu_asistan.config import LlmSettings, load_settings, write_llm_section
from odtu_asistan.harness import llm
from odtu_asistan.harness.llm import (
    LLMError,
    OpenAICompatModel,
    RemoteLLMNotAllowed,
    is_local,
    list_models,
    make_llm_http_client,
)
from odtu_asistan.harness.providers import PROVIDERS
from odtu_asistan.secrets import LLM_API_KEY, MemorySecretStore

FAKE_KEY = "sk-FAKE-KEY-0123456789"
LOCAL = LlmSettings(model="qwen-test")

# Ollama /v1/chat/completions yanıtı biçiminde (arguments bir JSON string).
OLLAMA_TOOL_RESPONSE = {
    "id": "chatcmpl-1", "object": "chat.completion", "model": "qwen-test",
    "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
        "role": "assistant", "content": "", "reasoning": "kullanıcı bu haftayı soruyor",
        "tool_calls": [{"id": "call_abc", "index": 0, "type": "function",
                        "function": {"name": "list_upcoming", "arguments": "{\"days\":7}"}}],
    }}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
}


@pytest.fixture(autouse=True)
def sleeps(monkeypatch):
    """Yeniden denemeler gerçekten beklemesin; beklenen süreler kaydedilir."""
    waited: list[float] = []
    monkeypatch.setattr(llm.time, "sleep", waited.append)
    return waited


class Server:
    """Sahte Ollama: /api/show `show` ile (None: 404), /v1/chat/completions `response` ile cevaplar."""

    def __init__(self, response=None, status=200, raise_exc=None, show=None, tags=None):
        self.response = response if response is not None else OLLAMA_TOOL_RESPONSE
        self.status = status
        self.raise_exc = raise_exc
        self.show = show if show is not None else {"details": {"family": "qwen"}, "capabilities": ["tools"]}
        self.tags = tags if tags is not None else {"models": [{"name": "qwen-test:latest", "model": "qwen-test:latest",
                                                               "size": 3_000_000_000}]}
        self.requests: list[httpx.Request] = []  # yalnızca sohbet çağrıları
        self.shows: list[dict] = []

    def handler(self, request):
        if request.url.path == "/api/tags":
            if self.show in ("missing", "down"):
                return self.handler_missing(request)
            return httpx.Response(200, json=self.tags)
        if request.url.path == "/api/show":
            self.shows.append(json.loads(request.content))
            if self.show == "down":
                raise httpx.ConnectError("refused")
            return httpx.Response(404 if self.show == "missing" else 200,
                                  json={} if self.show == "missing" else self.show)
        self.requests.append(request)
        if self.raise_exc:
            raise self.raise_exc
        if isinstance(self.response, str):
            return httpx.Response(self.status, text=self.response)
        return httpx.Response(self.status, json=self.response)

    def handler_missing(self, request):
        if self.show == "down":
            raise httpx.ConnectError("refused")
        return httpx.Response(404, text="404 page not found")

    def model(self, settings=LOCAL, secrets=None):
        http = make_llm_http_client(settings, transport=httpx.MockTransport(self.handler))
        return OpenAICompatModel(settings, http, secrets or MemorySecretStore())

    def body(self, i=-1):
        return json.loads(self.requests[i].content)


def test_request_body_and_tool_call_parsing():
    srv = Server()
    tools = [{"type": "function", "function": {"name": "list_upcoming", "parameters": {}}}]
    resp = srv.model().complete([{"role": "user", "content": "hi"}], tools)

    req = srv.requests[0]
    assert str(req.url) == "http://localhost:11434/v1/chat/completions"
    body = srv.body()
    assert body == {"model": "qwen-test", "messages": [{"role": "user", "content": "hi"}],
                    "stream": False, "tools": tools}
    assert "authorization" not in req.headers

    assert resp.tokens == 15
    assert resp.content == ""
    [tc] = resp.tool_calls
    assert (tc.id, tc.name, tc.arguments) == ("call_abc", "list_upcoming", "{\"days\":7}")
    assert "reasoning" not in repr(resp)  # düşünce metni taşınmaz


def test_no_tools_omits_field_and_plain_answer():
    srv = Server({"choices": [{"message": {"role": "assistant", "content": "Merhaba"}}]})
    resp = srv.model().complete([], None)
    assert "tools" not in srv.body()
    assert resp.content == "Merhaba" and resp.tool_calls == () and resp.tokens is None


def test_object_arguments_and_missing_id_are_normalized():
    srv = Server({"choices": [{"message": {"content": None, "tool_calls": [
        {"function": {"name": "get_item", "arguments": {"id": 3}}},
        {"function": {"arguments": "{}"}},  # adsız: atlanır
    ]}}]})
    [tc] = srv.model().complete([], None).tool_calls
    assert tc.id == "call_0" and json.loads(tc.arguments) == {"id": 3}


@pytest.mark.parametrize("exc,code", [
    (httpx.ConnectError("refused"), "connect"),
    (httpx.ReadTimeout("slow"), "timeout"),
])
def test_transport_errors(exc, code):
    with pytest.raises(LLMError) as ei:
        Server(raise_exc=exc).model().complete([], None)
    assert ei.value.code == code


def test_http_error_carries_short_server_detail():
    srv = Server({"error": {"message": "registry.ollama.ai/library/x does not support tools",
                            "type": "api_error"}}, status=400)
    with pytest.raises(LLMError) as ei:
        srv.model().complete([], None)
    assert ei.value.code == "http_400" and "does not support tools" in ei.value.detail


def _flaky(statuses, ok=OLLAMA_TOOL_RESPONSE, headers=None):
    """Sırayla `statuses` durumlarıyla, sonra 200 ile cevap veren sohbet ucu."""
    calls = []

    def handler(request):
        calls.append(request)
        if len(calls) <= len(statuses):
            return httpx.Response(statuses[len(calls) - 1], headers=headers or {},
                                  json=[{"error": {"code": 503, "message": "high demand",
                                                   "status": "UNAVAILABLE"}}])
        return httpx.Response(200, json=ok)

    ollama = Server()  # /api/tags ve /api/show onun
    http = make_llm_http_client(LOCAL, transport=httpx.MockTransport(
        lambda r: ollama.handler(r) if r.url.path.startswith("/api/") else handler(r)))
    return OpenAICompatModel(LOCAL, http, MemorySecretStore()), calls


def test_transient_errors_are_retried_then_succeed(sleeps):
    model, calls = _flaky([503, 429])
    resp = model.complete([], None)
    assert resp.tool_calls[0].name == "list_upcoming"
    assert len(calls) == 3 and sleeps == list(llm.RETRY_DELAYS)


def test_retries_give_up_with_gemini_style_list_error(sleeps):
    model, calls = _flaky([503] * 10)
    with pytest.raises(LLMError) as ei:
        model.complete([], None)
    assert ei.value.code == "http_503" and ei.value.detail == "high demand"
    assert len(calls) == len(llm.RETRY_DELAYS) + 1


@pytest.mark.parametrize("retry_after,expected", [("1", 1.0), ("3600", llm.RETRY_DELAYS[0]),
                                                  ("soon", llm.RETRY_DELAYS[0])])
def test_retry_after_header_is_used_when_reasonable(sleeps, retry_after, expected):
    model, _ = _flaky([429], headers={"Retry-After": retry_after})
    model.complete([], None)
    assert sleeps == [expected]


def test_client_errors_are_not_retried(sleeps):
    model, calls = _flaky([400])
    with pytest.raises(LLMError) as ei:
        model.complete([], None)
    assert ei.value.code == "http_400" and len(calls) == 1 and sleeps == []


@pytest.mark.parametrize("response,status,code", [
    ("<html>oops</html>", 500, "http_500"),
    ("not json", 200, "bad_json"),
    ({"choices": []}, 200, "bad_response"),
    ({"nothing": 1}, 200, "bad_response"),
])
def test_bad_responses(response, status, code):
    with pytest.raises(LLMError) as ei:
        Server(response, status=status).model().complete([], None)
    assert ei.value.code == code


def test_api_key_header_and_never_in_errors():
    secrets = MemorySecretStore({LLM_API_KEY: FAKE_KEY})
    srv = Server()
    srv.model(secrets=secrets).complete([], None)
    assert srv.requests[0].headers["authorization"] == f"Bearer {FAKE_KEY}"

    echo = Server({"error": {"message": f"Incorrect API key provided: {FAKE_KEY}"}}, status=401)
    with pytest.raises(LLMError) as ei:
        echo.model(secrets=secrets).complete([], None)
    assert FAKE_KEY not in str(ei.value) and FAKE_KEY not in (ei.value.detail or "")
    assert "Incorrect API key" in ei.value.detail


@pytest.mark.parametrize("url,local", [
    ("http://localhost:11434/v1", True),
    ("http://127.0.0.1:8080/v1", True),
    ("http://[::1]:11434/v1", True),
    ("http://LOCALHOST/v1", True),
    ("https://api.example.com/v1", False),
    ("http://localhost.evil.test/v1", False),
    ("http://192.168.1.5:11434/v1", False),
    ("not a url", False),
])
def test_is_local(url, local):
    assert is_local(url) is local


def test_remote_gate_requires_explicit_config():
    remote = LlmSettings(base_url="https://api.example.com/v1", model="m")
    with pytest.raises(RemoteLLMNotAllowed):
        Server().model(settings=remote)

    allowed = LlmSettings(base_url="https://api.example.com/v1", model="m", allow_remote=True)
    srv = Server()
    srv.model(settings=allowed).complete([], None)
    assert srv.requests[0].url.host == "api.example.com"


def test_model_required():
    with pytest.raises(LLMError) as ei:
        Server().model(settings=LlmSettings(model=None))
    assert ei.value.code == "no_model"


def test_redirects_are_not_followed():
    def handler(request):
        if request.url.host == "localhost":
            return httpx.Response(302, headers={"Location": "https://evil.example.com/v1/chat/completions"})
        raise AssertionError("yönlendirme takip edildi")

    http = make_llm_http_client(LOCAL, transport=httpx.MockTransport(handler))
    with pytest.raises(LLMError) as ei:
        OpenAICompatModel(LOCAL, http).complete([], None)
    assert ei.value.code == "http_302"


@pytest.mark.parametrize("name", ["gemma4:31b-cloud", "kimi-k3.1-pro:cloud", "x:CLOUD"])
def test_cloud_model_names_refused(name):
    srv = Server()
    with pytest.raises(RemoteLLMNotAllowed) as ei:
        srv.model(settings=LlmSettings(model=name))
    assert ei.value.code == "cloud_model" and srv.shows == []


def test_ollama_remote_host_refused_even_on_localhost():
    srv = Server(show={"remote_model": "gemma4:31b", "remote_host": "https://ollama.com"})
    with pytest.raises(RemoteLLMNotAllowed) as ei:
        srv.model(settings=LlmSettings(model="innocent-name"))
    assert ei.value.code == "cloud_model" and ei.value.detail == "https://ollama.com"
    assert srv.shows == [{"model": "innocent-name"}]
    assert srv.requests == []  # sohbet isteği hiç gitmedi


def test_ollama_tags_remote_host_refused():
    # Gerçek Ollama 2026-11: bulut modeli /api/show'da remote_host vermiyor, /api/tags veriyor.
    srv = Server(tags={"models": [
        {"name": "bonsai-2:latest", "model": "bonsai-2:latest", "size": 3_180_880_170},
        {"name": "remote-thing:latest", "model": "remote-thing:latest", "size": 312,
         "remote_model": "gemma4:31b", "remote_host": "https://ollama.com"},
    ]})
    with pytest.raises(RemoteLLMNotAllowed) as ei:
        srv.model(settings=LlmSettings(model="remote-thing"))  # etiketsiz ad = :latest
    assert ei.value.detail == "https://ollama.com" and srv.requests == []
    srv.model(settings=LlmSettings(model="bonsai-2")).complete([], None)
    assert len(srv.requests) == 1


@pytest.mark.parametrize("show", ["missing", "down"])
def test_non_ollama_or_down_server_falls_back_to_name_check(show):
    srv = Server(show=show)
    srv.model().complete([], None)  # /api/show yok ya da cevapsız: yalnızca ad kontrolü
    assert len(srv.requests) == 1


def test_allow_remote_skips_local_checks():
    srv = Server(show={"remote_host": "https://ollama.com"})
    srv.model(settings=LlmSettings(model="gemma4:31b-cloud", allow_remote=True)).complete([], None)
    assert srv.shows == [] and len(srv.requests) == 1


def test_show_url_derived_from_base_url():
    srv = Server()
    srv.model(settings=LlmSettings(base_url="http://127.0.0.1:9999/v1/", model="m")).complete([], None)
    assert srv.shows == [{"model": "m"}]
    assert str(srv.requests[0].url) == "http://127.0.0.1:9999/v1/chat/completions"


# -- sağlayıcılar ------------------------------------------------------------


GEMINI_TOOL_RESPONSE = {
    "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
        "role": "assistant",
        "tool_calls": [{"id": "function-call-1", "type": "function",
                        "extra_content": {"google": {"thought_signature": "SIG-A"}},
                        "function": {"name": "list_upcoming", "arguments": "{\"days\":7}"}}],
    }}],
}


def hosted(provider, **kw):
    return LlmSettings(provider=provider, base_url=PROVIDERS[provider].base_url, model="m",
                       allow_remote=True, **kw)


@pytest.mark.parametrize("name", ["openai", "gemini", "anthropic", "openrouter"])
def test_hosted_provider_uses_its_own_key_slot(name):
    srv = Server()
    secrets = MemorySecretStore({PROVIDERS[name].key_name: FAKE_KEY, LLM_API_KEY: "ollama-key"})
    srv.model(settings=hosted(name), secrets=secrets).complete([], None)
    req = srv.requests[0]
    assert str(req.url) == PROVIDERS[name].base_url + "/chat/completions"
    assert req.headers["authorization"] == f"Bearer {FAKE_KEY}"
    assert srv.shows == []  # bulut sağlayıcıya Ollama soruları gitmez


def test_hosted_provider_without_key():
    with pytest.raises(LLMError) as exc:
        Server().model(settings=hosted("gemini"))
    assert (exc.value.code, exc.value.detail) == ("no_key", "gemini")


def test_hosted_provider_still_needs_allow_remote():
    settings = LlmSettings(provider="openai", base_url=PROVIDERS["openai"].base_url, model="m")
    with pytest.raises(RemoteLLMNotAllowed):
        Server().model(settings=settings, secrets=MemorySecretStore({PROVIDERS["openai"].key_name: FAKE_KEY}))


def test_unknown_provider():
    with pytest.raises(LLMError) as exc:
        Server().model(settings=LlmSettings(provider="mistral", model="m"))
    assert exc.value.code == "unknown_provider"


def test_gemini_thought_signature_is_kept():
    srv = Server(response=GEMINI_TOOL_RESPONSE)
    secrets = MemorySecretStore({PROVIDERS["gemini"].key_name: FAKE_KEY})
    resp = srv.model(settings=hosted("gemini"), secrets=secrets).complete([], None)
    assert resp.tool_calls[0].extra == {"google": {"thought_signature": "SIG-A"}}
    assert Server().model().complete([], None).tool_calls[0].extra is None


def _lister(response, status=200):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(status, json=response)

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def test_list_models_shapes():
    http, seen = _lister({"data": [{"id": "models/gemini-b"}, {"id": "models/gemini-a"}, {"id": "gemini-a"},
                                   {"nope": 1}, "x"]})
    assert list_models(http, PROVIDERS["gemini"], FAKE_KEY) == ["gemini-a", "gemini-b"]
    assert str(seen[0].url) == "https://generativelanguage.googleapis.com/v1beta/openai/models"
    assert seen[0].headers["authorization"] == f"Bearer {FAKE_KEY}"


def test_list_models_anthropic_headers():
    http, seen = _lister({"data": [{"id": "claude-sonnet-5-5"}]})
    assert list_models(http, PROVIDERS["anthropic"], FAKE_KEY) == ["claude-sonnet-5-5"]
    assert seen[0].headers["x-api-key"] == FAKE_KEY
    assert seen[0].headers["anthropic-version"] == "2023-06-01"


def test_list_models_openrouter_keeps_tool_models():
    http, _ = _lister({"data": [{"id": "a/tools", "supported_parameters": ["tools", "temperature"]},
                                {"id": "b/plain", "supported_parameters": ["temperature"]},
                                {"id": "c/unknown"}]})
    assert list_models(http, PROVIDERS["openrouter"], FAKE_KEY) == ["a/tools", "c/unknown"]


def test_list_models_error_masks_key():
    http, _ = _lister({"error": {"message": f"Incorrect API key provided: {FAKE_KEY}"}}, status=401)
    with pytest.raises(LLMError) as exc:
        list_models(http, PROVIDERS["openai"], FAKE_KEY)
    assert exc.value.code == "http_401"
    assert FAKE_KEY not in str(exc.value)


def test_list_models_bad_response():
    http, _ = _lister({"models": []})
    with pytest.raises(LLMError) as exc:
        list_models(http, PROVIDERS["openai"], FAKE_KEY)
    assert exc.value.code == "bad_response"


# -- config ------------------------------------------------------------------



def test_provider_sets_default_base_url(tmp_path):
    (tmp_path / "config.toml").write_text('[llm]\nprovider = "Gemini"\nmodel = "g"\n', encoding="utf-8")
    llm = load_settings(tmp_path).llm
    assert llm.provider == "gemini" and llm.base_url == PROVIDERS["gemini"].base_url


def test_explicit_base_url_wins(tmp_path):
    (tmp_path / "config.toml").write_text(
        '[llm]\nprovider = "openai"\nbase_url = "http://localhost:8000/v1/"\n', encoding="utf-8")
    assert load_settings(tmp_path).llm.base_url == "http://localhost:8000/v1"


def test_default_provider_is_ollama(tmp_path):
    llm = load_settings(tmp_path).llm
    assert llm.provider == "ollama" and llm.base_url == "http://localhost:11434/v1"


def test_write_llm_section_creates_table(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('timezone = "Europe/Istanbul"\n[files]\ndownload_dir = "~/x"', encoding="utf-8")
    write_llm_section(path, provider="openai", model="gpt-x", allow_remote=True)
    settings = load_settings(tmp_path)
    assert settings.timezone == "Europe/Istanbul" and settings.download_dir.name == "x"
    assert (settings.llm.provider, settings.llm.model, settings.llm.allow_remote) == ("openai", "gpt-x", True)
    write_llm_section(path, provider="ollama", model="q", allow_remote=False)
    text = path.read_text(encoding="utf-8")
    assert text.count("[llm]") == 1 and text.count("provider =") == 1
    assert load_settings(tmp_path).llm.allow_remote is False
