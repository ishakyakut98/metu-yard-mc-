"""Model sağlayıcıları: tek protokol (OpenAI uyumlu `chat/completions`), farklı adres ve key.

`PROVIDERS` tek kaynaktır: config.toml'daki `[llm] provider = "..."` buradaki bir ada
karşılık gelir; adres ve key'in keychain'deki yeri buradan gelir. Testler bu sabiti
monkeypatch ile değiştirir, istemciye parametre olarak verilmez.

Key'ler OS keychain'de, sağlayıcı başına ayrı yerde durur (`llm_api_key:<ad>`); Ollama
eski ortak yeri (`llm_api_key`) kullanmaya devam eder ve key istemez.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from odtu_asistan.secrets import LLM_API_KEY

DEFAULT_PROVIDER = "ollama"


@dataclass(frozen=True)
class Provider:
    name: str
    label: str  # kullanıcıya gösterilen ad; verinin nereye gittiği bununla söylenir
    base_url: str
    key_name: str  # keychain'deki yer
    needs_key: bool
    key_help_url: str | None = None
    # /models isteğine eklenecek başlıklar (Authorization dışında); değerde "{key}" key ile değişir.
    list_headers: tuple[tuple[str, str], ...] = field(default=())
    # /models yanıtında `supported_parameters` varsa yalnızca tool destekleyenler listelenir.
    filter_tools: bool = False


PROVIDERS: dict[str, Provider] = {
    "ollama": Provider(
        name="ollama", label="Ollama (bu bilgisayar)",
        base_url="http://localhost:11434/v1", key_name=LLM_API_KEY, needs_key=False,
    ),
    "openai": Provider(
        name="openai", label="OpenAI",
        base_url="https://api.openai.com/v1", key_name=f"{LLM_API_KEY}:openai", needs_key=True,
        key_help_url="https://platform.openai.com/api-keys",
    ),
    "gemini": Provider(
        name="gemini", label="Google Gemini",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        key_name=f"{LLM_API_KEY}:gemini", needs_key=True,
        key_help_url="https://aistudio.google.com/apikey",
    ),
    "anthropic": Provider(
        name="anthropic", label="Anthropic (Claude)",
        base_url="https://api.anthropic.com/v1", key_name=f"{LLM_API_KEY}:anthropic", needs_key=True,
        key_help_url="https://console.anthropic.com/settings/keys",
        list_headers=(("x-api-key", "{key}"), ("anthropic-version", "2023-06-01")),
    ),
    "openrouter": Provider(
        name="openrouter", label="OpenRouter",
        base_url="https://openrouter.ai/api/v1", key_name=f"{LLM_API_KEY}:openrouter", needs_key=True,
        key_help_url="https://openrouter.ai/keys", filter_tools=True,
    ),
}


def get_provider(name: str) -> Provider | None:
    return PROVIDERS.get(name.strip().lower())
