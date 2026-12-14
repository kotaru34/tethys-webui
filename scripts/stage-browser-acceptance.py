#!/usr/bin/env python3
"""Actual Chromium UI acceptance against loopback-only staging. No production writes."""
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
import termios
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


# Official documented version pairs. Pull before creating any fixture.
BROWSER_VERSIONS=("1.65.3","1.66.0")
def prepare_browser():
    for version in BROWSER_VERSIONS:
        base="mcr.microsoft.com/playwright/python:v"+version+"-noble"
        print("Checking official browser image:",base,flush=True)
        if subprocess.run(["docker","image","inspect",base],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode:
            if subprocess.call(["docker","pull",base]):continue
        tag="tethys-stage-browser:pw-"+version
        dockerfile="FROM "+base+"\nRUN python -m pip install --disable-pip-version-check --no-cache-dir playwright=="+version+"\n"
        cached=subprocess.run(["docker","image","inspect",tag],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0
        if not cached:
            if subprocess.run(["docker","build","-t",tag,"-"],input=dockerfile,text=True).returncode:continue
        else:
            print("PASS reusing existing browser test image",flush=True)
        if subprocess.call(["docker","run","--rm","--network","none",tag,"python","-c","import importlib.metadata as m; assert m.version('playwright')=="+repr(version)]):continue
        if subprocess.call(["docker","run","--rm","--network","none","--shm-size=512m","--memory=2g","--cpus=2","--cap-drop=ALL","--security-opt=no-new-privileges",tag,"python","-c","from playwright.sync_api import sync_playwright; p=sync_playwright().start(); b=p.chromium.launch(headless=True); b.close(); p.stop()"]):continue
        print("PASS browser dependency and offline Chromium launch",version,flush=True)
        return tag
    raise RuntimeError("no documented browser version pair could be prepared; no fixture created")

def host():
    stage,live=inspect(STAGE),inspect("open-webui")
    check(stage["Id"]!=live["Id"] and stage["State"]["Running"] and live["State"]["Running"],"stage/live guard")
    check(stage["HostConfig"]["PortBindings"].get("8080/tcp")==[{"HostIp":"127.0.0.1","HostPort":"3300"}],"not loopback staging")
    check(not ({m["Source"] for m in stage["Mounts"]}&{m["Source"] for m in live["Mounts"]}),"shared live mount")
    check(stage["Config"]["Labels"]["org.opencontainers.image.revision"]=="9304f20f014b02bcf65931a44368effe68104811","wrong image")
    print("PASS staging guard",flush=True)
    print("NOTICE: disposable Chromium container; downloads browser image and pinned Python client if needed; no host packages installed",flush=True)
    tag=prepare_browser()
    p=subprocess.run(["docker","run","--rm","-it","--network","container:"+STAGE,
                      "--shm-size=512m","--memory=2g","--cpus=2",
                      "--cap-drop=ALL","--security-opt=no-new-privileges",
                      "--mount","type=bind,src="+str(Path(__file__).resolve())+",dst=/probe.py,readonly",
                      tag,"python","-u","/probe.py","--inside"])
    sys.exit(p.returncode)

def browser_test(email,password,token,created):
    from playwright.sync_api import sync_playwright,expect
    marker="TETHYS_UI_"+secrets.token_hex(5).upper()
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        try:
            context=browser.new_context(locale="en-US",viewport={"width":1280,"height":900})
            context.route("**/*",lambda route:route.continue_() if route.request.url.startswith(BASE+"/") else route.abort())
            frames=[]
            page=context.new_page()
            page.on("websocket",lambda ws:ws.on("framereceived",lambda payload:frames.append(str(payload))))
            page.goto(BASE+"/auth",wait_until="domcontentloaded")
            page.locator("#email").fill(email)
            page.locator("#password").fill(password)
            page.locator('button[type="submit"]').click()
            controls=page.get_by_role("button",name="Model controls",exact=True)
            expect(controls).to_be_visible(timeout=60000)
            controls.click()
            slider=page.get_by_role("slider",name="Thinking")
            expect(slider).to_be_visible()
            expect(slider).to_have_attribute("max","3")
            slider.focus()
            slider.press("End")
            expect(slider).to_have_attribute("aria-valuetext","XHigh")
            slider.press("Home")
            page.keyboard.press("Escape")
            print("PASS actual Chromium login and four-position Thinking slider",flush=True)
            editor=page.locator('[contenteditable="true"][role="textbox"]').first
            expect(editor).to_be_visible(timeout=60000)
            deadline=time.monotonic()+30
            while not any(frame.startswith("40") for frame in frames) and time.monotonic()<deadline:
                page.wait_for_timeout(100)
            check(any(frame.startswith("40") for frame in frames),"browser socket handshake missing")
            editor.fill("Reply with exactly this one text token, without explanations or tools: "+marker)
            with page.expect_response(lambda r:r.request.method=="POST" and r.url.endswith("/api/chat/completions"),timeout=30000) as response:
                page.get_by_role("button",name="Send message",exact=True).click()
            res=response.value
            check(res.ok,"browser completion HTTP "+str(res.status))
            payload=res.json()
            chat=payload.get("chat_id")
            if chat:created.append(chat)
            check(chat and payload.get("run_ids"),"browser chat run missing")
            deadline=time.monotonic()+180
            while time.monotonic()<deadline:
                if not call("/api/v1/chats/"+chat+"/runs",token).get("run_ids"):break
                page.wait_for_timeout(250)
            else:raise RuntimeError("browser chat run did not finish")
            saved=call("/api/v1/chats/"+chat,token)
            messages=saved.get("chat",{}).get("history",{}).get("messages",{})
            replies=[m for m in messages.values() if m.get("role")=="assistant" and m.get("done") is True]
            check(any(marker in str(m.get("content","")) for m in replies),"model did not return expected synthetic marker")
            check(not any(item.get("type") in ("reasoning","function_call","function_call_output")
                          for m in replies for item in (m.get("output") or []) if isinstance(item,dict)),"hidden saved output")
            reply=next(m for m in replies if marker in str(m.get("content","")))
            check(isinstance(reply.get("id"),str),"assistant message ID missing")
            rendered=page.locator("[id="+json.dumps("message-"+reply["id"])+"]").get_by_text(marker,exact=True).first
            expect(rendered).to_be_visible(timeout=30000)
            for frame in frames:
                if not frame.startswith("42"):continue
                try:data=json.loads(frame[2:])
                except ValueError:continue
                if isinstance(data,list) and len(data)>1 and data[0]=="events" and isinstance(data[1],dict):
                    check((data[1].get("data") or {}).get("type")!="response:completion","privileged response stream event")
            print("PASS actual browser send, final reply and projected stream",flush=True)
            page.reload(wait_until="domcontentloaded")
            expect(rendered).to_be_visible(timeout=60000)
            print("PASS actual Chromium reload and saved answer rendering",flush=True)
        finally:browser.close()

def inside():
    check(call("/health").get("status") is True,"unhealthy staging")
    for attempt in range(3):
        if sys.stdin.isatty():
            termios.tcflush(sys.stdin.fileno(),termios.TCIFLUSH)
        email=input("Staging admin email: ").strip()
        if not email or "@" not in email or any(ord(c)<32 or ord(c)==127 for c in email):
            print("Invalid email input; enter it again without terminal control characters.",flush=True)
            continue
        password=getpass.getpass("Staging admin password: ")
        if not password or any(ord(c)<32 or ord(c)==127 for c in password):
            print("Invalid password input (empty or terminal control characters); enter it again.",flush=True)
            continue
        try:
            a=call("/api/v1/auths/signin",body={"email":email,"password":password})
        except RuntimeError as exc:
            if str(exc) not in ("POST /api/v1/auths/signin: HTTP 400, expected 200","POST /api/v1/auths/signin: HTTP 401, expected 200"):raise
            print("Staging rejected the login; re-enter the existing admin credentials.",flush=True)
            continue
        finally:
            del password
        break
    else:raise RuntimeError("staging admin login incomplete; no fixture created")
    print("PASS staging admin authentication",flush=True)
    check(a.get("role")=="admin","admin required")
    admin=a["token"]
    model=call("/api/v1/models/model?id="+quote(MODEL,safe=""),admin)
    check(isinstance(model.get("access_grants"),list),"cannot read original grants")
    old=[{k:g[k] for k in ("principal_type","principal_id","permission")} for g in model["access_grants"]]
    uid=None;token=None;changed=False;created=[]
    email="stage-browser-"+secrets.token_hex(8)+"@example.test"
    password="Stage!42-"+secrets.token_urlsafe(24)
    try:
        u=call("/api/v1/auths/signup",body={"email":email,"password":password,"name":"Stage browser fixture"})
        uid=u["id"]
        check(u.get("role")=="pending","fixture not pending")
        call("/api/v1/users/"+uid+"/update",admin,{"role":"user"})
        token=call("/api/v1/auths/signin",body={"email":email,"password":password})["token"]
        changed=True
        call("/api/v1/models/model/access/update",admin,{"id":MODEL,"access_grants":old+[{"principal_type":"user","principal_id":uid,"permission":"read"}]})
        check([m["id"] for m in call("/api/models",token)["data"]]==[MODEL],"wrong user model visibility")
        browser_test(email,password,token,created)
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
    print("ALL LIVE CHROMIUM UI TESTS PASSED",flush=True)

if __name__=="__main__":
    try:
        if sys.argv[1:]==["--inside"]:inside()
        else:host()
    except Exception as exc:
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,file=sys.stderr)
        sys.exit(1)
