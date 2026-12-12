"""SAIS için tarayıcı açma: kurulu Chrome (Windows'ta Edge de), yoksa Playwright'ın Chromium'u.

Kurulu tarayıcı tercih edilir (ek indirme yok). Hiçbiri yoksa hata `odtu sais install-browser`
komutunu önerir; o komut Playwright'ın Chromium'unu indirir (kullanıcının açık isteğiyle).
"""

from __future__ import annotations

import sys
from typing import Any

INSTALL_HINT = "Chrome bulunamadı; `odtu sais install-browser` ile tarayıcıyı indir ya da Chrome kur."


def channels(configured: str | None, platform: str | None = None) -> list[str | None]:
    """Sırayla denenecek kanallar; None = Playwright'ın kendi Chromium'u."""
    platform = platform or sys.platform
    order: list[str | None] = []
    if configured:
        order.append(configured)
    if platform == "win32" and "msedge" not in order:
        order.append("msedge")  # Windows'ta her zaman kurulu
    order.append(None)
    return order


def launch_chromium(playwright: Any, configured: str | None, *, headless: bool) -> Any:
    """Kanalları sırayla dener; hepsi başarısızsa son hatayı INSTALL_HINT ile yükseltir."""
    from playwright.sync_api import Error as PlaywrightError

    last: Exception | None = None
    for channel in channels(configured):
        try:
            return playwright.chromium.launch(channel=channel, headless=headless)
        except PlaywrightError as exc:
            last = exc
    raise PlaywrightError(INSTALL_HINT) from last
