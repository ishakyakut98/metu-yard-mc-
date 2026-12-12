"""Madde 9: not eşleştirmesi syllabus haftalık konularını kullanır, kısmi pay sessizce 1.0 olmaz; elle eşleştirme
(CLI --map, MCP set_grade_mapping) kalıcıdır ve sync'ten sonra da geçerlidir.

Yapı 28 Kasım gerçek COMD 358 verisinden (bileşen 7 "Team Mission, Central Idea, SMART Goals" ↔ Moodle "HW3 -
In-Class Assignment"; bileşen 2 "Concept Paper + PITCH for the Idea" ↔ "HW4 — Concept Paper" 0–10); notlar değiştirildi.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from odtu_asistan.harness.tools import ToolContext
from odtu_asistan.interfaces import cli
from odtu_asistan.services import planning as P
from odtu_asistan.services.syllabus_rules import RuleSet, parse_rules, text_hash
from odtu_asistan.store import read
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import GradeRecord, Store
from odtu_asistan.tools.grades import WRITE_TOOLS

FIX = Path(__file__).parent / "fixtures" / "syllabi"
AT = "2026-11-28T00:00:00Z"
HW3_TOPIC = (" 09 09.11.2026 Lecture - Effective Teamwork - Managing Meetings In-class assignment: HW3: Team Mission, "
             "Central Idea and SMART Goals In-class assignment: HW3: Team Mission, Central Idea and SMART Goals "
             "10 16.11.2026 Lecture")
runner = CliRunner()


def grade(store, cid, ext, title, raw, rng, pct=None):
    store.upsert_grade(GradeRecord(source="moodle", external_id=ext, course_id=cid, title=title, item_type="mod",
                                   module="assign", grade_raw=raw, grade_text=None if raw is None else f"{raw:.2f}",
                                   range_text=rng, percentage_text=pct), AT, baseline=True)


def seed(store):
    cid = store.conn.execute("INSERT INTO courses(code, name) VALUES ('COMD 358', 'Prof Comm')").lastrowid
    text = (FIX / "comd358.txt").read_text(encoding="utf-8") + HW3_TOPIC
    rs = parse_rules(text)
    # Canlı veride model bileşen parçalarını vermedi: "Concept Paper + PITCH" parçasız tek kalem.
    data = json.loads(rs.to_json())
    for a in data["assessments"]:
        a["parts"] = []
    store.conn.execute(
        """INSERT INTO moodle_syllabus(course_id, file_name, fingerprint, text_hash, status, method, rules, parsed_at,
           rules_version) VALUES (?, 'Syllabus', 'f', ?, 'ok', 'model', ?, ?, 5)""",
        (cid, text_hash(text), RuleSet.from_json(json.dumps(data)).to_json(), AT))
    grade(store, cid, "g:1", "HW1 - Product Pitch", 3.5, "0–5", "70.00 %")
    grade(store, cid, "g:2", "HW2 - Resume & Cover Letter", 8.0, "0–10", "80.00 %")
    grade(store, cid, "g:13", "HW3 - In-Class Assignment", None, "0–100")
    grade(store, cid, "g:14", "HW4 — Concept Paper", 7.0, "0–10", "70.00 %")
    grade(store, cid, "g:20", "Bonus Reflection", 9.0, "0–10", "90.00 %")
    return read.CourseRef(cid, "COMD 358", "Prof Comm")


@pytest.fixture
def store():
    s = Store(connect(":memory:"))
    s.ref = seed(s)
    return s


def comp(plan, prefix):
    return next(c for c in plan["components"] if c["untrusted_name"].startswith(prefix))


def gid(store, ext):
    return int(store.conn.execute("SELECT id FROM grades WHERE external_id = ?", (ext,)).fetchone()["id"])


def test_hw3_suggested_for_team_mission_from_weekly_topic(store):
    plan = P.build_grade_plan(store, store.ref)
    c7 = comp(plan, "Team Mission")
    [m] = c7["matched_items"]
    assert m["untrusted_title"] == "HW3 - In-Class Assignment" and m["graded"] is False
    assert m["match_confidence"] == "high" and "haftalık" in m["match_reason"]
    assert c7["done_fraction"] == 0     # not yok: yalnızca öneri


def test_hw4_is_partial_with_low_confidence_and_warning(store):
    plan = P.build_grade_plan(store, store.ref)
    c2 = comp(plan, "Concept Paper")
    assert c2["done_fraction"] == 0.5 and c2["match_confidence"] == "low"
    assert any("HW4" in w and "parçası" in w for w in plan["warnings"])
    assert comp(plan, "Resume")["done_fraction"] == 1.0 and comp(plan, "Resume")["match_confidence"] == "high"


def test_unmatched_items_listed(store):
    plan = P.build_grade_plan(store, store.ref)
    assert [u["untrusted_title"] for u in plan["unmatched_items"]] == ["Bonus Reflection"]


def _components(store):
    return P.grade_components(store.conn, store.ref.id)[0]


def _index(store, prefix):
    return next(i for i, c in enumerate(_components(store), 1) if (c["label"] or c["type"]).startswith(prefix))


def test_mcp_mapping_overrides_heuristic_and_survives_sync(store):
    tool = next(w for w in WRITE_TOOLS if w.name == "set_grade_mapping")
    ctx = ToolContext(store=store, clock=lambda: P.from_iso(AT))
    idx = _index(store, "Concept Paper")
    pending = tool.plan(json.dumps({"course": "COMD 358", "component_index": idx, "grade_id": gid(store, "g:14"),
                                    "fraction": 1}), ctx)
    assert "HW4" in pending.summary and "Concept Paper" in pending.summary
    pending.apply()
    plan = P.build_grade_plan(store, store.ref)
    c2 = comp(plan, "Concept Paper")
    assert c2["done_fraction"] == 1.0 and c2["match_confidence"] == "manual"
    # sync: not kalemi aynı dış kimlikle yeniden yazılır (not değişti), eşleştirme kalır
    grade(store, store.ref.id, "g:14", "HW4 — Concept Paper", 9.0, "0–10", "90.00 %")
    plan = P.build_grade_plan(store, store.ref)
    assert comp(plan, "Concept Paper")["score"] == 90.0 and comp(plan, "Concept Paper")["done_fraction"] == 1.0
    clear = tool.plan(json.dumps({"course": "COMD 358", "component_index": idx, "grade_id": gid(store, "g:14"),
                                  "clear": True}), ctx)
    clear.apply()
    assert comp(P.build_grade_plan(store, store.ref), "Concept Paper")["done_fraction"] == 0.5


def test_mapping_errors(store):
    tool = next(w for w in WRITE_TOOLS if w.name == "set_grade_mapping")
    ctx = ToolContext(store=store, clock=lambda: P.from_iso(AT))
    bad = tool.plan(json.dumps({"course": "COMD 358", "component_index": 99, "grade_id": 1}), ctx)
    assert bad["error"]["code"] == "component_not_found"
    bad = tool.plan(json.dumps({"course": "COMD 358", "component_index": 1, "grade_id": 9999}), ctx)
    assert bad["error"]["code"] == "grade_not_found"


def test_cli_map_and_unmap(isolated_home, monkeypatch):
    s = Store(connect(isolated_home / "data.db"))
    s.ref = seed(s)
    idx = _index(s, "Concept Paper")
    hw4 = gid(s, "g:14")
    out = runner.invoke(cli.app, ["grade", "comd358", "--map", f"{idx}={hw4}:0.5"])
    assert out.exit_code == 0, out.output
    assert "HW4" in out.output
    row = s.conn.execute("SELECT component_label, fraction FROM grade_mappings").fetchone()
    assert row["component_label"].startswith("Concept Paper") and row["fraction"] == 0.5
    out = runner.invoke(cli.app, ["grade", "comd358", "--unmap", str(hw4)])
    assert out.exit_code == 0 and s.conn.execute("SELECT COUNT(*) FROM grade_mappings").fetchone()[0] == 0
    bad = runner.invoke(cli.app, ["grade", "comd358", "--map", "x=1"])
    assert bad.exit_code == 1


def test_earned_unchanged_for_matching_grades(store):
    plan = P.build_grade_plan(store, store.ref)
    assert comp(plan, "Elevator")["points"] == 3.5 and comp(plan, "Resume")["points"] == 8.0


def test_alias_stops_at_page_header():
    from odtu_asistan.services.syllabus_rules import parse_aliases

    got = parse_aliases("HW4: Concept Paper COMD358 Professional Communication 26-27 Fall 18.08.26 Week 11")
    assert got == {"homework:4": "Concept Paper"}
    assert parse_aliases("Quiz 1: (Week 6- TBA) Quiz 2: TBA") == {}
