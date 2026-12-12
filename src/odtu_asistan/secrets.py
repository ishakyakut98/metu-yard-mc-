"""Gizli bilgi deposu: OS keychain (keyring) üzerinden.

Bu modülden çıkan değerler hiçbir prompt'a, tool çıktısına, log'a ya da hata
mesajına yazılmamalıdır.
"""

from __future__ import annotations

from typing import Protocol

SERVICE_NAME = "odtu-asistan"
MOODLE_TOKEN = "moodle_token"
LLM_API_KEY = "llm_api_key"
# M2b otomatik SAIS girişi (yalnızca kullanıcı `odtu sais auto-login enable` derse yazılır).
STARS_PASSWORD = "stars_password"
IMAP_PASSWORD = "imap_password"


class SecretStore(Protocol):
    def get(self, key: str) -> str | None: ...
    def set(self, key: str, value: str) -> None: ...
    def delete(self, key: str) -> None: ...
    def backend_name(self) -> str: ...
    def is_secure(self) -> bool: ...


class KeyringSecretStore:
    """Gerçek keychain. macOS'ta Keychain, Linux'ta Secret Service vb."""

    def __init__(self, service: str = SERVICE_NAME) -> None:
        self._service = service

    def get(self, key: str) -> str | None:
        import keyring

        return keyring.get_password(self._service, key)

    def set(self, key: str, value: str) -> None:
        import keyring

        keyring.set_password(self._service, key, value)

    def delete(self, key: str) -> None:
        import keyring
        from keyring.errors import PasswordDeleteError

        try:
            keyring.delete_password(self._service, key)
        except PasswordDeleteError:
            pass

    def backend_name(self) -> str:
        import keyring

        kr = keyring.get_keyring()
        return f"{type(kr).__module__}.{type(kr).__name__}"

    def is_secure(self) -> bool:
        name = self.backend_name().lower()
        # fail.Keyring hiçbir şey saklayamaz; plaintext/null backend'ler güvenli değil.
        return not any(bad in name for bad in ("fail", "plaintext", "null"))


class MemorySecretStore:
    """Testler için; hiçbir şey diske yazılmaz."""

    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._data: dict[str, str] = dict(initial or {})

    def get(self, key: str) -> str | None:
        return self._data.get(key)

    def set(self, key: str, value: str) -> None:
        self._data[key] = value

    def delete(self, key: str) -> None:
        self._data.pop(key, None)

    def backend_name(self) -> str:
        return "memory"

    def is_secure(self) -> bool:
        return True
