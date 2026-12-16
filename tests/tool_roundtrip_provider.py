"""Synthetic provider extension for a real harmless native tool round-trip."""
import time
PROMPT="TETHYS_NATIVE_TIME_FIXTURE"
MARKER="TETHYS_FIXTURE_PRIVATE_REASON"
CALL_ID="TETHYS_FIXTURE_PRIVATE_CALL_ID"
ANSWER="Tethys fixture tool round-trip complete."
GUIDANCE_MARKER="[Model control guidance v1]"
guidance_previous={}


def fixture_results(messages,call_id):
    """Match only the response to our own call, never hidden memory/manifests."""
    return [str(m.get("content")) for m in messages if isinstance(m,dict)
            and m.get("role")=="tool" and m.get("tool_call_id")==call_id]

def fixture_called(messages,call_id):
    return any(c.get("id")==call_id for m in messages if isinstance(m,dict)
               and m.get("role")=="assistant" for c in (m.get("tool_calls") or [])
               if isinstance(c,dict))

def handle_tool_fixture(payload,chunk):
    from code_interpreter_provider import handle_code_fixture
    if handle_code_fixture(payload,chunk):
        return True
    from tethys_schema_provider import handle
    if handle(payload,chunk):
        return True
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
                   and GUIDANCE_MARKER in str(x.get("content"))]
            ok=(payload.get("reasoning_effort")==("none" if mode=="none" else "medium")
                and payload.get("enable_thinking") is (mode!="none")
                and payload.get("thinking_budget")==cap and payload.get("max_tokens")==total
                and all("_tethys_control_anchor_v1" not in x for x in messages))
            option={"none":"instant","low":"fast","medium":"medium","high":"xhigh"}[mode]
            ok=ok and len(hints)==1
            if len(hints)==1:
                i,hint=hints[0]
                content=str(hint.get("content"))
                ok=(ok and hint.get("role")=="developer" and i==messages.index(m)+1
                    and ("thinking: "+option+".") in content and ("task_mode: "+task+".") in content)
            answer="Control fixture accepted." if ok else "Control fixture mismatch."
            chunk(choices=[{"index":0,"delta":{"content":answer},"finish_reason":None}])
            chunk(choices=[{"index":0,"delta":{},"finish_reason":"stop"}])
            return True
    markers=[(i,m) for i,m in enumerate(messages) if m.get("role")=="user"
             and isinstance(m.get("content"),str) and m["content"].startswith("TETHYS_GUIDANCE_FIXTURE:")]
    if markers:
        index,marker=markers[-1]
        _,group,step=marker["content"].split(":")
        step=int(step)
        state=guidance_previous.setdefault(group,{})
        hints=[(i,m) for i,m in enumerate(messages) if m.get("role")=="developer" and GUIDANCE_MARKER in str(m.get("content"))]
        try:
            assert all("_tethys_control_anchor_v1" not in m for m in messages), "internal anchor leaked"
            assert len(hints)==(1 if step in (1,2) else 2), "wrong event count"
            if step in (1,3,4):
                assert hints[-1][0]==index+1, "wrong event placement"
            if step==1:
                assert "thinking: fast." in hints[-1][1]["content"] and "task_mode: code." in hints[-1][1]["content"]
            else:
                parent=state[1 if step in (2,4) else 2]
                # Whole previous wire prefix is invariant except independent
                # upstream system/catalog changes, which are also a failure
                # in this fixed fixture.
                assert messages[:len(parent)]==parent,"historical wire prefix changed"
                assert hints[0][1] == next(m for m in parent if m.get("role")=="developer"),"old event rewritten"
                if step==3:
                    assert "thinking: xhigh." in hints[-1][1]["content"] and "task_mode: research." in hints[-1][1]["content"]
                if step==4:
                    assert "thinking: instant." in hints[-1][1]["content"] and "task_mode: standard." in hints[-1][1]["content"]
                    assert len(markers)==2, "sibling history leaked"
            state[step]=messages
            answer="Guidance fixture accepted."
        except (AssertionError, KeyError) as error:
            answer="Guidance fixture failed: "+str(error)
        chunk(choices=[{"index":0,"delta":{"content":answer},"finish_reason":None}])
        chunk(choices=[{"index":0,"delta":{},"finish_reason":"stop"}])
        if step==4:
            guidance_previous.pop(group,None)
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
