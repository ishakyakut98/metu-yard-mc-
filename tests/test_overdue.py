"""Madde 2: teslim edilmiş kayıt hiçbir çıktıda "gecikmiş" görünmez; teslim zamanı biliniyorsa
`submitted_late` döner. Bütün tool çıktıları gezilerek doğrulanır."""

import json

from odtu_asistan.services.brief import build_brief
from odtu_asistan.services.common import deadline_state
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store
from odtu_asistan.tools.read import build_registry

from .harness_world import ASK_AT, ctx_at, item_id, no_sleep, sync  # noqa: F401
from .moodle_world import DAY, T0, assignment, standard_world

HOUR = 3600


def world():
    w = standard_world()
    # 14 saat önce son tarihi geçmiş, zamanında teslim edilmiş ödev (28 Kasım'daki "HW4 — Concept Paper")
    w.assignments.append(assignment(58, 101, "HW4 Concept Paper", T0 - 14 * HOUR))
    # geç teslim edilmiş ve hiç teslim edilmemiş ödevler
    w.assignments.append(assignment(59, 101, "HW5 Late", T0 - 2 * DAY))
    w.assignments.append(assignment(60, 101, "HW6 Missing", T0 - DAY))
    w.statuses.update({58: "submitted", 59: "submitted", 60: "new"})
    w.submission_times.update({58: T0 - 20 * HOUR, 59: T0 - DAY, 57: T0 - 6 * DAY})
    s = Store(connect(":memory:"))
    sync(world_first := w, s)          # baseline
    sync(world_first, s, at=ASK_AT)    # ikinci sync: değişiklikler ve "eklenen"ler oluşur
    return s


def walk(obj):
    if isinstance(obj, dict):
        yield obj
        for v in obj.values():
            yield from walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk(v)


def test_deadline_state_rule():
    from datetime import UTC, datetime
    now = datetime(2026, 1, 2, tzinfo=UTC)
    sub = {"kind": "assignment", "due_at": "2026-01-01T10:00:00Z", "status": "submitted",
           "submitted_at": "2026-01-01T09:00:00Z"}
    st = deadline_state(sub, now)
    assert st["overdue"] is False and st["submitted"] is True and st["submitted_late"] is False
    late = deadline_state(sub | {"submitted_at": "2026-01-01T11:00:00Z"}, now)
    assert late["overdue"] is False and late["submitted_late"] is True
    missing = deadline_state(sub | {"status": "new", "submitted_at": None}, now)
    assert missing["overdue"] is True and missing["submitted"] is False and "overdue_by" in missing
    unknown_time = deadline_state(sub | {"submitted_at": None}, now)
    assert unknown_time["submitted_late"] is None


def test_no_output_has_submitted_and_overdue():
    s = world()
    ctx = ctx_at(s)
    reg = build_registry()
    outputs = [
        reg.call("get_week", "{}", ctx),
        reg.call("list_upcoming", json.dumps({"days": 30}), ctx),
        reg.call("get_course_overview", json.dumps({"course": "CTIS 365"}), ctx),
        reg.call("list_course_updates", json.dumps({"days": 30}), ctx),
        build_brief(s, ASK_AT, "Europe/Istanbul"),
    ]
    for ext in ("assign:55", "assign:56", "assign:57", "assign:58", "assign:59", "assign:60"):
        outputs.append(reg.call("get_item", json.dumps({"id": item_id(s, ext)}), ctx))
    seen = {}
    for out in outputs:
        assert "error" not in out, out
        for d in walk(out):
            assert not (d.get("submitted") is True and d.get("overdue") is True), d
            if "untrusted_title" in d and "overdue" in d:
                seen[d["untrusted_title"]] = d
    item = reg.call("get_item", json.dumps({"id": item_id(s, "assign:58")}), ctx)
    view = item.get("item", item)
    assert view["submitted"] is True and view["overdue"] is False and view["submitted_late"] is False
    late = reg.call("get_item", json.dumps({"id": item_id(s, "assign:59")}), ctx)
    assert late.get("item", late)["submitted_late"] is True
    missing = reg.call("get_item", json.dumps({"id": item_id(s, "assign:60")}), ctx)
    assert missing.get("item", missing)["overdue"] is True
