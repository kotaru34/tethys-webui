#!/usr/bin/env python3
"""Stage-only live cancellation and saved-chat reconnect acceptance."""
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


async def connect(token, uid):
    import socketio
    client=socketio.AsyncClient(reconnection=False,request_timeout=20)
    await client.connect(BASE,auth={"token":token},transports=["websocket"],socketio_path="ws/socket.io",wait_timeout=20)
    ack=await client.call("user-join",{"auth":{"token":token}},timeout=20)
    check(isinstance(ack,dict) and ack.get("id")==uid,"socket authentication not acknowledged")
    return client


def saved_message(token,chat,mid):
    saved=call("/api/v1/chats/"+chat,token)
    return saved.get("chat",{}).get("history",{}).get("messages",{}).get(mid,{})


def inspect_projection(message):
    hidden={"function_call","function_call_output","reasoning"}
    def walk(v):
        if isinstance(v,dict):
            check(v.get("type") not in hidden,"hidden canonical item in client projection")
            for x in v.values():walk(x)
        elif isinstance(v,list):
            for x in v:walk(x)
    walk(message.get("output",[]))


async def wait_idle(token,chat,timeout):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        runs=await asyncio.to_thread(call,"/api/v1/chats/"+chat+"/runs",token)
        if not runs.get("run_ids"):return
        await asyncio.sleep(.5)
    raise RuntimeError("chat runs still active after bounded wait")


async def launch(client,token,prompt,created):
    mid,umid=str(uuid.uuid4()),str(uuid.uuid4())
    body={"model":MODEL,"stream":True,"session_id":client.get_sid("/"),"parent_id":None,"id":mid,
          "messages":[{"role":"user","content":prompt}],
          "user_message":{"role":"user","id":umid,"content":prompt,"parentId":None,
                          "childrenIds":[mid],"timestamp":int(time.time())}}
    r=await asyncio.to_thread(call,"/api/chat/completions",token,body)
    chat=r.get("chat_id")
    if chat:created.append(chat)
    check(chat and r.get("run_ids"),"chat run did not start")
    return chat,mid


async def recovery(token,uid,created):
    first=await connect(token,uid)
    try:
        chat,mid=await launch(first,token,"Write a concise paragraph about why IPv6 exists. Do not use any tools.",created)
        running=await asyncio.to_thread(call,"/api/v1/chats/"+chat+"/runs",token)
        check(bool(running.get("run_ids")),"generation completed before disconnect; recovery not observed")
        print("PASS generation active before simulated client disconnect",flush=True)
    finally:
        await first.disconnect()
    await asyncio.sleep(1)
    second=await connect(token,uid)
    try:
        # This is saved-chat GET + reconnect, not the admin-only temporary
        # chat resume route. Verify actual retained answer after disconnect.
        await wait_idle(token,chat,180)
        m=await asyncio.to_thread(saved_message,token,chat,mid)
        check(m.get("done") is True and bool(m.get("content")) and not m.get("error"),"saved answer did not recover")
        inspect_projection(m)
        print("PASS saved chat recovered after WebSocket disconnect/reconnect",flush=True)
    finally:
        await second.disconnect()


async def cancellation(token,uid,created):
    client=await connect(token,uid)
    try:
        chat,mid=await launch(client,token,"Write a detailed numbered explanation of IPv6 addressing, routing, neighbor discovery and transition mechanisms. Do not use tools.",created)
        runs=await asyncio.to_thread(call,"/api/v1/chats/"+chat+"/runs",token)
        check(bool(runs.get("run_ids")),"generation completed before cancellation; cancellation not observed")
        response=await asyncio.to_thread(call,"/api/v1/chats/"+chat+"/runs/cancel",token,{})
        check(response.get("status") is True and not str(response.get("message","")).startswith("No runs found"),"active cancellation not acknowledged")
        await wait_idle(token,chat,30)
        m=await asyncio.to_thread(saved_message,token,chat,mid)
        check(m and m.get("done") is True,"cancelled message not marked done")
        inspect_projection(m)
        print("PASS ordinary user cancels own active generation; no active runs remain",flush=True)
    finally:
        await client.disconnect()


def inside():
    check(call("/health").get("status") is True,"unhealthy staging")
    a=call("/api/v1/auths/signin",body={"email":input("Staging admin email: ").strip(),"password":getpass.getpass("Staging admin password: ")})
    check(a.get("role")=="admin","admin required")
    admin=a["token"]
    model=call("/api/v1/models/model?id="+quote(MODEL,safe=""),admin)
    check(isinstance(model.get("access_grants"),list),"cannot read original grants")
    old=[{k:g[k] for k in ("principal_type","principal_id","permission")} for g in model["access_grants"]]
    uid=None;token=None;changed=False;created=[]
    email="stage-recovery-"+secrets.token_hex(8)+"@example.test"
    password="Stage!42-"+secrets.token_urlsafe(24)
    try:
        u=call("/api/v1/auths/signup",body={"email":email,"password":password,"name":"Stage recovery fixture"})
        uid=u["id"]
        check(u.get("role")=="pending","fixture not pending")
        call("/api/v1/users/"+uid+"/update",admin,{"role":"user"})
        token=call("/api/v1/auths/signin",body={"email":email,"password":password})["token"]
        changed=True
        call("/api/v1/models/model/access/update",admin,{"id":MODEL,"access_grants":old+[{"principal_type":"user","principal_id":uid,"permission":"read"}]})
        check([m["id"] for m in call("/api/models",token)["data"]]==[MODEL],"wrong user model visibility")
        asyncio.run(recovery(token,uid,created))
        asyncio.run(cancellation(token,uid,created))
    finally:
        errors=[]
        if token:
            for chat in created:
                try:
                    if call("/api/v1/chats/"+chat+"/runs",token).get("run_ids"):
                        call("/api/v1/chats/"+chat+"/runs/cancel",token,{})
                    call("/api/v1/chats/"+chat,token,method="DELETE")
                except Exception:pass
        if changed:
            try:call("/api/v1/models/model/access/update",admin,{"id":MODEL,"access_grants":old})
            except Exception:errors.append("model grant restoration")
        if uid:
            try:check(call("/api/v1/users/"+uid,admin,method="DELETE") is True,"fixture user deletion failed")
            except Exception:errors.append("fixture account "+email)
        try:call("/api/v1/auths/signout",admin,{},method="POST")
        except Exception:pass
        check(not errors,"cleanup incomplete: "+", ".join(errors))
        print("PASS fixture removed and original grants restored",flush=True)
    print("ALL LIVE SAVED-CHAT RECOVERY AND CANCELLATION TESTS PASSED",flush=True)


if __name__=="__main__":
    try:
        if sys.argv[1:]==["--inside"]:inside()
        else:host()
    except Exception as exc:
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,file=sys.stderr)
        sys.exit(1)
