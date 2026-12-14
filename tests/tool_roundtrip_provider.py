"""Synthetic provider extension for a real harmless native tool round-trip."""
import time
PROMPT="TETHYS_NATIVE_TIME_FIXTURE"
MARKER="TETHYS_FIXTURE_PRIVATE_REASON"
CALL_ID="TETHYS_FIXTURE_PRIVATE_CALL_ID"
ANSWER="Tethys fixture tool round-trip complete."

def fixture_results(messages,call_id):
    """Match only the response to our own call, never hidden memory/manifests."""
    return [str(m.get("content")) for m in messages if isinstance(m,dict)
            and m.get("role")=="tool" and m.get("tool_call_id")==call_id]

def fixture_called(messages,call_id):
    return any(c.get("id")==call_id for m in messages if isinstance(m,dict)
               and m.get("role")=="assistant" for c in (m.get("tool_calls") or [])
               if isinstance(c,dict))

def handle_tool_fixture(payload,chunk):
    messages=payload.get("messages") or []
    if any(m.get("role")=="user" and "TETHYS_INHERITED_SCOPE_FIXTURE" in str(m.get("content")) for m in messages if isinstance(m,dict)):
        body=str(messages)
        knowledge="TETHYS_KNOWLEDGE_SENTINEL" in body
        skill="TETHYS_SKILL_SENTINEL" in body
        answer=("Admin inherited resources observed." if knowledge and skill else
                "Community inherited resources isolated." if not knowledge and not skill else
                "Inherited resource scope mismatch.")
        chunk(choices=[{"index":0,"delta":{"content":answer},"finish_reason":None}])
        chunk(choices=[{"index":0,"delta":{},"finish_reason":"stop"}])
        return True
    if any(m.get("role")=="user" and "TETHYS_FILTER_SCOPE_FIXTURE" in str(m.get("content")) for m in messages if isinstance(m,dict)):
        found=any("TETHYS_GLOBAL_FILTER_SENTINEL" in str(m.get("content")) for m in messages if isinstance(m,dict))
        answer="Admin filter observed." if found else "Community filter isolated."
        chunk(choices=[{"index":0,"delta":{"content":answer},"finish_reason":None}])
        chunk(choices=[{"index":0,"delta":{},"finish_reason":"stop"}])
        return True
    if any(m.get("role")=="user" and "TETHYS_MCP_FIXTURE" in str(m.get("content")) for m in messages if isinstance(m,dict)):
        names={x.get("function",{}).get("name") for x in payload.get("tools",[]) if isinstance(x,dict)}
        if any("private-fixture" in n or "private_fixture" in n for n in names if isinstance(n,str)):
            answer="Private connector exposed"
        elif fixture_called(messages,"mcp-fixture-call") or fixture_results(messages,"mcp-fixture-call"):
            answer="MCP fixture completed." if any("TETHYS_PUBLIC_MCP_RESULT" in result for result in fixture_results(messages,"mcp-fixture-call")) else "MCP result missing"
        elif "public-fixture_lookup" in names:
            chunk(choices=[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"mcp-fixture-call","type":"function","function":{"name":"public-fixture_lookup","arguments":'{"query":"fixture"}'}}]},"finish_reason":None}])
            chunk(choices=[{"index":0,"delta":{},"finish_reason":"tool_calls"}])
            return True
        else:answer="MCP fixture unavailable: "+",".join(sorted(n for n in names if isinstance(n,str)))
        chunk(choices=[{"index":0,"delta":{"content":answer},"finish_reason":None}])
        chunk(choices=[{"index":0,"delta":{},"finish_reason":"stop"}])
        return True
    for m in messages:
        if isinstance(m,dict) and m.get("role")=="user" and str(m.get("content","")).startswith("TETHYS_NATIVE_SEARCH_FIXTURE:"):
            _,profile,expected=str(m["content"]).split(":",2)
            names={x.get("function",{}).get("name") for x in payload.get("tools",[]) if isinstance(x,dict)}
            search_spec=next((x.get("function",{}) for x in payload.get("tools",[]) if x.get("function",{}).get("name")=="search_web"),{})
            props=search_spec.get("parameters",{}).get("properties",{})
            if expected!="admin" and "unsafe_fixture" in names:
                answer="Unsafe tool exposed"
            elif expected!="admin" and (set(props.get("profile",{}).get("enum",[]))!={"standard","private","tor"} or "onion" not in props.get("category",{}).get("enum",[])):
                answer="Search profile schema mismatch"
            elif fixture_called(messages,"native-search-fixture-call") or fixture_results(messages,"native-search-fixture-call"):
                result=" ".join(fixture_results(messages,"native-search-fixture-call"))
                ok=("profile_not_allowed" in result and "TETHYS_NATIVE_EXECUTED_" not in result) if expected=="denied" else ("TETHYS_NATIVE_EXECUTED_"+profile in result)
                answer="Native search fixture accepted." if ok else "Native search fixture mismatch."
            elif "search_web" in names:
                chunk(choices=[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"native-search-fixture-call","type":"function","function":{"name":"search_web","arguments":__import__("json").dumps({"query":"fixture","profile":profile.removesuffix("-onion"),"category":"onion" if profile.endswith("-onion") else "standard"})}}]},"finish_reason":None}])
                chunk(choices=[{"index":0,"delta":{},"finish_reason":"tool_calls"}])
                return True
            else:answer="Native search unavailable: "+",".join(sorted(n for n in names if isinstance(n,str)))
            chunk(choices=[{"index":0,"delta":{"content":answer},"finish_reason":None}])
            chunk(choices=[{"index":0,"delta":{},"finish_reason":"stop"}])
            return True
    for m in messages:
        if isinstance(m,dict) and m.get("role")=="user" and str(m.get("content","")).startswith("TETHYS_CONTROL_FIXTURE:"):
            _,mode,task=str(m["content"]).split(":",2)
            cap,total={"none":(None,40960),"low":(800,41760),"medium":(2048,43008),"high":(40960,81920)}[mode]
            hints=[(i,x) for i,x in enumerate(messages) if isinstance(x,dict)
                   and "[Tethys turn guidance v1]" in str(x.get("content"))]
            ok=(payload.get("reasoning_effort")==("none" if mode=="none" else "medium")
                and payload.get("enable_thinking") is (mode!="none")
                and payload.get("thinking_budget")==cap and payload.get("max_tokens")==total
                and "tethys_reasoning_profile" not in payload and "tethys_task_profile" not in payload)
            expect_hint=mode!="none" or task!="standard"
            ok=ok and len(hints)==int(expect_hint)
            if expect_hint and len(hints)==1:
                i,hint=hints[0]
                content=str(hint.get("content"))
                ok=(ok and hint.get("role")=="developer" and i==messages.index(m)+1
                    and (("Reasoning mode: "+mode+".") in content)==(mode!="none")
                    and (("Task mode: "+task+".") in content)==(task!="standard"))
            answer="Control fixture accepted." if ok else "Control fixture mismatch."
            chunk(choices=[{"index":0,"delta":{"content":answer},"finish_reason":None}])
            chunk(choices=[{"index":0,"delta":{},"finish_reason":"stop"}])
            return True
    if not any(m.get("role")=="user" and PROMPT in str(m.get("content")) for m in messages if isinstance(m,dict)):
        return False
    if fixture_called(messages,CALL_ID) or fixture_results(messages,CALL_ID):
        actual=any("current_timestamp" in result for result in fixture_results(messages,CALL_ID))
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
