"""Contract checks against the composed upstream dispatcher (no VM commands run)."""
import ast
import asyncio
import json
import math
import re
import sys
import types
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tool_discovery import tethys


def functions(path, names, scope):
    source = ast.parse(path.read_text())
    body = [node for node in source.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name in names]
    assert {node.name for node in body} == set(names)
    exec(compile(ast.Module(body=body, type_ignores=[]), str(path), "exec"), scope)


async def main(root):
    utils = Path(root) / "backend/open_webui/utils"
    scope = dict(ast=ast, json=json, math=math, re=re, uuid4=uuid4, JSONCodec=json,
                 CALL_TOOL_NAME="call_tool", SEARCH_TOOL_NAME="search_tools",
                 SCHEMA_TOOL_NAME=tethys.SCHEMA_TOOL_NAME, build_catalog=tethys.build_catalog,
                 make_instruction=tethys.make_instruction, get_tool_schemas=tethys.get_tool_schemas,
                 add_or_update_system_message=lambda text, messages, **kw: [*messages, {"content": text}])
    functions(utils / "tool_calling.py", ["parse_arguments", "_check_json_value"], scope)
    functions(utils / "tool_search.py", ["apply_tool_search", "split_tool_call_batches", "resolve_tool_call"], scope)

    class Config:
        engine = "tethys"

        @classmethod
        async def get(cls, *args):
            return cls.engine

        @staticmethod
        async def get_many(*names):
            return dict(zip(names, [True, 100, "", 5, 3], strict=True))

    async def config():
        return {"list_tools": True}

    async def stub(*args, **kwargs):
        return None

    scope.update(Config=Config, get_tool_search_config=config,
                 select_deferred_tools=lambda tools, config: sorted(tools),
                 build_deferred_tools_listing=lambda *_: "")
    builtin = types.ModuleType("open_webui.tools.builtin")
    builtin.search_tools = stub
    helpers = types.ModuleType("open_webui.utils.tools")
    helpers.get_async_tool_function_and_apply_extra_params = stub
    helpers.get_builtin_function_introspection = lambda x: None
    helpers.get_builtin_tool_spec = lambda x: {}

    async def registry(engine, role, allowed):
        Config.engine = engine
        tools = {name: {"spec": {"name": name}} for name in allowed}
        with patch.dict(sys.modules, {"open_webui.tools.builtin": builtin,
                                      "open_webui.utils.tools": helpers}):
            await scope["apply_tool_search"]({"messages": []}, {}, tools,
                                             extra_params={"__user__": {"role": role}})
        return tools

    owner = await registry("tethys", "admin", ["terminal", "other"])
    community = await registry("tethys", "user", ["other"])
    legacy = await registry("bm25", "admin", ["other"])
    for registry_, expected_type, hidden, strict in [
        (owner, "object", False, False), (community, "object", True, False),
        (legacy, "string", True, True),
    ]:
        wrapper = registry_["call_tool"]
        assert wrapper["hidden"] is hidden
        assert wrapper["spec"]["strict"] is strict
        params = wrapper["spec"]["parameters"]["properties"]["calls"]["items"]["properties"]["params"]
        assert params["type"] == expected_type

    def batch(entries, registry_=owner):
        return scope["split_tool_call_batches"]([{"id": "test", "function": {
            "name": "call_tool", "arguments": json.dumps({"calls": entries})
        }}], registry_)

    def invoke(params, name="terminal", registry_=owner):
        item, = batch([{"tool_name": name, "params": params}], registry_)
        error = scope["resolve_tool_call"](item, registry_)
        return item, error

    # Regression: preserve literal dollar signs, backslashes, embedded quotes and real newlines.
    command = 'printf "%s\\n" "\\$d"\nssh host \'echo "hello"; for d in /opt/a /opt/b; do echo "$d"; done\''
    args = {"command": command, "sudo": False}
    for params in (args, json.dumps(args)):
        item, error = invoke(params)
        assert not error and item["function"]["name"] == "terminal"
        assert json.loads(item["function"]["arguments"]) == args
        assert item["provider_function"]["name"] == "call_tool"

    calls = batch([{"tool_name": "terminal", "params": args}, {"tool_name": "other", "params": {}}])
    assert [item["id"] for item in calls] == ["test", "test:1"]
    for item in calls:
        assert not scope["resolve_tool_call"](item, owner)
    assert json.loads(calls[0]["function"]["arguments"]) == args
    assert json.loads(calls[1]["function"]["arguments"]) == {}

    for bad in (json.dumps(args)[:-1], [], None):
        item, error = invoke(bad)
        assert "Invalid params" in error and "not executed" in error
        assert item["function"]["name"] == "call_tool"
    for name in ("missing", "call_tool", "get_tool_schemas"):
        item, error = invoke({}, name)
        assert error and item["function"]["name"] == "call_tool"
    item, error = invoke(args, registry_=community)
    assert error and item["function"]["name"] == "call_tool"
    print("PASS composed dispatcher: object schemas, exact quoted commands, batches, legacy replay, malformed args, admin visibility and registry ACL")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
