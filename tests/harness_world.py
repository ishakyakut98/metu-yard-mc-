"""Agent/tool testleri için: sahte Moodle dünyasını gerçek sync ile bir store'a yazar."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from odtu_asistan.connectors.base import SyncContext
from odtu_asistan.connectors.moodle import MoodleConnector
from odtu_asistan.harness.tools import ToolContext
from odtu_asistan.secrets import MOODLE_TOKEN, MemorySecretStore
from odtu_asistan.store.repo import Store

from .conftest import FAKE_TOKEN, FakeMoodle
from .moodle_world import BASE, T0, World

SYNC_AT = datetime.fromtimestamp(T0, UTC)       # 2026-01-01T00:00:00Z (Perşembe)
ASK_AT = SYNC_AT + timedelta(hours=1)           # 04:00 Europe/Istanbul


def sync(world: World, store: Store, at: datetime = SYNC_AT):
    fake = FakeMoodle(routes=world.routes())
    with fake.client() as http:
        conn = MoodleConnector(BASE, MemorySecretStore({MOODLE_TOKEN: FAKE_TOKEN}), http)
        return conn.sync(SyncContext(store=store, clock=lambda: at))


def ctx_at(store: Store, at: datetime = ASK_AT) -> ToolContext:
    return ToolContext(store=store, clock=lambda: at, tz="Europe/Istanbul")


def item_id(store: Store, external_id: str) -> int:
    return int(store.conn.execute("SELECT id FROM items WHERE external_id = ?",
                                  (external_id,)).fetchone()["id"])


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    """Sync'in istekler arası beklemesini kapatır (test modülüne import edilince otomatik)."""
    monkeypatch.setattr("odtu_asistan.connectors.moodle_sync.time.sleep", lambda s: None)
