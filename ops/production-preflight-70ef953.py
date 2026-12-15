#!/usr/bin/env python3
"""Read-only production migration inventory. No containers, files or DB rows modified."""
import hashlib,json,os,shutil,sqlite3,subprocess,sys
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import build_opener,ProxyHandler
from contextlib import closing

LIVE="open-webui"
STAGE="open-webui-stage"
MODEL="Qwen3.8-Flash-Next"
TOOL="tethys_search"
PIN="9db464a54fcd5407e206d1a21911936f7ccab0537fe1b8a1f08fe63213f2049b"
REV="70ef953511a465f9cb2f13cd5c7caa8bc1c5c98e"
IMAGE="sha256:fed8a6622103076f419c038a6c98fe1bb4cf5cbc765054e17aa6b3458768fd6e"
OLD_IMAGE="sha256:5753f84505217cc05fdbe6c5061fba08abd138f06539a922d8740b176e8ab384"
CA="/run/tethys-pgvector/ca.crt"
OPENER=build_opener(ProxyHandler({}))

def require(x,msg):
    if not x:raise RuntimeError(msg)
def cmd(*args):
    p=subprocess.run(args,capture_output=True,text=True)
    require(p.returncode==0,args[0]+" "+args[1]+" failed")
    return p.stdout
def inspect(name):
    return json.loads(cmd("docker","inspect",name))[0]
def env(c):
    return dict(x.split("=",1) for x in c["Config"]["Env"] if "=" in x)
def emit(name,data):
    print(name,json.dumps(data,ensure_ascii=False,sort_keys=True),flush=True)
def origin(value):
    if not isinstance(value,str):return None
    p=urlsplit(value)
    if p.scheme not in ("http","https") or not p.hostname or p.username or p.password:return None
    return p.scheme+"://"+p.netloc
def decode_sqlite_json(value):
    # SQLite JSON has NUMERIC affinity; JSON numbers can be returned
    # as native int/float rather than serialized text.
    if value is None or isinstance(value,(int,float)):
        return value
    return json.loads(value)
def config(db,key,default=None):
    row=db.execute("select value from config where key=?",(key,)).fetchone()
    if row is None:
        return default
    try:
        return decode_sqlite_json(row[0])
    except (TypeError,ValueError):
        raise RuntimeError("invalid SQLite config encoding for "+key+" ("+type(row[0]).__name__+")") from None
def report_db(data,e):
    p=data/"webui.db"
    require(p.is_file() and not p.is_symlink(),"unexpected live SQLite path")
    with closing(sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=10)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        tables={r[0] for r in db.execute("select name from sqlite_master where type='table'")}
        mandatory={"user","chat","chat_message","file","memory","knowledge","model","tool","config","group","group_member","access_grant"}
        require(mandatory<=tables,"production DB schema differs from reviewed v0.14")
        counts={t:db.execute('select count(*) from "'+t+'"').fetchone()[0] for t in sorted(mandatory)}
        emit("LIVE COUNTS",counts)
        require(db.execute("select id from model where id=?",(MODEL,)).fetchone(),"reviewed model absent")
        row=db.execute("select content from tool where id=?",(TOOL,)).fetchone()
        require(row and hashlib.sha256(row[0].encode()).hexdigest()==PIN,"native Search pin changed")
        print("PASS live model and exact native tool pin",flush=True)
        groups=db.execute('select id,permissions from "group" where name=?',("LainLounge",)).fetchall()
        def grants(resource,rid,gid):
            return [r[0] for r in db.execute("select permission from access_grant where resource_type=? and resource_id=? and principal_type='group' and principal_id=?",(resource,rid,gid))]
        report={"matching_groups":len(groups),"ordinary_users":db.execute("select count(*) from user where role='user'").fetchone()[0]}
        if len(groups)==1:
            gid,raw=groups[0]
            gp=json.loads(raw or "{}")
            report.update({"ordinary_group_members":db.execute("select count(*) from group_member m join user u on u.id=m.user_id where m.group_id=? and u.role='user'",(gid,)).fetchone()[0],
                "group_model_grants":grants("model",MODEL,gid),"group_search_grants":grants("tool",TOOL,gid),
                "group_chat_permission_overrides":{k:v for k,v in (gp.get("chat") or {}).items() if k in ("controls","params","system_prompt","valves")}})
        perm=config(db,"user.permissions",{}) or {}
        report["default_chat_permissions"]={k:(perm.get("chat") or {}).get(k,e.get("USER_PERMISSIONS_CHAT_"+k.upper(),"true").lower()=="true") for k in ("controls","params","system_prompt","valves")}
        report["search_public_grants"]=db.execute("select count(*) from access_grant where resource_type='tool' and resource_id=? and principal_type='anyone'",(TOOL,)).fetchone()[0]
        emit("ACL",report)
        url=config(db,"webui.url",e.get("WEBUI_URL",""))
        emit("CONFIG",{"persisted_webui_origin":origin(url),"runtime_webui_origin":origin(e.get("WEBUI_URL","")),"cors_origins":[origin(x) if x!="*" else "*" for x in e.get("CORS_ALLOW_ORIGIN","*").split(";")],"signup":config(db,"ui.enable_signup",None),"default_role":config(db,"ui.default_user_role",None),"vector_backend":e.get("VECTOR_DB","chroma"),"memory_rows":counts["memory"],"knowledge_rows":counts["knowledge"]})
        model_params=decode_sqlite_json(db.execute("select params from model where id=?",(MODEL,)).fetchone()[0]) or {}
        require(isinstance(model_params,dict),"model parameters are not a JSON object")
        emit("CONTROLS",{"existing_control_keys":sorted((model_params.get("model_controls") or {}).keys()),"tool_search_engine":config(db,"chat.tool_search.engine",None),"tool_search_enabled":config(db,"chat.tool_search.enable",None),"defer_threshold":config(db,"chat.tool_search.defer_threshold",None),"list_tools":config(db,"chat.tool_search.list_tools",None),"visibility":(config(db,"ui.visibility",{}) or {}).get("chat.single_model_selector"),"automations_enabled":config(db,"automations.enable",None)})
        db.rollback()
    return counts

PG=r"""
import os,json
from sqlalchemy import create_engine,text
engine=create_engine(os.environ['PGVECTOR_DB_URL'])
with engine.connect() as c:
    with c.begin():
        c.execute(text('SET TRANSACTION READ ONLY'))
        schema=c.execute(text('select current_schema()')).scalar()
        assert schema.startswith(("tethys_stage_","tethys_live_"))
        assert c.execute(text("select to_regclass('document_chunk')::oid = to_regclass(format('%I.document_chunk',current_schema()))::oid")).scalar() is True
        assert c.execute(text('select ssl from pg_stat_ssl where pid=pg_backend_pid()')).scalar() is True
        public=c.execute(text("select to_regclass('public.document_chunk')")).scalar()
        typ=c.execute(text("select format_type(a.atttypid,a.atttypmod) from pg_attribute a join pg_class t on a.attrelid=t.oid join pg_namespace n on n.oid=t.relnamespace where n.nspname=current_schema() and t.relname='document_chunk' and a.attname='vector'")).scalar()
        print(json.dumps({'schema':schema,'tls':True,'public_vector_table_exists':public is not None,'vector_type':typ,'vector_rows':c.execute(text('select count(*) from document_chunk')).scalar()}))
"""
def main():
    require(os.geteuid()==0,"run with sudo")
    a,b=inspect(LIVE),inspect(STAGE)
    require(a["State"]["Running"] and b["State"]["Running"] and a["Id"]!=b["Id"],"live/stage state guard")
    require(a["Image"]==OLD_IMAGE,"unexpected production image")
    require(b["Image"]==IMAGE and b["Config"]["Labels"]["org.opencontainers.image.revision"]==REV,"stage image changed")
    for port in (3000,3300):
        with OPENER.open("http://127.0.0.1:"+str(port)+"/health",timeout=10) as r:
            require(json.load(r).get("status") is True,"health probe failed")
    mounts={m["Destination"]:m for m in a["Mounts"]}
    require(set(mounts)=={"/app/backend/data","/var/lib/tethys-energy",CA},"unexpected live mount set")
    require(not mounts[CA]["RW"] and Path(mounts[CA]["Source"]).is_file(),"production pinned CA missing")
    require(not ({m["Source"] for m in a["Mounts"]}&{m["Source"] for m in b["Mounts"]}),"shared live/stage mount")
    require(b["HostConfig"]["PortBindings"].get("8080/tcp")==[{"HostIp":"127.0.0.1","HostPort":"3300"}],"unexpected staging bind")
    h=a["HostConfig"]; e=env(a)
    old=json.loads(cmd("docker","image","inspect",a["Image"]))[0]
    olde=env(old)
    labels=a["Config"].get("Labels") or {}
    emit("RUNTIME",{"live_image":a["Image"],"candidate_image":b["Image"],"live_restart":h["RestartPolicy"],"live_ports":h["PortBindings"],"live_network":h["NetworkMode"],"compose_managed":bool(labels.get("com.docker.compose.project")),"runtime_override_keys":sorted(k for k,v in e.items() if olde.get(k)!=v),"explicit_secret_configured":bool(e.get("WEBUI_SECRET_KEY") or e.get("WEBUI_JWT_SECRET_KEY")),"advanced_host_options":{k:bool(h.get(k)) for k in ("Privileged","Devices","DeviceRequests","Links","CapAdd","CapDrop","SecurityOpt","ExtraHosts","Memory","NanoCpus","ReadonlyRootfs")}})
    data=Path(mounts["/app/backend/data"]["Source"]).resolve()
    energy=Path(mounts["/var/lib/tethys-energy"]["Source"]).resolve()
    report_db(data,e)
    sizes={}
    for name,p in (("data",data),("energy",energy)):
        require(p.is_dir(),"live mount missing")
        size=int(cmd("du","-sb","--",str(p)).split()[0])
        sizes[name]={"bytes":size,"mount_type":mounts["/app/backend/data" if name=="data" else "/var/lib/tethys-energy"]["Type"],"filesystem_free_bytes":shutil.disk_usage(p).free}
    emit("STORAGE",{"mounts":sizes,"backup_parent_free_bytes":shutil.disk_usage("/var/lib").free,"chroma_db_present":any(data.rglob("chroma.sqlite3"))})
    # Read the effective key existence only, never the secret value.
    secret_probe="import os; e=dict(x.split(b'=',1) for x in open('/proc/1/environ','rb').read().split(b'\\x00') if b'=' in x); print(bool(e.get(b'WEBUI_SECRET_KEY') or e.get(b'WEBUI_JWT_SECRET_KEY')))"
    emit("SECRET",{"effective_pid1_key_present":cmd("docker","exec",LIVE,"python","-c",secret_probe).strip()=="True"})
    livepg=json.loads(cmd("docker","exec",LIVE,"python","-c",PG))
    stagepg=json.loads(cmd("docker","exec",STAGE,"python","-c",PG))
    require(livepg["schema"].startswith("tethys_live_") and stagepg["schema"].startswith("tethys_stage_") and livepg["schema"]!=stagepg["schema"],"vector namespace overlap")
    require(livepg["vector_type"]==stagepg["vector_type"]=="vector(384)","vector dimensions drift")
    require(not livepg["public_vector_table_exists"] and not stagepg["public_vector_table_exists"],"public vector table present")
    emit("PG",{"live":livepg,"stage":stagepg})
    p=subprocess.run(["systemctl","is-active","tethys-stage-lan.service"],capture_output=True,text=True)
    emit("TEMPORARY_ACCESS",{"lan_proxy_active":p.returncode==0})
    require(inspect(LIVE)["Id"]==a["Id"] and inspect(STAGE)["Id"]==b["Id"],"container changed during audit")
    print("READ-ONLY PREFLIGHT COMPLETE; no cutover performed",flush=True)

if __name__=="__main__":
    try:main()
    except Exception as exc:
        import traceback
        # Never print exception data or source lines that might contain credentials.
        frames=traceback.extract_tb(exc.__traceback__)
        location=" -> ".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in frames)
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,file=sys.stderr)
        print("LOCATION:",location,file=sys.stderr)
        sys.exit(1)
