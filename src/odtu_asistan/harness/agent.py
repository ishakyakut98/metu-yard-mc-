"""Agent döngüsü: mesajlar → model → tool çağrıları → sonuçlar → model … → cevap.

- Adım sınırı (varsayılan 8 model çağrısı). Sınır dolunca tool'suz son bir
  çağrı yapılır; o yanıttaki tool istekleri yok sayılır.
- Hatalı argüman ve tool hatası modele yapılandırılmış hata olarak döner,
  döngü çökmez. Model hatası (`LLMError`) `error` olayı yayınlar ve yükselir.
- Tek agent; tool alt kümesi registry'nin tavanıyla belirlenir.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

from odtu_asistan.harness import grounding
from odtu_asistan.harness.events import Event, EventSink, ignore
from odtu_asistan.harness.llm import ChatModel, ChatResponse, LLMError, ToolCall
from odtu_asistan.harness.prompts import system_prompt
from odtu_asistan.harness.tools import Registry, ToolContext
from odtu_asistan.harness.trace import Tracer, new_run_id

MAX_STEPS = 12  # çok parçalı sorular (not + final + GPA) 8 adıma sığmıyordu
LIMIT_NOTE = ("Adım sınırına ulaşıldı. Artık tool kullanma: elindeki tool sonuçlarıyla kısa bir "
              "cevap ver ve neyi bulamadığını söyle.")
FALLBACK_ANSWER = ("Bu soruya güvenilir bir cevap üretemedim. Soruyu daha dar sormayı deneyin "
                   "(ör. bir ders kodu ya da gün sayısı vererek).")


@dataclass(frozen=True)
class AgentResult:
    answer: str
    steps: int
    run_id: str
    hit_limit: bool
    tool_calls: int


def _tool_call_message(call: ToolCall) -> dict[str, Any]:
    msg: dict[str, Any] = {"id": call.id, "type": "function",
                           "function": {"name": call.name, "arguments": call.arguments}}
    if call.extra:  # Gemini thought signature: aynen geri gönderilmezse sonraki istek reddedilir
        msg["extra_content"] = dict(call.extra)
    return msg


class Agent:
    def __init__(self, model: ChatModel, registry: Registry, ctx: ToolContext, *,
                 max_steps: int = MAX_STEPS, on_event: EventSink | None = None,
                 tracer: Tracer | None = None) -> None:
        if max_steps < 1:
            raise ValueError("max_steps en az 1 olmalı")
        self.model = model
        self.registry = registry
        self.ctx = ctx
        self.max_steps = max_steps
        self.emit = on_event or ignore
        self.tracer = tracer

    def _trace(self, step: int, role: str, **kw: Any) -> None:
        if self.tracer:
            self.tracer.record(step, role, **kw)

    def _complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
                  step: int) -> ChatResponse:
        self.emit(Event("step", step, {"tools": bool(tools)}))
        started = time.monotonic()
        try:
            resp = self.model.complete(messages, tools)
        except LLMError as exc:
            self._trace(step, "assistant", result={"error": exc.code},
                        ms=int((time.monotonic() - started) * 1000))
            self.emit(Event("error", step, {"code": exc.code, "detail": exc.detail}))
            raise
        self._trace(step, "assistant", result={"content": resp.content,
                                               "tool_calls": [c.name for c in resp.tool_calls]},
                    tokens=resp.tokens, ms=int((time.monotonic() - started) * 1000))
        return resp

    def _finish(self, content: str | None, step: int, run_id: str, *, hit_limit: bool,
                tool_calls: int) -> AgentResult:
        answer = (content or "").strip() or FALLBACK_ANSWER
        self.emit(Event("token", step, {"text": answer}))
        self.emit(Event("final", step, {"steps": step, "hit_limit": hit_limit}))
        return AgentResult(answer=answer, steps=step, run_id=run_id, hit_limit=hit_limit,
                           tool_calls=tool_calls)

    def _grounded(self, messages: list[dict[str, Any]], resp: ChatResponse, results: list[Any],
                  step: int) -> tuple[ChatResponse, int]:
        """Cevaptaki ders/dönem çiftlerini tool çıktılarıyla karşılaştırır (bkz. `grounding`).
        Uyuşmayan varsa modele bir kez tool'suz düzeltme turu verilir; yine kalırsa uyarı eklenir."""
        bad = grounding.unsupported_pairs(resp.content or "", results)
        if not bad:
            return resp, step
        self.emit(Event("grounding", step, {"pairs": [list(p) for p in bad]}))
        step += 1
        fixed = self._complete([*messages, {"role": "assistant", "content": resp.content or ""},
                                {"role": "user", "content": grounding.correction_note(bad)}], None, step)
        still = grounding.unsupported_pairs(fixed.content or "", results)
        if not (fixed.content or "").strip():
            fixed = resp
            still = bad
        if still:
            fixed = ChatResponse(content=(fixed.content or "") + grounding.warning_line(still),
                                 tokens=fixed.tokens)
        return fixed, step

    def run(self, question: str) -> AgentResult:
        run_id = self.tracer.run_id if self.tracer else new_run_id()
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt(self.ctx.clock(), self.ctx.tz)},
            {"role": "user", "content": question},
        ]
        self._trace(0, "user")  # soru metni yazılmaz
        tools = self.registry.schemas() or None
        n_calls = 0
        results: list[Any] = []

        for step in range(1, self.max_steps + 1):
            resp = self._complete(messages, tools, step)
            if not resp.tool_calls:
                resp, step = self._grounded(messages, resp, results, step)
                return self._finish(resp.content, step, run_id, hit_limit=False, tool_calls=n_calls)

            messages.append({
                "role": "assistant",
                "content": resp.content or "",
                "tool_calls": [_tool_call_message(c) for c in resp.tool_calls],
            })
            for call in resp.tool_calls:
                n_calls += 1
                self.emit(Event("tool_call", step, {"name": call.name, "arguments": call.arguments}))
                started = time.monotonic()
                result = self.registry.call(call.name, call.arguments, self.ctx)
                results.append(result)
                ms = int((time.monotonic() - started) * 1000)
                self._trace(step, "tool", tool=call.name, args=call.arguments, result=result, ms=ms)
                err = result.get("error")
                self.emit(Event("tool_result", step, {
                    "name": call.name, "ok": err is None,
                    "error": err.get("code") if isinstance(err, dict) else None,
                }))
                messages.append({"role": "tool", "tool_call_id": call.id,
                                 "content": json.dumps(result, ensure_ascii=False)})

        # Sınır doldu: tool'suz son çağrı.
        step = self.max_steps + 1
        messages.append({"role": "system", "content": LIMIT_NOTE})
        resp = self._complete(messages, None, step)
        resp, step = self._grounded(messages, resp, results, step)
        return self._finish(resp.content, step, run_id, hit_limit=True, tool_calls=n_calls)
