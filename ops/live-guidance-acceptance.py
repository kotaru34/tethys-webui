#!/usr/bin/env python3
"""Stage-only live NInfer acceptance. Never starts/stops a service or writes production.
Host side captures NInfer JSONL or journald metrics; stage side uses the authenticated browser API.
"""
import argparse
import asyncio
import getpass
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import uuid

STAGE = "open-webui-stage"
IMAGE = "sha256:fed8a6622103076f419c038a6c98fe1bb4cf5cbc765054e17aa6b3458768fd6e"

def require(ok, message):
    if not ok:
        raise RuntimeError(message)

def command(*args):
    return subprocess.check_output(args, text=True).strip()

def now():
    return time.time_ns() // 1_000_000

def write_report(path, report):
    Path(path).write_text(json.dumps(report, indent=2))

def inspect(name):
    return json.loads(command("docker", "inspect", name))[0]

def find_log(explicit):
    if explicit:
        return Path(explicit).resolve(strict=True)
    pid = int(command("systemctl", "show", "ninfer.service", "-p", "MainPID", "--value"))
    require(pid > 0, "NInfer service PID missing")
    candidates = set()
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            target = fd.resolve(strict=True)
            if not target.is_file() or target.stat().st_size == 0:
                continue
            with target.open("rb") as f:
                # The log has a server_start record at its beginning or
                # request records at the end; never scan model weights.
                first = f.read(4096)
            if b'"server_instance_id"' in first and b'"event"' in first and b'"schema_version"' in first:
                candidates.add(target)
        except (OSError, ValueError):
            continue
    require(len(candidates) == 1, "Cannot uniquely identify active request JSONL. Supply --log PATH; no inference sent.")
    return candidates.pop()

# Pretty operational logging in the deployed NInfer 0.25 lineage.
DONE_RE = re.compile(
    r"\breq#(?P<id>\d+)\s+done\s*\|\s*(?P<protocol>[^|]+?)\s*\|\s*"
    r"(?P<finish>[^|]+?)\s*\|\s*prompt\s+(?P<prompt>[\d,]+)\s*\|\s*"
    r"output\s+(?P<output>[\d,]+)\s*\|\s*cache\s+(?P<cache>[\d,]+)"
    r"\s*\((?P<pct>[\d.]+)%(?:,\s*(?P<reuse>[^)]+))?\)"
)


def parse_journal_done(row):
    m = DONE_RE.search(row.get("MESSAGE", "") if isinstance(row.get("MESSAGE"), str) else "")
    if not m:
        return None
    d = m.groupdict()
    integer = lambda key: int(d[key].replace(",", ""))
    prompt, cached = integer("prompt"), integer("cache")
    if not 0 <= cached <= prompt:
        return None
    tc = re.fullmatch(r"tool calls\s+(\d+)", d["finish"])
    return {
        "timestamp_ms": int(row["__REALTIME_TIMESTAMP"]) // 1000,
        "request_id": integer("id"),
        "protocol": d["protocol"],
        "finish_reason": d["finish"],
        "prompt_tokens": prompt,
        "completion_tokens": integer("output"),
        "prefix_cache_hit_tokens": cached,
        "cache_percent": float(d["pct"]),
        "prefix_reuse_path": d["reuse"],
        "uncached_prompt_tokens": prompt - cached,
        "tool_call_count": int(tc.group(1)) if tc else 0,
    }


def journal_cursor(unit):
    rows = command("journalctl", "-u", unit, "-n", "1", "--no-pager", "-o", "json").splitlines()
    require(bool(rows), "No NInfer journal records; no inference sent.")
    return json.loads(rows[-1])["__CURSOR"]


def journal_metrics(unit, cursor, turns):
    result = []
    data = command("journalctl", "-u", unit, "--after-cursor", cursor, "--no-pager", "-o", "json")
    for line in data.splitlines():
        try:
            row = json.loads(line)
            metric = parse_journal_done(row)
        except (ValueError, KeyError, TypeError):
            continue
        if metric is None:
            continue
        ts = metric.pop("timestamp_ms")
        matching = [t for t in turns if t["start_ms"] <= ts <= t.get("end_ms", now())]
        result.append({"step": matching[0]["step"] if len(matching) == 1 else "unattributed",
                       "journal_timestamp_ms": ts, **metric})
    return result


async def stage_run(report_path):
    import aiohttp
    import socketio
    report = {"turns": [], "status": "incomplete"}
    write_report(report_path, report)
    model = os.environ.get("TETHYS_COMMUNITY_MODEL_ID")
    require(model, "stage model ID missing")
    base = "http://127.0.0.1:8080"
    email = input("Staging admin email: ").strip()
    password = getpass.getpass("Staging admin password: ")
    timeout = aiohttp.ClientTimeout(total=60)
    async with aiohttp.ClientSession(timeout=timeout) as http:
        async def api(method, route, body=None, token=None):
            async with http.request(method, base + route, json=body,
                                    headers={"Authorization":"Bearer "+token} if token else {}) as r:
                require(r.status == 200, f"{route}: HTTP {r.status}")
                return await r.json()
        auth = await api("POST", "/api/v1/auths/signin", {"email":email,"password":password})
        del password
        require(auth.get("role") == "admin", "requires staging admin")
        token = auth["token"]
        identity = await api("GET", "/api/v1/auths/", token=token)
        client = socketio.AsyncClient(reconnection=False, request_timeout=15)
        pending = {}
        @client.on("events")
        async def event(packet):
            if not isinstance(packet, dict):
                return
            item = pending.get(packet.get("message_id"))
            if item is None:
                return
            d = packet.get("data") or {}
            if d.get("type") == "chat:message:error":
                item["error"] = True
                item["done"].set()
            elif d.get("type") == "chat:completion" and (d.get("data") or {}).get("done") is True:
                item["done"].set()
        try:
            await client.connect(base, auth={"token":token}, transports=["websocket"],
                                 socketio_path="ws/socket.io", wait_timeout=20)
            ack = await client.call("user-join", {"auth":{"token":token}}, timeout=20)
            require(isinstance(ack,dict) and ack.get("id")==identity["id"], "socket authentication not acknowledged")
            chat_id = parent_id = None
            nonce = uuid.uuid4().hex[:12]
            # Deliberately sizable generated suffix so loss of the first hint
            # would be observable, without allocating a huge 512k context.
            cases = [
                ("seed", "fast", "standard", True,
                 "Synthetic test "+nonce+". Do not use any tools. Write exactly 40 numbered lines, each with a distinct 12-word sentence about fictional network infrastructure. No introduction or conclusion."),
                ("tool", "fast", "standard", False,
                 "For this synthetic acceptance test use the actual get_current_timestamp tool, not an estimate. If deferred, obtain its exact schema via get_tool_schemas, then call it. Do not use any other tool or memory. After obtaining the result, report the timestamp and briefly explain UTC."),
                ("same-mode", "fast", "standard", False,
                 "Do not call tools. In one sentence summarize the last task."),
                ("switch", "medium", "critical", True,
                 "Do not call tools. Evaluate the claim that a faster CPU always improves network throughput. Answer in at most three sentences."),
                ("disable", "instant", "standard", True,
                 "No tools. What is 2+3? Answer with only the number."),
                ("high", "xhigh", "research", True,
                 "Simple synthetic arithmetic only; do not call tools. What is 7+8? Answer with only the number."),
            ]
            for name, thinking, task, expected_event, prompt in cases:
                mid, uid = str(uuid.uuid4()), str(uuid.uuid4())
                item = {"done":asyncio.Event(),"error":False}
                pending[mid] = item
                body = {"model":model,"stream":True,"session_id":client.get_sid("/"),"parent_id":parent_id,"id":mid,
                        "messages":[{"role":"user","content":prompt}],
                        "user_message":{"role":"user","id":uid,"content":prompt,"parentId":parent_id,
                                        "childrenIds":[mid],"timestamp":int(time.time())},
                        "features":{"memory":False,"web_search":False,"image_generation":False},
                        "background_tasks":{},
                        "params":{"model_controls":{model:{"thinking":thinking,"task_mode":task}}}}
                if chat_id:
                    body["chat_id"]=chat_id
                rec={"step":name,"thinking":thinking,"task":task,"start_ms":now(),"reply_id":mid}
                report["turns"].append(rec)
                write_report(report_path,report)
                print("START",name,thinking,task,flush=True)
                result=await api("POST","/api/chat/completions",body,token)
                require(result.get("run_ids"),"chat run not started")
                chat_id=result["chat_id"]
                report["chat_id"]=chat_id
                await asyncio.wait_for(item["done"].wait(),timeout=720 if name=="high" else 360)
                require(not item["error"],"stage reported chat error")
                for _ in range(120):
                    runs=await api("GET","/api/v1/chats/"+chat_id+"/runs",token=token)
                    if not runs.get("run_ids"):
                        break
                    await asyncio.sleep(.5)
                else:
                    raise RuntimeError("chat run still active")
                saved=await api("GET","/api/v1/chats/"+chat_id,token=token)
                reply=saved["chat"]["history"]["messages"][mid]
                content=reply.get("content")
                output=reply.get("output") or []
                rec["answer_present"]=bool(content)
                rec["function_calls"]=[v.get("name") for v in output if isinstance(v,dict) and v.get("type")=="function_call"]
                rec["usage"]={k:v for k,v in (reply.get("usage") or {}).items() if k in ("prompt_tokens","completion_tokens","input_tokens","output_tokens","total_tokens")}
                rec["end_ms"]=now()
                with sqlite3.connect("file:/app/backend/data/webui.db?mode=ro",uri=True) as db:
                    row=db.execute("SELECT state FROM tethys_control_guidance WHERE reply_key=?", (chat_id+"-"+mid,)).fetchone()
                require(row is not None, "guidance journal row missing")
                state=json.loads(row[0])
                hint=state.get("event")
                rec["event_present"]=hint is not None
                rec["event_sha256"]=hashlib.sha256(hint.encode()).hexdigest() if hint is not None else None
                rec["selection"]=[{"control":x["control"],"option":x["option"]} for x in state["selection"]["policy"]]
                write_report(report_path, report)
                require(rec["event_present"]==expected_event,"unexpected new/absent developer event")
                require(rec["answer_present"],"empty assistant answer")
                print("PASS journal",name,"event",rec["event_present"],"calls",rec["function_calls"],flush=True)
                parent_id=mid
                pending.pop(mid,None)
            report["status"]="stage-turns-pass"
            write_report(report_path,report)
        finally:
            if client.connected:
                await client.disconnect()

def host_run(args):
    require(os.geteuid()==0,"run with sudo for read-only access to NInfer request log")
    stage=inspect(STAGE)
    live=inspect("open-webui")
    require(stage["State"]["Running"] and live["State"]["Running"] and stage["Image"]==IMAGE,
            "unexpected staging image or production health")
    require(stage["HostConfig"]["PortBindings"].get("8080/tcp")==[{"HostIp":"127.0.0.1","HostPort":"3300"}],
            "unexpected staging port binding")
    if args.journal:
        cursor=journal_cursor(args.unit)
        log=None
        print("Metrics source: journald, unit:",args.unit,flush=True)
    else:
        log=find_log(args.log)
        print("Request log:",log,flush=True)
    print("Avoid using other chats during this test; production remains running.",flush=True)
    nonce=uuid.uuid4().hex
    script="/tmp/tethys-live-"+nonce+".py"
    report_path="/tmp/tethys-live-"+nonce+".json"
    command("docker","cp",str(Path(__file__).resolve()),STAGE+":"+script)
    records=[]
    invocation=["docker","exec","-it",STAGE,"python",script,"--inside",report_path]
    if args.journal:
        result=subprocess.run(invocation)
    else:
        with log.open("rb") as f:
            f.seek(0,2)
            offset=f.tell()
            result=subprocess.run(invocation)
            f.seek(offset)
            for line in f:
                try: rec=json.loads(line)
                except ValueError: continue
                if rec.get("event") in ("request_start","request_done","request_error","request_rejected"):
                    records.append(rec)
    report=json.loads(command("docker","exec",STAGE,"cat",report_path))
    report["live_metrics"]=[]
    for turn in report["turns"]:
        start,end=turn["start_ms"],turn.get("end_ms",now())
        started={(r.get("server_instance_id"),r.get("request",{}).get("request_id"))
                 for r in records if r["event"]=="request_start" and start<=r.get("timestamp_unix_ms",0)<=end}
        for r in records:
            req=r.get("request",{})
            key=(r.get("server_instance_id"),req.get("request_id"))
            if r["event"]=="request_done" and key in started:
                fields=r.get("result",{})
                report["live_metrics"].append({"step":turn["step"],"request_id":req.get("request_id"),
                    **{k:req.get(k) for k in ("model","protocol","message_count","tool_count","has_tool_history","enable_thinking","requested_reasoning_effort","requested_output_tokens")},
                    **{k:fields.get(k) for k in ("prompt_tokens","completion_tokens","prefix_cache_hit_tokens","computed_prefill_tokens","prefix_reuse_path","thinking_budget","effective_thinking_budget","model_thinking_tokens","tool_call_count","finish_reason")}})
            elif r["event"] in ("request_rejected","request_error") and start<=r.get("timestamp_unix_ms",0)<=end:
                report["live_metrics"].append({"step":turn["step"],"event":r["event"],"request_id":req.get("request_id")})
    if args.journal:
        report["live_metrics"]=journal_metrics(args.unit,cursor,report["turns"])
        report["metrics_source"]="journald"
        report["metrics_limitations"]=[
            "Matched by terminal timestamp, not end-to-end request ID; other traffic can contaminate.",
            "Uncached prompt tokens = prompt_tokens - prefix_cache_hit_tokens; not measured computed_prefill_tokens or replay work.",
            "Pretty logs do not establish exact thinking token counts or budgets."
        ]
        report["turns_without_metrics"]=[t["step"] for t in report["turns"]
            if not any(m["step"]==t["step"] for m in report["live_metrics"])]
    report["production_unchanged"]=inspect("open-webui")["Id"]==live["Id"] and inspect("open-webui")["State"]["Running"]
    print(json.dumps(report,indent=2),flush=True)
    command("docker","exec",STAGE,"rm","-f",script,report_path)
    require(result.returncode==0 and report["status"]=="stage-turns-pass","stage turn failed")
    require(report["production_unchanged"],"production identity changed")
    require(bool(report["live_metrics"]),"no matched request metrics; cannot evaluate cache")
    if args.journal:
        require(not report["turns_without_metrics"],"missing journal metrics for one or more turns")
        require(not any(m["step"]=="unattributed" for m in report["live_metrics"]),"unattributed journal traffic; review before interpreting")
    # Tool execution and cache reuse require inspection of actual records, not
    # a blanket PASS inferred from HTTP success. Time windows are not request IDs.
    print("LIVE PROBE COMPLETE; inspect metrics before declaring CP04 PASS.",flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    mode=p.add_mutually_exclusive_group()
    mode.add_argument("--log")
    mode.add_argument("--journal",action="store_true",help="Use existing NInfer systemd journal")
    p.add_argument("--unit",default="ninfer.service")
    p.add_argument("--inside")
    a=p.parse_args()
    try:
        if a.inside:
            asyncio.run(stage_run(a.inside))
        else:
            host_run(a)
    except Exception as e:
        print("PROBE STOP:",str(e) if isinstance(e,RuntimeError) else type(e).__name__,file=sys.stderr)
        sys.exit(1)
