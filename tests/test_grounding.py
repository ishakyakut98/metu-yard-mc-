import json

from odtu_asistan.harness import grounding
from odtu_asistan.harness.agent import Agent
from odtu_asistan.harness.llm import ChatResponse, ToolCall
from odtu_asistan.harness.tools import Registry, Tool, ToolContext

from pydantic import BaseModel


class NoArgs(BaseModel):
    pass


TOOL_OUT = {"credits": {"withdrawn": ["HCIV 101 W (2025-2026 Summer, 3 kr)", "TURK 102 W (2025-2026 Fall, 2 kr)"]},
            "letters": [{"semester": "2024-2025 Spring", "code": "GE 250", "letter": "U"}]}


def test_pairs_found_in_strings_and_objects():
    known = grounding.known_pairs([TOOL_OUT])
    assert ("HCIV 101", "2025-2026 Summer") in known and ("GE 250", "2024-2025 Spring") in known


def test_fabricated_pair_is_flagged_turkish_terms_and_unknown_courses_ignored():
    answer = ("* HCIV 101 – 2025-2026 Summer\n* TURK 102 – 2025-2026 Güz\n"
              "* HCIV 101'i 2024-2025 Spring döneminde de W çekmişsin\n* MATH 999 2024-2025 Fall")
    assert grounding.unsupported_pairs(answer, [TOOL_OUT]) == [("HCIV 101", "2024-2025 Spring")]
    assert grounding.unsupported_pairs(answer, []) == []


class Scripted:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def complete(self, messages, tools):
        self.calls.append((messages, tools))
        return self.replies.pop(0)


def _agent(replies):
    reg = Registry()
    reg.register(Tool(name="status", description="d", params=NoArgs, handler=lambda ctx, args: TOOL_OUT))
    return Agent(Scripted(replies), reg, _ctx()), reg


def _ctx():
    from datetime import UTC, datetime
    from odtu_asistan.store.db import connect
    from odtu_asistan.store.repo import Store
    return ToolContext(store=Store(connect(":memory:")), clock=lambda: datetime(2026, 11, 12, tzinfo=UTC),
                       tz="Europe/Istanbul")


def test_agent_asks_model_to_fix_then_warns_if_still_wrong():
    call = ChatResponse(content=None, tool_calls=(ToolCall(id="1", name="status", arguments="{}"),))
    bad = ChatResponse(content="HCIV 101: 2024-2025 Spring W")
    good = ChatResponse(content="HCIV 101: 2025-2026 Summer W")
    agent, _ = _agent([call, bad, good])
    r = agent.run("W'lerim?")
    assert r.answer == "HCIV 101: 2025-2026 Summer W"
    fix_msgs, fix_tools = agent.model.calls[-1]
    assert fix_tools is None and "HCIV 101 / 2024-2025 Spring" in fix_msgs[-1]["content"]

    agent, _ = _agent([call, bad, bad])
    r = agent.run("W'lerim?")
    assert r.answer.startswith("HCIV 101: 2024-2025 Spring W") and "⚠️ Kontrol" in r.answer
    assert json.dumps(r.answer, ensure_ascii=False)
