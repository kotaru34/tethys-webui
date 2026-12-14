"""Loopback-only MCP/vector/model-control integration; no production endpoints."""
import json,sys,time,uuid
from pathlib import Path
from saved_chat_acceptance import BASE,call,login
from browser_transport import complete_browser

MODEL="tethys-ci-model"
def mcp(ids,admin,user,second):
    connections=[]
    for name,port in (("public-fixture",18082),("private-fixture",18083)):
        grants=[{"principal_type":"user","principal_id":ids["user"],"permission":"read"}] if name=="public-fixture" else []
        connections.append({"type":"mcp","url":f"http://127.0.0.1:{port}/mcp","auth_type":"none",
                            "info":{"id":name,"name":name},"config":{"enable":True,"access_grants":grants}})
    call("/api/v1/configs/import",admin,{"config":{"tool_server.connections":connections,"chat.tool_search.enable":False}})
    assert [t["id"] for t in call("/api/v1/tools/",user)]==["server:mcp:public-fixture"]
    assert call("/api/v1/tools/",second)==[]
    res=complete_browser(BASE,call,user,MODEL,prompt="TETHYS_MCP_FIXTURE",answer="MCP fixture completed.")
    for marker in ("TETHYS_PUBLIC_MCP_RESULT","TETHYS_PRIVATE_MCP_MARKER","public-fixture_lookup","mcp-fixture-call"):
        assert marker not in res["wire"] and marker not in json.dumps(res["saved"]),marker
    print("PASS loopback MCP ACL, tool round-trip and client projection")

def vector(ids,admin,user,second):
    # Use distinct user rows with identical embeddings: no similarity-based
    # separation could make this test pass accidentally.
    call("/api/v1/retrieval/embedding/update",admin,{"RAG_EMBEDDING_ENGINE":"openai",
         "RAG_EMBEDDING_MODEL":"fixture-embedding","openai_config":{"url":"http://127.0.0.1:18081/v1","key":"fixture"}})
    own={}
    for label,token in (("admin",admin),("user",user),("second",second)):
        start=time.monotonic()
        mem=call("/api/v1/memories/add",token,{"content":"TETHYS_VECTOR_"+label,"type":"user"})
        own[label]=mem["id"]
        print("fixture embedding write",label,round(time.monotonic()-start,3),"s")
    for label,token in (("admin",admin),("user",user),("second",second)):
        result=call("/api/v1/memories/query",token,{"content":"same embedding","k":10})
        returned={mid for batch in result["ids"] for mid in batch}
        assert own[label] in returned,(label,result)
        assert not returned.intersection(v for k,v in own.items() if k!=label),(label,result)
    print("PASS external embedding endpoint and isolated vector collections")

def controls(ids,admin,user,second):
    controls=json.loads((Path(__file__).resolve().parents[1]/"model_controls.example.json").read_text())
    model={"id":MODEL,"name":"Fixture Yuki","base_model_id":None,"meta":{"capabilities":{"builtin_tools":True,"memory":True}},
           "params":{**controls,"function_calling":"native"},"access_grants":[
               {"principal_type":"user","principal_id":ids[k],"permission":"read"} for k in ("user","second")]}
    call("/api/v1/models/model/update",admin,model)
    # Check the final user-facing API, not only the administrator's saved
    # model definition. The upstream public projection must preserve UI
    # metadata while withholding privileged prompts and inference presets.
    for token in (user,second):
        visible=next(m for m in call("/api/models",token)["data"] if m["id"]==MODEL)
        projected=visible["info"]["params"]["model_controls"]
        for key,control in controls["model_controls"].items():
            actual=projected[key]
            assert actual.get("composer")==control.get("composer"), ("composer projection",key,actual)
            assert "refresh_after_tokens" not in actual, ("private refresh configuration exposed",key)
            for option_id,option in control["options"].items():
                public=actual["options"][option_id]
                expected={k:v for k,v in option.items() if k in ("label","composer_text","composer_icon")}
                assert public==expected, ("option projection",key,option_id,public)
    print("PASS model control UI metadata projection and private guidance isolation")
    cases=(("instant","none","standard"),("fast","low","code"),("medium","medium","text"),
           ("xhigh","high","research"),("medium","medium","critical"),("medium","medium","diagnostics"))
    for mode,value,task in cases:
        complete_browser(BASE,call,user,MODEL,prompt="TETHYS_CONTROL_FIXTURE:"+value+":"+task,answer="Control fixture accepted.",
                         extra={"params":{"model_controls":{MODEL:{"thinking":mode,"task_mode":task}}}})
    # The same saved branch, not four unrelated new chats.
    key=str(uuid.uuid4())
    def turn(step,thinking,task,previous=None):
        result=complete_browser(BASE,call,admin,MODEL,admin=True,
            prompt="TETHYS_GUIDANCE_FIXTURE:"+key+":"+str(step),answer="Guidance fixture accepted.",
            chat_id=previous["chat_id"] if previous else None,
            parent_id=previous["message_id"] if previous else None,
            extra={"params":{"model_controls":{MODEL:{"thinking":thinking,"task_mode":task}}}})
        assert "[Model control guidance v1]" not in result["wire"]
        assert "[Model control guidance v1]" not in json.dumps(result["saved"])
        return result
    first=turn(1,"fast","code")
    second=turn(2,"fast","code",first)
    third=turn(3,"xhigh","research",second)
    branch=turn(4,"instant","standard",first)
    print("PASS provider budgets, exact historical guidance, unchanged mode, mode switch and branch isolation")

def main():
    ids=json.loads(sys.argv[1]);ids["second"]=sys.argv[2]
    admin=login("admin@example.test");user=login("user@example.test");second=login("second@example.test")
    mode=sys.argv[3]
    {"mcp":mcp,"vector":vector,"controls":controls}[mode](ids,admin,user,second)
if __name__=="__main__":main()
