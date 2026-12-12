"""Sahte model: önceden yazılmış yanıtları sırayla döner, aldığı her isteği kaydeder."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from typing import Any

from odtu_asistan.harness.llm import ChatResponse, LLMError, ToolCall


def call(name: str, _id: str | None = None, **args: Any) -> ToolCall:
    return ToolCall(id=_id or f"call_{name}", name=name, arguments=json.dumps(args))


def raw_call(name: str, arguments: str, _id: str = "call_raw") -> ToolCall:
    return ToolCall(id=_id, name=name, arguments=arguments)


def tools(*tool_calls: ToolCall, content: str | None = None) -> ChatResponse:
    return ChatResponse(content=content, tool_calls=tuple(tool_calls), tokens=10)


def say(text: str) -> ChatResponse:
    return ChatResponse(content=text, tokens=5)


@dataclass
class Request:
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]] | None

    @property
    def tool_names(self) -> list[str]:
        return [t["function"]["name"] for t in self.tools or []]

    def tool_messages(self) -> list[dict[str, Any]]:
        return [m for m in self.messages if m["role"] == "tool"]


@dataclass
class ScriptedModel:
    script: list[ChatResponse | LLMError]
    # Senaryo biterse bu yanıt tekrarlanır (None: hata).
    repeat: ChatResponse | None = None
    requests: list[Request] = field(default_factory=list)

    def complete(self, messages, tools):
        self.requests.append(Request(copy.deepcopy(messages), copy.deepcopy(tools)))
        if self.script:
            item = self.script.pop(0)
        elif self.repeat is not None:
            item = self.repeat
        else:
            raise AssertionError("ScriptedModel: senaryo bitti")
        if isinstance(item, LLMError):
            raise item
        return item
