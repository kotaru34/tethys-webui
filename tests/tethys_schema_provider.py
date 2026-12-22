"""Disposable provider checks for exact-name schema retrieval and bounded discovery."""
import json

PREFIX = "TETHYS_SCHEMA_FIXTURE:"
ANSWER = "Tethys schema fixture accepted."
previous = {}
completed = {}


def handle(payload, chunk):
    messages = payload.get("messages", [])
    marker = next((m.get("content") for m in reversed(messages) if m.get("role") == "user"
                   and isinstance(m.get("content"), str)
                   and m["content"].startswith(PREFIX)), None)
    if not marker:
        return False

    def reply(content):
        previous.pop(marker, None)
        chunk(choices=[{"index": 0, "delta": {"content": content}, "finish_reason": None}])
        chunk(choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}])
        return True

    def invoke(cid, name, args):
        chunk(choices=[{"index": 0, "delta": {"tool_calls": [
            {"index": 0, "id": cid, "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}]}, "finish_reason": None}])
        chunk(choices=[{"index": 0, "delta": {}, "finish_reason": "tool_calls"}])
        return True

    def result(cid):
        found = [m.get("content") for m in messages
                 if m.get("role") == "tool" and m.get("tool_call_id") == cid]
        assert len(found) <= 1, "duplicate result"
        return found[0] if found else None

    def schema(cid):
        value = json.loads(result(cid))
        assert value.get("protocol") == "tethys-tool-schema-v1"
        return value

    def load(cid, names):
        return invoke(cid, "get_tool_schemas", {"names": names})

    try:
        mode = marker.split(":")[1]
        tools = payload.get("tools") or []
        finishing = payload.get("tool_choice") == "none"
        guidance = [(i, m) for i, m in enumerate(messages)
                    if m.get("role") == "developer" and "[Model control guidance v1]" in str(m.get("content"))]
        assert len(guidance) == 1, "developer event duplicated or lost"
        first_marker = marker.replace(":followup:", ":normal:") if mode == "followup" else marker
        assert guidance[0][0] == next(i for i, m in enumerate(messages) if m.get("content") == first_marker) + 1
        if mode == "followup":
            prior_messages, prior_tools = completed.pop(first_marker)
            assert messages[:len(prior_messages)] == prior_messages, "previous completed tool turn prefix changed"
            assert tools == prior_tools, "provider tools changed across turns"
            return reply(ANSWER)
        assert all("_tethys_control_anchor_v1" not in m for m in messages)
        if marker in previous:
            prior_messages, prior_tools = previous[marker]
            assert messages[:len(prior_messages)] == prior_messages, "message prefix changed"
            assert tools == prior_tools, "provider tools changed"
        previous[marker] = (messages, tools)
        if not finishing:
            names = {t.get("function", {}).get("name") for t in tools}
            assert {"get_tool_schemas", "call_tool"} <= names, "schema tools missing"
            assert "search_tools" not in names and "get_current_timestamp" not in names
            dispatcher = next(t["function"] for t in tools if t.get("function", {}).get("name") == "call_tool")
            assert dispatcher.get("strict") is not True
            params = dispatcher["parameters"]["properties"]["calls"]["items"]["properties"]["params"]
            assert params["type"] == "object", "nested JSON string advertised"
        system = "\n".join(str(m.get("content", "")) for m in messages if m.get("role") == "system")
        assert "SCHEMA_FIXTURE_INSTRUCTION" in system, "custom instructions missing"
        assert "Never encode params as a string" in system, "wire format instruction missing"
        if mode == "catalog":
            assert "Deferred tools:\n" not in system
            if result("catalog-1") is None:
                return load("catalog-1", [])
            assert "- get_current_timestamp\n" in schema("catalog-1")["catalog"]
            if result("catalog-2") is None:
                return load("catalog-2", [])
            assert "catalog" not in schema("catalog-2")
            return reply(ANSWER)
        assert "Deferred tools:\n" in system and "get_current_timestamp" in system
        if mode == "unknown":
            for i in range(3):
                cid, name = f"missing-{i}", f"nonexistent_fixture_{i}"
                if result(cid) is None:
                    assert not finishing, "premature stop"
                    return load(cid, [name])
                value = schema(cid)
                assert value["tools"] == [] and value["unknown"] == [name]
            assert finishing, "no-progress guard did not stop"
            return reply(ANSWER)
        if mode == "invalid":
            if result("bad-params") is None:
                return invoke("bad-params", "call_tool", {"calls": [
                    {"tool_name": "get_current_timestamp", "params": '{"unused":"missing brace"'}
                ]})
            assert "calls[0] (call 1).params: invalid JSON at line 1, column" in result("bad-params")
            assert "Other calls in the batch may still execute" in result("bad-params")
            assert "The target tool was not executed" in result("bad-params")
            return reply(ANSWER)
        if mode == "invalid-batch":
            if result("bad-shape") is None:
                return invoke("bad-shape", "call_tool", {"calls": [
                    {"tool_name": "get_current_timestamp", "params": {}},
                    {"params": {}},
                    {"tool_name": "get_current_timestamp"},
                    {"tool_name": "get_current_timestamp"},
                ]})
            error = result("bad-shape")
            assert "calls[1] (call 2): missing field(s): tool_name" in error
            assert "calls[2] (call 3): missing field(s): params" in error
            assert "No calls in this batch were executed" in error
            assert "key order does not matter" in error
            return reply(ANSWER)
        if mode == "recovery":
            examples = [
                {"calls": {"name": "get_current_timestamp", "arguments": {}}},
                {"calls": [{"params": {}}, {"tool_name": "get_current_timestamp"}]},
                {"calls": [{"params": {}}], "tool_name": "get_current_timestamp"},
                {"calls": '[{"tool_name":"get_current_timestamp","params":{}]'},
                {"calls": '[{"tool_name":"get_current_timestamp","params":{}} , {"tool_name":"get_current_timestamp","params":{}]'},
            ]
            for index, args in enumerate(examples):
                cid = f"recover-{index}"
                if result(cid) is None:
                    return invoke(cid, "call_tool", args)
                assert "current_timestamp" in result(cid), "recovered call did not execute"
            return reply(ANSWER)
        if mode == "wrapped-schema":
            if result("wrapped-load") is None:
                # The UI regression: a native schema loader invoked through call_tool.
                return invoke("wrapped-load", "call_tool", {
                    "tool_name": "get_tool_schemas", "params": {"names": ["get_current_timestamp"]}
                })
            wrapper = json.loads(result("wrapped-load"))
            entries = wrapper["results"]
            assert len(entries) == 1 and entries[0]["tool_name"] == "get_tool_schemas"
            assert entries[0]["status"] == "completed", "wrapped schema lookup did not execute"
            value = json.loads("".join(part["text"] for part in entries[0]["output"]))
            assert [spec["name"] for spec in value["tools"]] == ["get_current_timestamp"]
            if result("wrapped-repeat") is None:
                return load("wrapped-repeat", ["get_current_timestamp"])
            repeated = schema("wrapped-repeat")
            assert repeated["tools"] == [] and repeated["already_loaded"] == ["get_current_timestamp"], "wrapped result not recognized in history"
            return reply(ANSWER)
        if mode == "legacy":
            if result("legacy-execute") is None:
                return invoke("legacy-execute", "call_tool", {"calls": [
                    {"tool_name": "get_current_timestamp", "params": "{}"}
                ]})
            assert "current_timestamp" in result("legacy-execute")
            return reply(ANSWER)
        assert mode == "normal"
        if result("schema-1") is None:
            return load("schema-1", ["get_current_timestamp"])
        assert [s["name"] for s in schema("schema-1")["tools"]] == ["get_current_timestamp"]
        if result("schema-2") is None:
            return load("schema-2", ["get_current_timestamp", "nonexistent_fixture"])
        value = schema("schema-2")
        assert value["tools"] == [] and value["already_loaded"] == ["get_current_timestamp"]
        assert value["unknown"] == ["nonexistent_fixture"]
        if result("execute-1") is None:
            assert not finishing
            return invoke("execute-1", "call_tool", {"calls": [
                {"tool_name": "get_current_timestamp", "params": {}}
            ]})
        assert "current_timestamp" in result("execute-1"), "timestamp tool did not execute"
        completed[marker] = (messages, tools)
        return reply(ANSWER)
    except (AssertionError, KeyError, ValueError, TypeError) as error:
        return reply("Tethys schema fixture failed: " + str(error))
