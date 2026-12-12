import pytest
from pydantic import BaseModel, ConfigDict, Field

from odtu_asistan.harness import tools as tools_mod
from odtu_asistan.harness.tools import Level, Registry, Tool, ToolContext, ToolError
from odtu_asistan.store.db import connect
from odtu_asistan.store.repo import Store


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")
    days: int = Field(7, ge=1, le=60)


def echo(ctx, args):
    return {"days": args.days}


def boom(ctx, args):
    raise RuntimeError("SECRET-DETAIL from inside")


def not_found(ctx, args):
    raise ToolError("item_not_found", "yok", hint="id'yi kontrol et")


def tool(name, handler=echo, level=Level.READ):
    return Tool(name=name, description=f"{name} açıklaması", params=Args, handler=handler, level=level)


@pytest.fixture
def ctx():
    return ToolContext(store=Store(connect(":memory:")))


def test_schema_shape():
    reg = Registry()
    reg.register(tool("echo"))
    [schema] = reg.schemas()
    assert schema["type"] == "function"
    fn = schema["function"]
    assert fn["name"] == "echo" and fn["description"] == "echo açıklaması"
    assert fn["parameters"]["properties"]["days"] == {"default": 7, "maximum": 60, "minimum": 1,
                                                      "type": "integer"}
    assert fn["parameters"]["additionalProperties"] is False


def test_call_ok(ctx):
    reg = Registry()
    reg.register(tool("echo"))
    assert reg.call("echo", '{"days": 3}', ctx) == {"days": 3}
    assert reg.call("echo", "", ctx) == {"days": 7}
    assert reg.call("echo", '{"days": "5"}', ctx) == {"days": 5}  # sayı string gelirse kabul


def test_tool_above_max_level_cannot_register(monkeypatch):
    monkeypatch.setattr(tools_mod, "MAX_LEVEL", Level.READ)
    reg = Registry()
    for level in (Level.DRAFT, Level.WRITE):
        with pytest.raises(ValueError):
            reg.register(tool("w", level=level))


def test_ceiling_hides_and_blocks(monkeypatch, ctx):
    monkeypatch.setattr(tools_mod, "MAX_LEVEL", Level.WRITE)
    reg = Registry(ceiling=Level.READ)
    reg.register(tool("reader"))
    reg.register(tool("drafter", level=Level.DRAFT))
    reg.register(tool("writer", level=Level.WRITE))
    assert [s["function"]["name"] for s in reg.schemas()] == ["reader"]
    assert reg.call("writer", "{}", ctx)["error"]["code"] == "forbidden_level"

    wide = Registry(ceiling=Level.DRAFT)
    wide.register(tool("drafter", level=Level.DRAFT))
    wide.register(tool("writer", level=Level.WRITE))
    assert [s["function"]["name"] for s in wide.schemas()] == ["drafter"]


def test_max_level_is_read_at_call_time(monkeypatch, ctx):
    monkeypatch.setattr(tools_mod, "MAX_LEVEL", Level.WRITE)
    reg = Registry(ceiling=Level.WRITE)
    reg.register(tool("writer", level=Level.WRITE))
    assert reg.schemas()
    monkeypatch.setattr(tools_mod, "MAX_LEVEL", Level.READ)  # kapı yeniden kapandı
    assert reg.schemas() == []
    assert reg.call("writer", "{}", ctx)["error"]["code"] == "forbidden_level"


def test_shipped_max_level_is_write_but_default_ceiling_is_read():
    # WRITE yalnızca onaylı ödev teslimi için açık; varsayılan tavan READ.
    assert tools_mod.MAX_LEVEL is Level.WRITE
    assert Registry().ceiling is Level.READ


def test_duplicate_name_rejected():
    reg = Registry()
    reg.register(tool("echo"))
    with pytest.raises(ValueError):
        reg.register(tool("echo"))


def test_unknown_tool_lists_available(ctx):
    reg = Registry()
    reg.register(tool("echo"))
    err = reg.call("submit_assignment", "{}", ctx)["error"]
    assert err["code"] == "unknown_tool" and err["available"] == ["echo"]


@pytest.mark.parametrize("raw", ["{days: 3", "[1, 2]", "\"x\""])
def test_malformed_arguments(raw, ctx):
    reg = Registry()
    reg.register(tool("echo"))
    assert reg.call("echo", raw, ctx)["error"]["code"] == "invalid_arguments"


def test_validation_error_does_not_echo_input(ctx):
    reg = Registry()
    reg.register(tool("echo"))
    err = reg.call("echo", '{"days": "SEKRET-INPUT-VALUE", "extra": "SEKRET-EXTRA"}', ctx)["error"]
    assert err["code"] == "invalid_arguments"
    fields = {d["field"] for d in err["details"]}
    assert fields == {"days", "extra"}
    assert "SEKRET" not in repr(err)

    err = reg.call("echo", '{"days": 999}', ctx)["error"]
    assert err["details"][0]["field"] == "days" and "60" in err["details"][0]["problem"]
    assert "999" not in repr(err)


def test_handler_errors_are_structured(ctx):
    reg = Registry()
    reg.register(tool("boom", handler=boom))
    reg.register(tool("nf", handler=not_found))
    err = reg.call("boom", "{}", ctx)["error"]
    assert err["code"] == "tool_failed:RuntimeError" and "SECRET-DETAIL" not in repr(err)
    assert reg.call("nf", "{}", ctx)["error"] == {"code": "item_not_found", "message": "yok",
                                                 "hint": "id'yi kontrol et"}
