"""Contract checks against the composed upstream dispatcher (no VM commands run)."""
import ast
import asyncio
import json
import math
import re
import random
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
    functions(utils / "tool_calling.py", ["parse_arguments", "_check_json_value", "_coerce_scalar",
                                        "_coerce", "normalize_arguments"], scope)
    calling = types.ModuleType("open_webui.utils.tool_calling")
    calling._check_json_value = scope["_check_json_value"]
    calling.normalize_arguments = scope["normalize_arguments"]
    sys.modules[calling.__name__] = calling
    functions(utils / "tool_search.py", ["apply_tool_search", "_dispatch_fields", "_dispatch_parse",
              "_dispatch_json_pairs", "_dispatch_json_load", "_dispatch_repair_structure", "_dispatch_escape_literal_controls", "_dispatch_json_hint",
              "_dispatch_read", "_dispatch_aliases", "_dispatch_params_hint", "_dispatch_entries", "_dispatch_schema_errors",
              "split_tool_call_batches", "resolve_tool_call"], scope)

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
    owner["terminal"]["spec"]["parameters"] = {
        "type": "object", "properties": {"command": {"type": "string"}, "sudo": {"type": "boolean"}},
        "required": ["command"], "additionalProperties": False,
    }
    owner["get_tool_schemas"]["spec"]["parameters"] = {
        "type": "object", "properties": {"names": {"type": "array", "items": {"type": "string"}}},
        "required": ["names"], "additionalProperties": False,
    }
    for registry_, expected_type, hidden, strict in [
        (owner, "object", False, False), (community, "object", True, False),
        (legacy, "string", True, True),
    ]:
        wrapper = registry_["call_tool"]
        assert wrapper["hidden"] is hidden
        assert wrapper["spec"]["strict"] is strict
        params = wrapper["spec"]["parameters"]["properties"]["calls"]["items"]["properties"]["params"]
        assert params["type"] == expected_type

    def raw_batch(raw, registry_=owner):
        return scope["split_tool_call_batches"]([{"id": "test", "function": {
            "name": "call_tool", "arguments": raw
        }}], registry_)

    def batch(entries, registry_=owner):
        return raw_batch(json.dumps({"calls": entries}), registry_)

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
        assert "calls[0] (call 1).params" in error and "not executed" in error
        assert "Other calls in the batch may still execute" in error
        if isinstance(bad, str):
            assert "invalid JSON at line 1, column" in error and "Input ended before the JSON was complete" in error
        assert item["function"]["name"] == "call_tool"
    # Reversed keys are valid. Incomplete objects are not.
    reversed_entry, = batch([{"params": args, "tool_name": "terminal"}])
    assert not scope["resolve_tool_call"](reversed_entry, owner)
    assert json.loads(reversed_entry["function"]["arguments"]) == args

    def reject(payload, *expected, raw=False):
        item, = scope["split_tool_call_batches"]([{"id": "test", "function": {
            "name": "call_tool", "arguments": payload if raw else json.dumps(payload)
        }}], owner)
        assert item["function"]["name"] == "call_tool" and "provider_batch" not in item
        error = item["execution_error"]
        assert "No calls in this batch were executed." in error
        for message in expected:
            assert message in error, error

    reject({"calls": [{"tool_name": "terminal", "params": {}}, {"params": {}}, {"tool_name": "terminal"}, {"tool_name": "terminal"}]},
           "calls[1] (call 2): missing field(s): tool_name", "calls[2] (call 3): missing field(s): params",
           "key order does not matter")
    reject({"calls": [{"tool_name": "terminal", "params": {}, "unexpected": "SECRET_VALUE"}]},
           "calls[0] (call 1): unexpected field(s): 'unexpected'")
    reject({"calls": [{"tool_name": "terminal", "params": {}}], "tool_name": "terminal"},
           "call_tool top level: unexpected field(s): 'tool_name'")
    reject({"calls": []}, "calls: array is empty")
    reject({"calls": {}}, "calls: expected an array")
    reject({"calls": ["terminal"]}, "calls[0] (call 1): expected an object")
    reject('{"calls":[', "call_tool arguments: invalid JSON at line 1, column", raw=True)

    # Shape repair must preserve the exact requested target and argument content.
    entry = {"tool_name": "terminal", "params": args}
    aliases = {"name": "terminal", "arguments": args}
    for model_payload in [
        entry, [entry], {"calls": entry}, {"calls": json.dumps([entry])},
        {"calls": [json.dumps(entry)]}, {"calls": [aliases]},
        {"calls": [{"params": args}], "tool_name": "terminal"},
        {"calls": [{"type": "function", "function": aliases}]},
        {"calls": [{"tool_name": "terminal", **args}]},
        {"calls": [{"params": args}, {"tool_name": "terminal"}]},
        {"calls": [{"tool_name": "terminal"}, {"params": args}]},
        {"calls": [{"tool": "terminal", "args": json.dumps(args)}]},
    ]:
        raw = json.dumps(model_payload)
        item, = raw_batch(raw)
        assert not item.get("execution_error"), item
        assert item["provider_batch"]["function"]["arguments"] == raw
        assert not scope["resolve_tool_call"](item, owner), item
        assert item["function"]["name"] == "terminal"
        assert json.loads(item["function"]["arguments"]) == args

    # Native JSON, fenced JSON, double encoding and trailing commas outside strings.
    rng = random.Random(382)
    for _ in range(100):
        alphabet = "abcd$,{}[] :;é" + ''.join(map(chr, [92, 34, 39, 10, 9]))
        exact = "".join(rng.choice(alphabet) for _ in range(80))
        command_args = {"command": exact, "sudo": False}
        entry_text = json.dumps({"tool_name": "terminal", "params": command_args}, ensure_ascii=False)
        for raw in ('{"calls":[' + entry_text + ',],}', json.dumps('{"calls":[' + entry_text + ']}'),
                    chr(96)*3 + "json" + chr(10) + entry_text + chr(10) + chr(96)*3,
                    '{"calls":[' + entry_text[:-1] + ']}',
                    json.dumps({"calls": "[" + entry_text[:-1] + "]"})):
            item, = raw_batch(raw)
            assert not item.get("execution_error"), item
            assert not scope["resolve_tool_call"](item, owner)
            assert json.loads(item["function"]["arguments"]) == command_args

    # Reproduce the exact nested calls-string bug from the UI.
    for command in ("cd ~/tethys-search-dev-c013 2>/dev/null && pwd && git rev-parse --short HEAD && git branch --show-current",
                    "pwd; ls /mnt/uploads"):
        malformed = '[{"tool_name": "terminal", "params": {"command": ' + json.dumps(command) + '}]'
        item, = raw_batch(json.dumps({"calls": malformed}))
        assert not item.get("execution_error"), item
        assert not scope["resolve_tool_call"](item, owner)
        assert json.loads(item["function"]["arguments"]) == {"command": command}

    # Nested array closure is also recoverable with an explicit enclosing brace.
    item, = raw_batch('{"calls":[{"tool_name":"get_tool_schemas","params":{"names":["terminal"}}]}')
    assert not item.get("execution_error"), item
    assert not scope["resolve_tool_call"](item, owner)
    assert item["function"]["name"] == "get_tool_schemas"
    assert json.loads(item["function"]["arguments"]) == {"names": ["terminal"]}

    # No guessing missing string content, dangling EOF, or an unmatched extra closer.
    reject('{"calls":[{"tool_name":"terminal","params":{"command":"abc', "Close the string", raw=True)
    reject('{"calls":[{"tool_name":"terminal","params":{"command":"abc"}', "invalid JSON", raw=True)
    reject('{"calls":[{"tool_name":"terminal","params":{"command":"abc"]}}]}', "Unexpected closing delimiter", raw=True)
    reject('{"calls":[{"tool_name":"terminal","params":{"command":"a","command":"b"}]}',
           "duplicate JSON field", raw=True)
    incomplete = {"id": "test", "function": {"name": "call_tool", "arguments": '{"calls":[{"tool_name":"terminal","params":{"command":"abc"}]}'},
                  "execution_error": "Incomplete provider response"}
    assert scope["split_tool_call_batches"]([incomplete], owner) == [incomplete]

    # Explicit Python literals remain supported; broken JSON escapes are not guessed.
    raw = repr({"calls": [entry]})
    item, = raw_batch(raw)
    assert not scope["resolve_tool_call"](item, owner)
    assert json.loads(item["function"]["arguments"]) == args

    # Multiple explicit pairs collapse in order, never crossing another complete member.
    items = batch([{"tool_name": "terminal"}, {"params": args}, {"params": {}}, {"tool_name": "other"}])
    assert len(items) == 2 and [item["dispatcher_index"] for item in items] == [0, 2]
    assert all(not scope["resolve_tool_call"](item, owner) for item in items)
    assert [item["function"]["name"] for item in items] == ["terminal", "other"]

    reject({"calls": [{"params": args}, {"params": args}], "tool_name": "terminal"}, "unexpected field(s)")
    reject({"calls": [entry, {"tool_name": "terminal"}]},
           "calls[1] (call 2): missing field(s): params", "extra/incomplete call")
    reject({"calls": [{"tool_name": "terminal", "name": "other", "params": args}]},
           "competing fields", "tool_name")
    reject('{"calls":[{"tool_name":"terminal","tool_name":"other","params":{}}]}',
           "calls[0]", "duplicate JSON field", raw=True)
    reject('{"calls":[{"tool_name":"terminal","params":{"command":"first","command":"second"}}]}',
           "calls[0].params", "duplicate JSON field", raw=True)
    reject('{"calls":[{"tool_name":"terminal","params":{"command":"redacted' + chr(92) + '$d"}}]}',
           "invalid JSON", "backslashes inside strings must be doubled", raw=True)
    reject('{"calls":[{"tool_name":"terminal","params":{,}}]}', "invalid JSON", raw=True)
    reject('{"calls":[{"tool_name":"terminal","params":{"command":"REDACTED_SECRET', "Close the string", raw=True)

    for params, expected in [
        ({"commmand": "REDACTED_SECRET"}, ("params.command: required argument missing", "params.commmand: unknown argument", "Did you mean 'command'")),
        ({"command": ["hostname"]}, ("params.command: expected string",)),
        ({"sudo": True}, ("params.command: required argument missing",)),
        ('{"command":"one","command":"two"}', ("duplicate JSON field",)),
    ]:
        item, error = invoke(params)
        assert error and all(message in error for message in expected), error
        assert "REDACTED_SECRET" not in error
        assert item["function"]["name"] == "call_tool"

    item, error = invoke(args, "termnal")
    assert "Did you mean 'terminal'" in error and item["function"]["name"] == "call_tool"
    # Recovery does not expose a tool absent from the request-local registry.
    item, = raw_batch(json.dumps({"calls": {"name": "terminal", "arguments": args}}), community)
    assert scope["resolve_tool_call"](item, community)
    # Other engines reject noncanonical shapes as before.
    item, = raw_batch(json.dumps({"calls": {"tool_name": "other", "params": {}}}), legacy)
    assert "execution_error" in item

    for name in ("missing", "call_tool"):
        item, error = invoke({}, name)
        assert error and item["function"]["name"] == "call_tool"
    for params in ({"names": ["terminal"]}, '{"names":["terminal"]}'):
        item, error = invoke(params, "get_tool_schemas")
        assert not error and item["function"]["name"] == "get_tool_schemas"
        assert json.loads(item["function"]["arguments"]) == {"names": ["terminal"]}
    item, error = invoke({"names": ["other"]}, "get_tool_schemas", legacy)
    assert error and item["function"]["name"] == "call_tool"
    # Real upstream provider replay groups the resolved schema result under the
    # original call_tool ID; schema discovery must recognize that envelope.
    functions(utils / "misc.py", ["merge_tool_call_batches"], scope)
    item, error = invoke({"names": ["terminal"]}, "get_tool_schemas")
    assert not error
    candidates = {"terminal": owner["terminal"]["spec"]}
    catalog = tethys.build_catalog(candidates)
    schema_output = tethys.schema_result(["terminal"], candidates, {"catalog": catalog, "list_tools": True, "max_batch": 5})
    resolved = {"type": "function_call", "call_id": item["id"], "id": item["id"],
                **item["function"], "provider_batch": item["provider_batch"]}
    output = {"type": "function_call_output", "call_id": item["id"], "status": "completed",
              "output": [{"type": "input_text", "text": schema_output}]}
    replay = scope["merge_tool_call_batches"]([resolved, output])
    assert replay[0]["name"] == "call_tool" and replay[0]["arguments"] == item["provider_batch"]["function"]["arguments"]
    messages = [{"role": "assistant", "tool_calls": [{"id": item["id"], "function": {"name": replay[0]["name"], "arguments": replay[0]["arguments"]}}]},
                {"role": "tool", "tool_call_id": item["id"], "content": replay[1]["output"][0]["text"]}]
    assert tethys.known_context(messages, candidates, catalog)[0] == {"terminal": tethys.schema_key(candidates["terminal"])}
    item, error = invoke(args, registry_=community)
    assert error and item["function"]["name"] == "call_tool"
    print("PASS composed dispatcher: object schemas, exact quoted commands, structural recovery, anchored missing closers, schema routing and replay, exact payload preservation, schema diagnostics, legacy replay, admin visibility and registry ACL")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
