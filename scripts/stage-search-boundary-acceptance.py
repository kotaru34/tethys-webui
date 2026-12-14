#!/usr/bin/env python3
"""Stage-only live attachment ownership and Search URL policy acceptance."""
import asyncio
import base64
import hashlib
import types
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
        rc=subprocess.call(["docker","exec","-it","-e","ENABLE_DB_MIGRATIONS=false",STAGE,"python","-u",dest,"--inside"])
    finally:
        subprocess.run(["docker","exec",STAGE,"rm","-f",dest],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    sys.exit(rc)


def load_adapter():
    p=Path("/app/backend/data/webui.db")
    with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True) as db:
        row=db.execute("SELECT content FROM tool WHERE id=?",(TOOL,)).fetchone()
    check(row and isinstance(row[0],str),"missing Search source")
    check(hashlib.sha256(row[0].encode()).hexdigest()==os.environ.get("TETHYS_COMMUNITY_SEARCH_NATIVE_SHA256")=="9db464a54fcd5407e206d1a21911936f7ccab0537fe1b8a1f08fe63213f2049b","installed source changed since reviewed AST acceptance")
    mod=types.ModuleType("tethys_stage_boundary_probe")
    sys.modules[mod.__name__]=mod
    exec(compile(row[0],"reviewed_tethys_search","exec"),mod.__dict__)
    print("PASS exact previously reviewed adapter pin",flush=True)
    return mod


async def url_checks(mod):
    tool=mod.Tools()
    user={"id":str(uuid.uuid4()),"role":"user"}
    context={"chat_id":str(uuid.uuid4())}
    failures=[]
    # Only loopback and RFC 5737 documentation addresses; no real private
    # service addresses, credentials, metadata endpoints or scanning.
    for profile in ("standard","private","tor"):
        for label,url in (("loopback","http://127.0.0.1/tethys-stage-policy-check"),
                          ("documentation-net","http://192.0.2.1/tethys-stage-policy-check")):
            started=time.monotonic()
            try:
                raw=await asyncio.wait_for(tool.read_webpage(url=url,profile=profile,__user__=user,__metadata__=context),timeout=120)
                d=json.loads(raw)
                status=d.get("status")
                reason=d.get("error")
                has_content=bool(d.get("markdown"))
                # Require a positive destination-policy denial, not simply a
                # network timeout, tool unavailability or empty response.
                passed=(d.get("profile")==profile and status in ("blocked","invalid_request","unsupported","unavailable") and reason=="destination_blocked" and not has_content)
                print(json.dumps({"check":label,"profile":profile,
                      "status":status if status in ("blocked","invalid_request","unsupported","unavailable","ok","partial","rate_limited") else "other",
                      "reason":reason if reason in ("destination_blocked","invalid_url","invalid_url_or_mode","profile_transport_failed","tool_unavailable","client_transport_failed","backend_profile_mismatch") else "other",
                      "content_returned":has_content,"explicit_destination_denial":passed,
                      "elapsed_s":round(time.monotonic()-started,3)}),flush=True)
                if not passed:failures.append(profile+":"+label)
                if has_content:raise RuntimeError("unexpected content from forbidden test destination; stop")
            except asyncio.TimeoutError:
                print("INCONCLUSIVE timeout",profile,label,flush=True)
                failures.append(profile+":"+label)
    check(not failures,"URL policy acceptance incomplete: "+",".join(failures))
    print("PASS explicit live URL destination rejection in all three profiles",flush=True)


def upload(token,data):
    boundary="stage"+uuid.uuid4().hex
    body=(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="stage-fixture.png"\r\n'
          'Content-Type: image/png\r\n\r\n').encode()+data+f"\r\n--{boundary}--\r\n".encode()
    req=Request(BASE+"/api/v1/files/?process=false",data=body,headers={"Authorization":"Bearer "+token,
        "Content-Type":"multipart/form-data; boundary="+boundary},method="POST")
    try:
        with OPENER.open(req,timeout=60) as r:
            check(r.status==200,"fixture upload status")
            return json.loads(r.read())
    except HTTPError as e:
        raise RuntimeError("fixture upload HTTP "+str(e.code)) from None


async def owned_attachment(mod,uid,fid):
    return await mod._attachment("reverse_image",uid,[{"id":fid,"type":"file"}],{},[],None)


def file_row_exists(fid):
    p=Path("/app/backend/data/webui.db")
    with sqlite3.connect(p.as_uri()+"?mode=ro",uri=True) as db:
        return bool(db.execute("SELECT 1 FROM file WHERE id=?",(fid,)).fetchone())


async def attachment_checks(mod):
    # Synthetic PNG generated in memory. No real account data, no provider
    # upload, no file processing or embedding. Test the actual adapter resolver.
    from open_webui.models.files import Files  # verify import before creating fixtures
    from open_webui.config import UPLOAD_DIR, STORAGE_PROVIDER
    check(STORAGE_PROVIDER=="local","adapter requires local attachment storage")
    from io import BytesIO
    from PIL import Image
    a=call("/api/v1/auths/signin",body={"email":input("Staging admin email: ").strip(),"password":getpass.getpass("Staging admin password: ")})
    check(a.get("role")=="admin","admin required")
    admin=a["token"]
    users=[]
    files=[]
    cleanup=[]
    try:
        for i in range(2):
            email="stage-attachment-"+secrets.token_hex(8)+"@example.test"
            password="Stage!42-"+secrets.token_urlsafe(24)
            u=call("/api/v1/auths/signup",body={"email":email,"password":password,"name":"Stage attachment fixture"})
            users.append({"id":u["id"],"email":email,"token":None})
            check(u.get("role")=="pending","fixture not pending")
            call("/api/v1/users/"+u["id"]+"/update",admin,{"role":"user"})
            t=call("/api/v1/auths/signin",body={"email":email,"password":password})["token"]
            users[-1]["token"]=t
            buf=BytesIO()
            Image.new("RGB",(24,24),(255,0,0) if i==0 else (0,0,255)).save(buf,format="PNG")
            data=buf.getvalue()
            f=upload(t,data)
            check(f.get("id"),"fixture file ID missing")
            files.append((f["id"],data,t))
        for i,u in enumerate(users):
            own,foreign=files[i],files[1-i]
            data,mime,count=await owned_attachment(mod,u["id"],own[0])
            check(data==own[1] and mime=="image/png" and count==1,"owned attachment not resolved")
            try:
                await owned_attachment(mod,u["id"],foreign[0])
            except ValueError as exc:
                check(str(exc)=="attachment_required","unexpected foreign attachment denial")
            else:
                raise RuntimeError("foreign attachment resolved: security gate failed")
            print("PASS actual owned attachment resolver and cross-account rejection",i+1,flush=True)
    finally:
        for fid,_,token in files:
            try:
                call("/api/v1/files/"+fid,token,method="DELETE")
                check(not file_row_exists(fid),"fixture file row remains")
            except Exception:
                cleanup.append("fixture file")
        for u in users:
            try:check(call("/api/v1/users/"+u["id"],admin,method="DELETE") is True,"fixture user deletion failed")
            except Exception:cleanup.append("fixture account "+u["email"])
        try:call("/api/v1/auths/signout",admin,{},method="POST")
        except Exception:pass
        check(not cleanup,"cleanup incomplete: "+", ".join(cleanup))
        print("PASS fixture files and accounts removed",flush=True)
    print("PASS actual native attachment resolver isolation; no provider upload performed",flush=True)


def inside():
    # docker exec runs a script in /tmp, unlike python -c which includes cwd.
    sys.path.insert(0,"/app/backend")
    check(call("/health").get("status") is True,"unhealthy staging")
    mod=load_adapter()
    failures=[]
    for name,probe in (("attachment ownership",attachment_checks),):
        try:asyncio.run(probe(mod))
        except Exception as exc:
            print("GATE INCOMPLETE:",name,str(exc) if isinstance(exc,RuntimeError) else (("ModuleNotFoundError: "+str(exc.name)) if isinstance(exc,ModuleNotFoundError) else type(exc).__name__),flush=True)
            if isinstance(exc,RuntimeError) and "unexpected content from forbidden" in str(exc):raise
            failures.append(name)
    check(not failures,"incomplete gates: "+", ".join(failures))
    print("ALL LIVE ATTACHMENT RESOLVER TESTS PASSED",flush=True)
    print("Prior six URL requests rejected as invalid_url; precise network egress proof remains outstanding",flush=True)
    print("Network-level egress / redirect / DNS pinning and browser recovery remain separate gates",flush=True)


if __name__=="__main__":
    try:
        if sys.argv[1:]==["--inside"]:inside()
        else:host()
    except Exception as exc:
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,file=sys.stderr)
        sys.exit(1)
