"""Agent olay akışı: CLI ve ileride Tauri aynı olayları dinler.

Türler: step (model çağrısı başlıyor), tool_call, tool_result, token (metin),
final (döngü bitti), error. Yanıtlar şimdilik akışsız olduğu için `token`
final metin için bir kez yayınlanır; gerçek akış gelince adlar değişmez.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

EventKind = Literal["step", "tool_call", "tool_result", "token", "final", "error"]


@dataclass(frozen=True)
class Event:
    kind: EventKind
    step: int
    data: dict[str, Any] = field(default_factory=dict)


EventSink = Callable[[Event], None]


def ignore(event: Event) -> None:
    return None
