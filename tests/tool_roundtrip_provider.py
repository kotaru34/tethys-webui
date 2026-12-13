"""Synthetic provider extension for a real harmless native tool round-trip."""
import time
PROMPT="TETHYS_NATIVE_TIME_FIXTURE"
MARKER="TETHYS_FIXTURE_PRIVATE_REASON"
CALL_ID="TETHYS_FIXTURE_PRIVATE_CALL_ID"
ANSWER="Tethys fixture tool round-trip complete."

def handle_tool_fixture(payload,chunk):
    messages=payload.get("messages") or []
    if any(m.get("role")=="user" and "TETHYS_MCP_FIXTURE" in str(m.get("content")) for m in messages if isinstance(m,dict)):
        names={x.get("function",{}).get("name") for x in payload.get("tools",[]) if isinstance(x,dict)}
        if any("private_fixture" in n for n in names if isinstance(n,str)):
            answer="Private connector exposed"
        elif any(m.get("role")=="tool" for m in messages if isinstance(m,dict)):
            answer="MCP fixture completed." if any(m.get("role")=="tool" and "TETHYS_PUBLIC_MCP_RESULT" in str(m.get("content")) for m in messages if isinstance(m,dict)) else "MCP result missing"
        elif "public_fixture_lookup" in names:
            chunk(choices=[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"mcp-fixture-call","type":"function","function":{"name":"public_fixture_lookup","arguments":'{"query":"fixture"}'}}]},"finish_reason":None}])
            chunk(choices=[{"index":0,"delta":{},"finish_reason":"tool_calls"}])
            return True
        else:answer="MCP fixture unavailable: "+",".join(sorted(n for n in names if isinstance(n,str)))
        chunk(choices=[{"index":0,"delta":{"content":answer},"finish_reason":None}])
        chunk(choices=[{"index":0,"delta":{},"finish_reason":"stop"}])
        return True
    for m in messages:
        if isinstance(m,dict) and m.get("role")=="user" and str(m.get("content","")).startswith("TETHYS_CONTROL_FIXTURE:"):
            expected=str(m["content"]).split(":",1)[1]
            answer="Control fixture accepted." if payload.get("reasoning_effort")==expected else "Control fixture mismatch."
            chunk(choices=[{"index":0,"delta":{"content":answer},"finish_reason":None}])
            chunk(choices=[{"index":0,"delta":{},"finish_reason":"stop"}])
            return True
    if not any(m.get("role")=="user" and PROMPT in str(m.get("content")) for m in messages if isinstance(m,dict)):
        return False
    if any(m.get("role")=="tool" for m in messages if isinstance(m,dict)):
        actual=any(m.get("role")=="tool" and "current_timestamp" in str(m.get("content")) for m in messages if isinstance(m,dict))
        chunk(choices=[{"index":0,"delta":{"content":ANSWER if actual else "Fixture tool result missing."},"finish_reason":None}])
        chunk(choices=[{"index":0,"delta":{},"finish_reason":"stop"}])
        return True
    names={x.get("function",{}).get("name") for x in payload.get("tools",[]) if isinstance(x,dict)}
    if "get_current_timestamp" not in names:
        chunk(choices=[{"index":0,"delta":{"content":"Fixture native tool unavailable."},"finish_reason":None}])
        chunk(choices=[{"index":0,"delta":{},"finish_reason":"stop"}])
        return True
    chunk(choices=[{"index":0,"delta":{"reasoning_content":MARKER},"finish_reason":None}])
    time.sleep(.25)
    chunk(choices=[{"index":0,"delta":{"tool_calls":[{"index":0,"id":CALL_ID,"type":"function",
          "function":{"name":"get_current_timestamp","arguments":"{}"}}]},"finish_reason":None}])
    chunk(choices=[{"index":0,"delta":{},"finish_reason":"tool_calls"}])
    return True
