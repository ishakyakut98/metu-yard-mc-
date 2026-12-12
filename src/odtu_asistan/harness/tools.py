"""Tool registry: her tool ad, açıklama, pydantic argüman modeli, handler ve izin seviyesi taşır.

Kapılar:
- `MAX_LEVEL` modül sabitidir ve tek kaynaktır. Üstündeki seviyede bir tool
  kaydedilemez. WRITE yalnızca onaylı ödev teslimi için açık (2026-11-10).
  Testler monkeypatch ile değiştirir; kod içinde onu genişleten bir parametre yoktur.
- `Registry(ceiling)` yalnızca daraltır; varsayılan READ. Tavanın üstündeki
  tool modele hiç gösterilmez ve çağrılırsa `forbidden_level` döner. `ask`
  WRITE tavanını yalnızca onay sorulabilen etkileşimli terminalde verir.

`Registry.call` exception fırlatmaz: her sonuç modele dönecek bir dict'tir.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError

from odtu_asistan.timeutil import Clock, utc_now

if TYPE_CHECKING:
    from odtu_asistan.connectors.moodle_live import LiveMoodle
    from odtu_asistan.connectors.moodle_submit import ConfirmUI
    from odtu_asistan.store.repo import Store


class Level(IntEnum):
    READ = 1    # yalnızca lokal veriyi okur
    DRAFT = 2   # lokal taslak üretir
    WRITE = 3   # dış sistemi değiştirir; her çağrıda kullanıcı onayı


MAX_LEVEL = Level.WRITE


@dataclass
class ToolContext:
    store: Store
    clock: Clock = utc_now
    tz: str = "Europe/Istanbul"
    # Kural 2a: yalnızca `live=True` tool'ların kullandığı dar canlı Moodle yolu.
    # None = canlı çağrı yok (testler, token'sız çalışma).
    live: LiveMoodle | None = None
    # İndirilen dosyaların kökü ([files] download_dir). None = indirme yok.
    download_root: Path | None = None
    # Uygulama veri klasörü: buradan dosya yüklenmez.
    app_home: Path | None = None
    # Öğrenciye onay soran düz kod (CLI). None = WRITE tool'u çalışamaz.
    confirm: ConfirmUI | None = None
    # Taslakların kaydında yazar: 'ajan' (odtu ask) ya da 'mcp' (MCP istemcisi).
    client: str = "ajan"
    # `[stars] auto_login` (list_features'ın SAIS giriş metni gerçek ayardan üretilsin diye). None = bilinmiyor.
    stars_auto_login: bool | None = None
    # `[mail] server_drafts = true` ise taslağı sunucudaki Drafts klasörüne yazan çağrı (IMAP APPEND,
    # gönderme yok). Taslak id'si alır, durum sözlüğü döner. None = yalnızca lokal taslak.
    push_draft: Callable[[int], dict[str, Any]] | None = None
    # list_features'ın göstereceği tool'lar (ad + açıklama taşıyan nesneler). MCP sunucusu kendi listesini
    # (submit_assignment hariç, sync ve onaylı yazma tool'ları dahil) koyar. None = registry'nin görünürleri.
    feature_tools: Sequence[Any] | None = None


class ToolError(Exception):
    """Tool'un modele yapılandırılmış hata olarak döndüreceği beklenen hata."""

    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra


Handler = Callable[[ToolContext, Any], Mapping[str, Any]]


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    params: type[BaseModel]
    handler: Handler
    level: Level = Level.READ
    # Kural 2a: Moodle'a canlı gider (connectors/moodle_live.py), sonucu depoya yazar.
    live: bool = False

    def schema(self) -> dict[str, Any]:
        params = self.params.model_json_schema()
        params.pop("title", None)
        for prop in params.get("properties", {}).values():
            prop.pop("title", None)
        return {"type": "function",
                "function": {"name": self.name, "description": self.description, "parameters": params}}


def _error(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, **extra}}


def _validation_details(exc: ValidationError) -> list[dict[str, str]]:
    # Girilen değer (input) bilerek yazılmaz: yalnızca alan ve neden.
    return [{"field": ".".join(str(p) for p in e["loc"]) or "(arguments)", "problem": e["msg"]}
            for e in exc.errors(include_url=False, include_input=False, include_context=False)]


@dataclass
class Registry:
    ceiling: Level = Level.READ
    _tools: dict[str, Tool] = field(default_factory=dict)

    def register(self, tool: Tool) -> None:
        if tool.level > MAX_LEVEL:
            raise ValueError(f"{tool.name}: {tool.level.name} seviyesi bu sürümde kapalı")
        if tool.name in self._tools:
            raise ValueError(f"{tool.name} zaten kayıtlı")
        self._tools[tool.name] = tool

    def _allowed(self, tool: Tool) -> bool:
        # MAX_LEVEL çağrı anında okunur: kayıttan sonra daraltılırsa da geçerli.
        return tool.level <= min(self.ceiling, MAX_LEVEL)

    def visible(self) -> list[Tool]:
        return [t for t in self._tools.values() if self._allowed(t)]

    def schemas(self) -> list[dict[str, Any]]:
        return [t.schema() for t in self.visible()]

    def call(self, name: str, raw_args: str | None, ctx: ToolContext) -> dict[str, Any]:
        tool = self._tools.get(name)
        if tool is None:
            return _error("unknown_tool", f"'{name}' diye bir tool yok",
                          available=[t.name for t in self.visible()])
        if not self._allowed(tool):
            return _error("forbidden_level", f"{name} bu oturumda kullanılamaz")

        try:
            args = json.loads(raw_args) if raw_args and raw_args.strip() else {}
        except json.JSONDecodeError:
            return _error("invalid_arguments", "argümanlar geçerli JSON değil")
        if not isinstance(args, dict):
            return _error("invalid_arguments", "argümanlar bir JSON nesnesi olmalı")
        try:
            parsed = tool.params.model_validate(args)
        except ValidationError as exc:
            return _error("invalid_arguments", "argümanlar şemaya uymuyor",
                          details=_validation_details(exc))

        try:
            return dict(tool.handler(ctx, parsed))
        except ToolError as exc:
            return _error(exc.code, exc.message, **exc.extra)
        except Exception as exc:
            return _error(f"tool_failed:{type(exc).__name__}", "tool çalışırken hata oluştu")
