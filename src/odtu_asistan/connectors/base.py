"""Connector ortak arayüzü.

Connector'lar düz koddur: model çağırmaz, bildirim göndermez, yalnızca kaynağı
okuyup normalize edilmiş kayıtları store'a verir. `sync()` idempotenttir.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from odtu_asistan.timeutil import Clock, utc_now

if TYPE_CHECKING:
    from odtu_asistan.store.repo import Store


@dataclass
class Health:
    ok: bool
    summary: str
    details: dict[str, object] = field(default_factory=dict)


@dataclass
class SyncContext:
    store: Store
    clock: Clock = utc_now
    # Dosya/sayfa metninde aranacak kimlik (config [me] ve SAIS kullanıcı adı). Moodle
    # connector'ı buna site_info'daki kullanıcı adı ve tam adı ekler.
    me_ids: tuple[str, ...] = ()
    me_names: tuple[str, ...] = ()
    # Moodle sync'i dosya indeksinden sonra çağırır (store, şimdi, baseline) → sayaçlar. Connector
    # servis katmanını bilmez; syllabus ayrıştırma (services/moodle_syllabus.refresh_syllabi) buradan girer.
    after_index: Callable[[Store, str, bool], dict[str, int]] | None = None


@dataclass
class SyncResult:
    source: str
    ok: bool
    baseline: bool
    requests: int
    counts: dict[str, int] = field(default_factory=dict)
    # ders etiketi → tür → aktif kayıt sayısı (içerik değil, yalnızca sayı)
    per_course: dict[str, dict[str, int]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


class Connector(Protocol):
    name: str

    def health(self) -> Health: ...

    def sync(self, ctx: SyncContext) -> SyncResult: ...
