#!/usr/bin/env python3
"""Stage-only live native Search chat acceptance. Host guard; in-container client.
Uses real NInfer. Never prints tokens, reasoning, prompt internals or tool results.
"""
import asyncio
import getpass
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, build_opener, ProxyHandler
import uuid

STAGE="open-webui-stage"
MODEL="Qwen3.8-Flash-Next"
TOOL="tethys_search"
BASE="http://127.0.0.1:8080"
OPENER=build_opener(ProxyHandler({}))


def check(ok, message):
    if not ok:
        raise RuntimeError(message)


def call(path, token=None, body=None, method=None, expected=200):
    headers={"Content-Type":"application/json"}
    if token: headers["Authorization"]="Bearer "+token
    req=Request(BASE+path, headers=headers,
                data=None if body is None else json.dumps(body).encode(), method=method)
    try:
        with OPENER.open(req, timeout=90) as r:
            status=r.status
            data=r.read()
    except HTTPError as e:
        status=e.code
        data=b"null"
    check(status==expected, f"{method or ('POST' if body is not None else 'GET')} {path}: HTTP {status}, expected {expected}")
    return json.loads(data) if data else None


def inspect(name):
    p=subprocess.run(["docker","inspect",name],capture_output=True,text=True)
    check(p.returncode==0,"docker inspect failed")
    return json.loads(p.stdout)[0]


def host():
    stage, live=inspect(STAGE),inspect("open-webui")
    check(stage["Id"]!=live["Id"] and stage["State"]["Running"] and live["State"]["Running"],"stage/live guard")
    check(stage["HostConfig"]["PortBindings"].get("8080/tcp")==[{"HostIp":"127.0.0.1","HostPort":"3300"}],"not loopback staging")
    check(not ({m["Source"] for m in stage["Mounts"]}&{m["Source"] for m in live["Mounts"]}),"shared live mount")
    check(stage["Config"]["Labels"]["org.opencontainers.image.revision"]=="9304f20f014b02bcf65931a44368effe68104811","wrong image")
    print("PASS staging guard",flush=True)
    dest="/tmp/tethys-stage-chat-"+uuid.uuid4().hex+".py"
    subprocess.run(["docker","cp",str(Path(__file__).resolve()),STAGE+":"+dest],check=True)
    try:
        rc=subprocess.call(["docker","exec","-it",STAGE,"python","-u",dest,"--inside"])
    finally:
        subprocess.run(["docker","exec",STAGE,"rm","-f",dest],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    sys.exit(rc)


def canonical(chat,mid,uid):
    p=Path("/app/backend/data/webui.db")
    with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True) as db:
        row=db.execute("SELECT output,done,error FROM chat_message WHERE id=? AND chat_id=? AND user_id=?",
                       (chat+"-"+mid,chat,uid)).fetchone()
    check(row and row[1] and row[2] in (None, "", "null"),"canonical assistant message missing, incomplete or errored")
    return json.loads(row[0] or "[]")


def result_dicts(x,depth=0):
    if depth>8:return
    if isinstance(x,str):
        try:yield from result_dicts(json.loads(x),depth+1)
        except (ValueError,TypeError):pass
    elif isinstance(x,list):
        for v in x:yield from result_dicts(v,depth+1)
    elif isinstance(x,dict):
        yield x
        for v in x.values():yield from result_dicts(v,depth+1)


def prove(output,profile):
    calls=[x for x in output if isinstance(x,dict) and x.get("type")=="function_call"]
    outputs=[x for x in output if isinstance(x,dict) and x.get("type")=="function_call_output"]
    for c in calls:
        name=c.get("name","")
        if not (name=="read_webpage" or name.endswith("_read_webpage")):continue
        try:args=json.loads(c["arguments"]) if isinstance(c["arguments"],str) else c["arguments"]
        except (ValueError,KeyError,TypeError):continue
        if not isinstance(args,dict) or args.get("profile","standard")!=profile or args.get("url","").rstrip("/")!="https://example.com":continue
        cid=c.get("call_id") or c.get("id")
        for r in outputs:
            if not cid or r.get("call_id")!=cid:continue
            for data in result_dicts(r):
                if data.get("profile")==profile and data.get("status") in ("ok","partial") and isinstance(data.get("markdown"),str) and data["markdown"].strip():
                    return True
    return False


async def chat_run(token,uid,profile,private_id,created):
    import socketio
    client=socketio.AsyncClient(reconnection=False,request_timeout=20)
    mid,umid=str(uuid.uuid4()),str(uuid.uuid4())
    done=asyncio.Event()
    packets=[]
    @client.on("events")
    async def event(packet):
        if not isinstance(packet,dict) or packet.get("message_id")!=mid:return
        packets.append(packet)
        item=packet.get("data") or {}
        if item.get("type")=="chat:message:error" or (item.get("type")=="chat:completion" and (item.get("data") or {}).get("done") is True):done.set()
    await client.connect(BASE,auth={"token":token},transports=["websocket"],socketio_path="ws/socket.io",wait_timeout=20)
    try:
        ack=await client.call("user-join",{"auth":{"token":token}},timeout=20)
        check(isinstance(ack,dict) and ack.get("id")==uid,"socket authentication not acknowledged")
        prompt=f"Use Tethys Search read_webpage to fetch https://example.com/ with profile {profile}. Actually call the tool once with this exact URL and profile, then briefly report the page title. Do not switch profile or use another tool."
        body={"model":MODEL,"stream":True,"session_id":client.get_sid("/"),"parent_id":None,"id":mid,
              "messages":[{"role":"user","content":prompt}],
              "user_message":{"role":"user","id":umid,"content":prompt,"parentId":None,"childrenIds":[mid],"timestamp":int(time.time())}}
        if private_id:
            await asyncio.to_thread(call,"/api/chat/completions",token,{**body,"tool_ids":[private_id]},expected=403)
            print("PASS actual private tool selection rejected",flush=True)
        started=time.monotonic()
        res=await asyncio.to_thread(call,"/api/chat/completions",token,body)
        chat=res.get("chat_id")
        if chat:created.append(chat)
        check(chat and res.get("run_ids"),"chat run not started")
        try:
            await asyncio.wait_for(done.wait(),timeout=300)
        except asyncio.TimeoutError:
            raise RuntimeError("no final browser transport event within 300s") from None
        deadline=time.monotonic()+30
        while time.monotonic()<deadline:
            runs=await asyncio.to_thread(call,"/api/v1/chats/"+chat+"/runs",token)
            if not runs.get("run_ids"):break
            await asyncio.sleep(.25)
        else:raise RuntimeError("chat run still active")
        output=canonical(chat,mid,uid)
        if not prove(output,profile):
            calls=[x for x in output if isinstance(x,dict) and x.get("type")=="function_call"]
            results=[x for x in output if isinstance(x,dict) and x.get("type")=="function_call_output"]
            allowed_names={"read_webpage","search_web","lookup","search_images","search_videos","read_pdf","reverse_image"}
            summaries=[]
            for c in calls:
                name=c.get("name","")
                matched=next((n for n in allowed_names if name==n or name.endswith("_"+n)),None) if isinstance(name,str) else None
                try:args=json.loads(c["arguments"]) if isinstance(c.get("arguments"),str) else c.get("arguments")
                except (ValueError,TypeError):args=None
                cid=c.get("call_id") or c.get("id")
                summaries.append({"allowed_function":matched or "other","arguments_object":isinstance(args,dict),
                    "profile_matches":isinstance(args,dict) and args.get("profile","standard")==profile,
                    "url_matches":isinstance(args,dict) and isinstance(args.get("url"),str) and args["url"].rstrip("/")=="https://example.com",
                    "matching_result":bool(cid and any(r.get("call_id")==cid for r in results))})
            print(json.dumps({"canonical_item_count":len(output),"function_call_count":len(calls),
                "function_output_count":len(results),"calls":summaries,
                "result_statuses":[{"status":d.get("status") if d.get("status") in ("ok","partial","unavailable","blocked","invalid_request","unsupported","rate_limited","ambiguous") else "other",
                    "profile_matches":d.get("profile")==profile,"has_markdown":bool(isinstance(d.get("markdown"),str) and d["markdown"].strip())}
                    for r in results for d in result_dicts(r) if "status" in d and isinstance(d.get("status"),str)]}),flush=True)
            raise RuntimeError("no correlated successful native fetch in canonical output for "+profile)
        saved=await asyncio.to_thread(call,"/api/v1/chats/"+chat,token)
        public=saved.get("chat",{}).get("history",{}).get("messages",{}).get(mid,{})
        check(public.get("content") and public.get("done") is not False,"public answer missing")
        hidden={"function_call","function_call_output","reasoning"}
        check(not any(d.get("type") in hidden for d in result_dicts(public.get("output",[]))),"hidden items in ordinary saved response")
        check(not any((p.get("data") or {}).get("type")=="response:completion" for p in packets),"privileged stream event leaked")
        print(f"PASS {profile}: real native fetch, public saved answer, run completed ({time.monotonic()-started:.1f}s)",flush=True)
    finally:
        await client.disconnect()


def inside():
    check(os.environ.get("TETHYS_COMMUNITY_SEARCH_NATIVE_ID")==TOOL and os.environ.get("TETHYS_COMMUNITY_SEARCH_NATIVE_SHA256")=="9db464a54fcd5407e206d1a21911936f7ccab0537fe1b8a1f08fe63213f2049b","wrong stage tool pin")
    check(call("/health").get("status") is True,"unhealthy staging")
    a=call("/api/v1/auths/signin",body={"email":input("Staging admin email: ").strip(),"password":getpass.getpass("Staging admin password: ")})
    check(a.get("role")=="admin","admin required")
    admin=a["token"]
    model=call("/api/v1/models/model?id="+quote(MODEL,safe=""),admin)
    check(isinstance(model.get("access_grants"),list),"cannot read original grants; refusing to replace")
    old=[{k:g[k] for k in ("principal_type","principal_id","permission")} for g in model["access_grants"]]
    tool=call("/api/v1/tools/id/"+TOOL,admin)
    check(isinstance(tool.get("access_grants"),list),"cannot read native tool grants")
    tool_old=[{k:g[k] for k in ("principal_type","principal_id","permission")} for g in tool["access_grants"]]
    check(tool.get("is_active",True),"native Search tool is inactive")
    names=[x.get("name") for x in tool.get("specs",[]) if isinstance(x,dict)]
    print(json.dumps({"stored_read_webpage_spec":"read_webpage" in names,
        "stored_spec_count":len(names),"model_function_calling":model.get("params",{}).get("function_calling","default")}),flush=True)
    check("read_webpage" in names,"stored native specs do not expose read_webpage")
    all_tools=call("/api/v1/tools/",admin)
    private_ids=[t["id"] for t in all_tools if t.get("id") and t["id"]!=TOOL]
    email="stage-native-"+secrets.token_hex(8)+"@example.test"
    password="Stage!42-"+secrets.token_urlsafe(24)
    uid=None
    changed=False
    tool_changed=False
    token=None
    created=[]
    try:
        u=call("/api/v1/auths/signup",body={"email":email,"password":password,"name":"Stage native fixture"})
        uid=u["id"]
        check(u.get("role")=="pending","fixture not pending")
        call("/api/v1/users/"+uid+"/update",admin,{"role":"user"})
        token=call("/api/v1/auths/signin",body={"email":email,"password":password})["token"]
        check(call("/api/models",token)["data"]==[],"ungranted model visible")
        changed=True
        call("/api/v1/models/model/access/update",admin,{"id":MODEL,"access_grants":old+[{"principal_type":"user","principal_id":uid,"permission":"read"}]})
        check([m["id"] for m in call("/api/models",token)["data"]]==[MODEL],"wrong user model visibility")
        visible={t["id"] for t in call("/api/v1/tools/",token)}
        check(visible<= {TOOL},"unapproved tool visible")
        print("Initial fixture native Search visibility:",TOOL in visible,flush=True)
        if TOOL not in visible:
            tool_changed=True
            call("/api/v1/tools/id/"+TOOL+"/access/update",admin,{"access_grants":tool_old+[{"principal_type":"user","principal_id":uid,"permission":"read"}]})
            visible={t["id"] for t in call("/api/v1/tools/",token)}
            print("NOTICE temporary native Search read grant added to fixture only",flush=True)
        check(visible=={TOOL},"ordinary user must discover exactly the allowed native Search tool")
        print("PASS model grant and positive/negative tool discovery",flush=True)
        denied=next((x for x in private_ids if x not in visible),None)
        if not denied:print("NOTICE no actual private tool ID enumerated; direct denial not tested",flush=True)
        for profile in ("standard","private","tor"):
            asyncio.run(chat_run(token,uid,profile,denied if profile=="standard" else None,created))
    finally:
        errors=[]
        if token:
            for chat in created:
                try:call("/api/v1/chats/"+chat,token,method="DELETE")
                except Exception:pass # user deletion below also cleans owned chats
        if tool_changed:
            try:call("/api/v1/tools/id/"+TOOL+"/access/update",admin,{"access_grants":tool_old})
            except Exception:errors.append("native tool grant restoration")
        if changed:
            try:call("/api/v1/models/model/access/update",admin,{"id":MODEL,"access_grants":old})
            except Exception:errors.append("model grant restoration")
        if uid:
            try:check(call("/api/v1/users/"+uid,admin,method="DELETE") is True,"user delete returned false")
            except Exception:errors.append("fixture account "+email)
        try:call("/api/v1/auths/signout",admin,{},method="POST")
        except Exception:pass
        check(not errors,"cleanup incomplete: "+", ".join(errors))
        print("PASS staging fixture removed and original grants restored",flush=True)
    print("ALL LIVE NATIVE CHAT SEARCH TESTS PASSED",flush=True)


if __name__=="__main__":
    try:
        if sys.argv[1:]==["--inside"]:inside()
        else:host()
    except Exception as exc:
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,file=sys.stderr)
        sys.exit(1)
