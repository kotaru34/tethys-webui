#!/usr/bin/env python3
"""Operator-confirmed migration of current production, with cold data backup and isolated boot check.

No staging data is promoted. The original container and original data volume remain
intact for rollback. Once the new public-facing listener starts, automatic rollback
is forbidden because clients may have written new data. No secrets are printed.
"""
import argparse,datetime,getpass,hashlib,ipaddress,json,os,re,shutil,sqlite3,subprocess,sys,time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit,urlunsplit,parse_qsl,urlencode
from urllib.request import build_opener,ProxyHandler,Request
from urllib.error import HTTPError

LIVE="open-webui"
STAGE="open-webui-stage"
OLD_IMAGE="sha256:3138c947a0258face6c55839c265f13b51e93b7ef145991e83dfb76368cf2bcb"
NEW_IMAGE="sha256:5753f84505217cc05fdbe6c5061fba08abd138f06539a922d8740b176e8ab384"
REV="9304f20f014b02bcf65931a44368effe68104811"
MODEL="Qwen3.8-Flash-Next"
TOOL="tethys_search"
PIN="9db464a54fcd5407e206d1a21911936f7ccab0537fe1b8a1f08fe63213f2049b"
DATA="/app/backend/data"
ENERGY="/var/lib/tethys-energy"
CA="/run/tethys-pgvector/ca.crt"
OPENER=build_opener(ProxyHandler({}))

def require(ok,msg):
    if not ok:raise RuntimeError(msg)
def cmd(*args):
    p=subprocess.run(args,capture_output=True,text=True)
    require(p.returncode==0,f"{args[0]} {args[1]} failed (exit {p.returncode})")
    return p.stdout.strip()
def inspect(name):
    return json.loads(cmd("docker","inspect",name))[0]
def exists(name):
    return subprocess.run(["docker","inspect",name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0
def env(c):
    return dict(x.split("=",1) for x in c["Config"]["Env"] if "=" in x)
def log(s):
    print(s,flush=True)
def write_json(p,value):
    with p.open("x") as f:json.dump(value,f,indent=2)
def write_env(p,values):
    require(all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*",k) and "\n" not in v and "\r" not in v for k,v in values.items()),"unsupported environment encoding")
    with p.open("x") as f:
        for k,v in values.items():f.write(k+"="+v+"\n")
def digest(p):
    with p.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()
def api(port,path,token=None,body=None):
    headers={"Content-Type":"application/json"}
    if token:headers["Authorization"]="Bearer "+token
    q=Request(f"http://127.0.0.1:{port}"+path,headers=headers,data=None if body is None else json.dumps(body).encode())
    try:
        with OPENER.open(q,timeout=10) as r:return json.load(r)
    except HTTPError as e:raise RuntimeError(f"local API {path}: HTTP {e.code}") from None
def healthy(port):
    try:return api(port,"/health").get("status") is True
    except Exception:return False
def wait_health(name,port,image):
    for _ in range(90):
        c=inspect(name)
        require(c["State"]["Running"] and c["Image"]==image,"expected container not running")
        if healthy(port):
            require(api(port,"/api/version").get("version")=="0.14.0","unexpected OWUI version")
            return
        time.sleep(2)
    raise RuntimeError("health check timed out")
def origin(s):
    p=urlsplit(s)
    require(p.scheme in ("https","http") and p.hostname and not p.username and not p.password
            and p.path in ("","/") and not p.query and not p.fragment,"enter origins only, without paths")
    require("*" not in s and not any(c.isspace() for c in s),"wildcard or whitespace in origin")
    if p.scheme=="http":
        try:ip=ipaddress.ip_address(p.hostname)
        except ValueError:ip=None
        require(p.hostname=="localhost" or (ip and (ip.is_private or ip.is_loopback) and not ip.is_unspecified),
                "HTTP allowed only for explicitly selected private IP/localhost; use HTTPS for domains")
    return p.scheme+"://"+p.netloc

def db_inventory(db):
    tables=("user","chat","chat_message","file","memory","knowledge","model","tool","group","group_member","access_grant")
    counts={t:db.execute('select count(*) from "'+t+'"').fetchone()[0] for t in tables}
    require(counts["memory"]==counts["knowledge"]==0,"live memory/knowledge appeared; separate vector migration required")
    require(db.execute("select 1 from model where id=?",(MODEL,)).fetchone(),"reviewed model missing")
    row=db.execute("select content from tool where id=?",(TOOL,)).fetchone()
    require(row and hashlib.sha256(row[0].encode()).hexdigest()==PIN,"native Search pin changed")
    g=db.execute('select id,permissions from "group" where name=?',("LainLounge",)).fetchall()
    require(len(g)==1,"expected one LainLounge group")
    gid,permissions=g[0]
    members=db.execute("select count(*) from group_member m join user u on u.id=m.user_id where m.group_id=? and u.role='user'",(gid,)).fetchone()[0]
    require(members==db.execute("select count(*) from user where role='user'").fetchone()[0],"ordinary membership changed")
    for kind,rid in (("model",MODEL),("tool",TOOL)):
        require(db.execute("select 1 from access_grant where resource_type=? and resource_id=? and principal_type='group' and principal_id=? and permission='read'",(kind,rid,gid)).fetchone(),"expected group read grant missing")
        require(not db.execute("select 1 from access_grant where resource_type=? and resource_id=? and principal_type='anyone'",(kind,rid)).fetchone(),"unexpected public grant")
    return counts,gid,json.loads(permissions or "{}")

def db_config(db,key,default=None):
    row=db.execute("select value from config where key=?",(key,)).fetchone()
    return json.loads(row[0]) if row else default
def patch_clone(path,origins,e):
    with closing(sqlite3.connect(path,timeout=10)) as db,db:
        require(db.execute("PRAGMA quick_check").fetchall()==[("ok",)],"restored SQLite quick_check failed")
        before,gid,gp=db_inventory(db)
        perms=db_config(db,"user.permissions",{})
        require(isinstance(perms,dict) and isinstance(perms.get("chat"),dict),"unexpected stored permissions")
        for p in (perms,gp):
            p.setdefault("chat",{}).update({k:False for k in ("controls","params","system_prompt","valves")})
        values={
            "user.permissions":perms,"webui.url":origins[0],
            "ui.enable_signup":True,"ui.default_user_role":"pending","oauth.enable_signup":False,
            "rag.embedding_engine":"openai","rag.embedding_model":e["EMBEDDING_MODEL"],
            "rag.openai.api_base_url":e["EMBEDDING_OPENAI_API_BASE_URL"],
            "rag.openai.api_key":e["EMBEDDING_OPENAI_API_KEY"],
            "rag.embedding_batch_size":4,"rag.embedding_concurrent_requests":1,
            "memories.enable":True,"memories.background_review.enable":False,
        }
        for k,v in values.items():
            db.execute("insert into config(key,value,updated_at) values(?,?,?) on conflict(key) do update set value=excluded.value,updated_at=excluded.updated_at",(k,json.dumps(v),int(time.time())))
        db.execute('update "group" set permissions=?,updated_at=? where id=?',(json.dumps(gp),int(time.time()),gid))
        require(db_inventory(db)[0]==before,"data counts changed by config patch")
        require(db.execute("PRAGMA quick_check").fetchall()==[("ok",)],"candidate SQLite quick_check failed")
    log("PASS restored current production SQLite and preserved account/chat/file/ACL counts: "+json.dumps(before,sort_keys=True))
    return before

def energy_snapshot(src,dst):
    dst.mkdir()
    cmd("cp","-a","--reflink=auto",str(src)+"/.",str(dst)+"/")
    n=0
    for p in list(dst.rglob("*")):
        if p.is_symlink() or not p.is_file():continue
        with p.open("rb") as f:
            if f.read(16)!=b"SQLite format 3\x00":continue
        original=src/p.relative_to(dst)
        require(not original.is_symlink(),"unexpected energy DB symlink")
        tmp=p.with_name(p.name+".snapshot")
        require(not tmp.exists(),"energy snapshot temp collision")
        st=p.stat()
        with closing(sqlite3.connect(original.as_uri()+"?mode=ro",uri=True,timeout=15)) as source,closing(sqlite3.connect(tmp)) as target:
            source.backup(target)
            require(target.execute("PRAGMA quick_check").fetchall()==[("ok",)],"energy snapshot integrity failed")
            target.commit()
        for suffix in ("-wal","-shm","-journal"):
            side=p.with_name(p.name+suffix)
            if side.exists() or side.is_symlink():side.unlink()
        os.chown(tmp,st.st_uid,st.st_gid)
        os.chmod(tmp,st.st_mode&0o777)
        os.replace(tmp,p)
        n+=1
    require(n>=1,"no energy SQLite snapshot found")
    log("PASS independent energy SQLite backup; original ledger will remain in use")

PG_CREATE=r"""
import os,re
from sqlalchemy import create_engine,text
schema=os.environ['TETHYS_NEW_SCHEMA']
assert re.fullmatch(r'tethys_live_9304f20_[0-9]{14}',schema)
engine=create_engine(os.environ['PGVECTOR_DB_URL'])
with engine.begin() as c:
    assert c.execute(text('select current_schema()')).scalar()=='tethys_stage_9304f20'
    assert c.execute(text('select ssl from pg_stat_ssl where pid=pg_backend_pid()')).scalar() is True
    assert c.execute(text("select to_regclass('public.document_chunk')")).scalar() is None
    assert c.execute(text("select to_regnamespace(:s)"),{'s':schema}).scalar() is None
    c.execute(text('CREATE SCHEMA '+schema))
print('PASS independent production PG schema created')
"""
PG_VERIFY=r"""
import os,json
from sqlalchemy import create_engine,text
from open_webui.retrieval.vector.factory import get_vector_db_client
get_vector_db_client()
engine=create_engine(os.environ['PGVECTOR_DB_URL'])
with engine.connect() as c:
    schema=c.execute(text('select current_schema()')).scalar()
    assert schema==os.environ['TETHYS_NEW_SCHEMA']
    assert c.execute(text('select ssl from pg_stat_ssl where pid=pg_backend_pid()')).scalar() is True
    assert c.execute(text("select to_regclass('public.document_chunk')")).scalar() is None
    typ=c.execute(text("select format_type(a.atttypid,a.atttypmod) from pg_attribute a join pg_class t on a.attrelid=t.oid join pg_namespace n on n.oid=t.relnamespace where n.nspname=current_schema() and t.relname='document_chunk' and a.attname='vector'")).scalar()
    assert typ=='vector(384)'
    assert c.execute(text('select count(*) from document_chunk')).scalar()==0
print('PASS production pgvector TLS, distinct schema and empty 384d table')
"""
EMBED_VERIFY=r"""
import os,json,urllib.request
url=os.environ['EMBEDDING_OPENAI_API_BASE_URL'].rstrip('/')+'/embeddings'
req=urllib.request.Request(url,data=json.dumps({'model':os.environ['EMBEDDING_MODEL'],'input':['Tethys migration health probe']}).encode(),headers={'Content-Type':'application/json','Authorization':'Bearer '+os.environ['EMBEDDING_OPENAI_API_KEY']})
with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=30) as r:
    assert len(json.load(r)['data'][0]['embedding'])==384
print('PASS actual remote embedding endpoint, 384 dimensions')
"""

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin",action="append",required=True,help="actual approved browser origin; repeat for additional origins")
    args=parser.parse_args()
    require(os.geteuid()==0,"run with sudo")
    os.umask(0o077)
    origins=list(dict.fromkeys(origin(x) for x in args.origin))
    live,stage=inspect(LIVE),inspect(STAGE)
    require(live["Image"]==OLD_IMAGE and stage["Image"]==NEW_IMAGE and stage["Config"]["Labels"]["org.opencontainers.image.revision"]==REV,"production or candidate image drift")
    require(live["State"]["Running"] and stage["State"]["Running"] and healthy(3000) and healthy(3300),"live or stage unhealthy")
    require(stage["HostConfig"]["PortBindings"].get("8080/tcp")==[{"HostIp":"127.0.0.1","HostPort":"3300"}],"stage binding drift")
    require(not ({m["Source"] for m in live["Mounts"]}&{m["Source"] for m in stage["Mounts"]}),"shared live/stage mounts")
    require(subprocess.run(["systemctl","is-active","--quiet","tethys-stage-lan.service"]).returncode!=0,"stop temporary LAN proxy first")
    h=live["HostConfig"]
    require(h["NetworkMode"]=="bridge" and h["PortBindings"]=={"8080/tcp":[{"HostIp":"","HostPort":"3000"}]} and h["RestartPolicy"]["Name"]=="unless-stopped","live runtime layout drift")
    require(not any(h.get(k) for k in ("Privileged","Devices","DeviceRequests","Links","CapAdd","CapDrop","SecurityOpt","Memory","NanoCpus","ReadonlyRootfs","PidMode","IpcMode") if k!="IpcMode"),"unexpected advanced host options")
    require(not (live["Config"].get("Labels") or {}).get("com.docker.compose.project"),"compose-managed container")
    old=json.loads(cmd("docker","image","inspect",OLD_IMAGE))[0]
    for k in ("Cmd","Entrypoint","User","WorkingDir"):
        require((live["Config"].get(k) or None)==(old["Config"].get(k) or None),"custom live "+k+" requires review")
    mounts={m["Destination"]:m for m in live["Mounts"]}
    require(set(mounts)=={DATA,ENERGY} and mounts[DATA]["Type"]=="volume" and mounts[DATA]["RW"] and mounts[ENERGY]["Type"]=="bind","unexpected live storage layout")
    source=Path(mounts[DATA]["Source"]).resolve()
    energy=Path(mounts[ENERGY]["Source"]).resolve()
    require(source.is_dir() and energy.is_dir() and not any(source.rglob("chroma.sqlite3")),"live storage/vector state changed")
    with closing(sqlite3.connect((source/"webui.db").as_uri()+"?mode=ro",uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db_inventory(db)
    le,se,base=env(live),env(stage),env(old)
    e={k:v for k,v in le.items() if base.get(k)!=v}
    require(set(e)<={"ENABLE_OLLAMA_API","TETHYS_ENERGY_DB","TETHYS_GPU_MODELS","TETHYS_INCLUDE_USAGE_MODELS","WEBUI_BUILD_HASH","WEBUI_SECRET_KEY"},"live environment overrides changed")
    require(e.get("WEBUI_SECRET_KEY"),"explicit production secret missing")
    # Keep production signing key, energy settings, and explicit runtime overrides.
    keys=("DATABASE_URL","DATA_DIR","WEBUI_AUTH","WEBUI_AUTH_TRUSTED_EMAIL_HEADER","WEBUI_AUTH_TRUSTED_NAME_HEADER","WEBUI_AUTH_TRUSTED_GROUPS_HEADER","WEBUI_AUTH_TRUSTED_ROLE_HEADER","ENABLE_PERSISTENT_CONFIG","BYPASS_MODEL_ACCESS_CONTROL","BYPASS_RETRIEVAL_ACCESS_CONTROL","ENABLE_SIGNUP","DEFAULT_USER_ROLE","ENABLE_OAUTH_SIGNUP","VECTOR_DB","PGVECTOR_DB_URL","PGVECTOR_INITIALIZE_MAX_VECTOR_LENGTH","PGVECTOR_CREATE_EXTENSION","PGVECTOR_PGCRYPTO","PGVECTOR_USE_HALFVEC","PGVECTOR_POOL_SIZE","PGVECTOR_POOL_MAX_OVERFLOW","EMBEDDING_ENGINE","EMBEDDING_MODEL","EMBEDDING_OPENAI_API_BASE_URL","EMBEDDING_OPENAI_API_KEY","EMBEDDING_BATCH_SIZE","EMBEDDING_CONCURRENT_REQUESTS","ENABLE_MEMORIES","ENABLE_MEMORY_BACKGROUND_REVIEW","TETHYS_COMMUNITY_MODEL_ID","TETHYS_COMMUNITY_SEARCH_TOOL_IDS","TETHYS_COMMUNITY_SEARCH_NATIVE_ID","TETHYS_COMMUNITY_SEARCH_NATIVE_SHA256")
    require(all(k in se for k in keys),"reviewed stage runtime config missing")
    e.update({k:se[k] for k in keys})
    require(e["DATABASE_URL"]=="sqlite:////app/backend/data/webui.db" and e["VECTOR_DB"]=="pgvector" and e["PGVECTOR_INITIALIZE_MAX_VECTOR_LENGTH"]=="384" and e["EMBEDDING_ENGINE"]=="openai" and e["EMBEDDING_MODEL"]=="embeddinggemma-300m-384" and e["EMBEDDING_OPENAI_API_BASE_URL"]=="http://host.docker.internal:8767/v1" and e["TETHYS_COMMUNITY_MODEL_ID"]==MODEL and e["TETHYS_COMMUNITY_SEARCH_NATIVE_ID"]==TOOL and e["TETHYS_COMMUNITY_SEARCH_NATIVE_SHA256"]==PIN and e["TETHYS_COMMUNITY_SEARCH_TOOL_IDS"]=="[]","stage configuration drift")
    for k,v in {"WEBUI_AUTH":"true","BYPASS_MODEL_ACCESS_CONTROL":"false","BYPASS_RETRIEVAL_ACCESS_CONTROL":"false","DEFAULT_USER_ROLE":"pending","ENABLE_SIGNUP":"true","ENABLE_OAUTH_SIGNUP":"false"}.items():
        require(e[k]==v,"stage access configuration drift")
    stamp=datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S")
    schema="tethys_live_9304f20_"+stamp
    pg=urlsplit(e["PGVECTOR_DB_URL"])
    q=dict(parse_qsl(pg.query,keep_blank_values=True))
    require(q.get("sslmode")=="verify-full" and q.get("sslrootcert")==CA and q.get("options")=="-csearch_path=tethys_stage_9304f20,public","unexpected stage PG TLS/search_path")
    q["options"]="-csearch_path="+schema+",public"
    e["PGVECTOR_DB_URL"]=urlunsplit((pg.scheme,pg.netloc,pg.path,urlencode(q),pg.fragment))
    secure=all(x.startswith("https://") for x in origins)
    e.update({"WEBUI_URL":origins[0],"CORS_ALLOW_ORIGIN":";".join(origins),"WEBUI_AUTH_COOKIE_SECURE":str(secure).lower(),"WEBUI_SESSION_COOKIE_SECURE":str(secure).lower(),"USER_PERMISSIONS_CHAT_CONTROLS":"false","USER_PERMISSIONS_CHAT_PARAMS":"false","USER_PERMISSIONS_CHAT_SYSTEM_PROMPT":"false","USER_PERMISSIONS_CHAT_VALVES":"false"})
    cam=[m for m in stage["Mounts"] if m["Destination"]==CA]
    require(len(cam)==1 and not cam[0]["RW"] and Path(cam[0]["Source"]).is_file(),"stage pinned CA missing")
    hosts=list(h.get("ExtraHosts") or [])
    existing=[x for x in hosts if x.split(":",1)[0]=="host.docker.internal"]
    require(not existing or existing==["host.docker.internal:host-gateway"] or existing==["host.docker.internal:172.17.0.1"],"unexpected host gateway")
    if not existing:hosts.append("host.docker.internal:host-gateway")
    root=Path("/var/lib/tethys-community-cutover")/stamp
    parent=root.parent
    need=2*int(cmd("du","-sb","--",str(source)).split()[0])+int(cmd("du","-sb","--",str(energy)).split()[0])+2*1024**3
    require(shutil.disk_usage("/var/lib").free>need,"not enough free space for local backup and restored copy")
    volume="tethys-community-data-"+stamp
    rollback="open-webui-precommunity-"+stamp
    smoke="open-webui-cutover-check-"+stamp
    require(not root.exists() and not exists(rollback) and not exists(smoke),"migration name collision")
    require(subprocess.run(["docker","volume","inspect",volume],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode!=0,"new volume name collision")
    log("Approved origins: "+", ".join(origins))
    log("Secure cookies: "+str(secure)+"; original 3000 port binding preserved; no new public access")
    log("Old container/data volume retained. New DB schema: "+schema)
    log("Stop all user activity during cutover. New production writes after publication cannot be auto-merged back.")
    require(input("Type MIGRATE to authorize maintenance and production cutover: ").strip()=="MIGRATE","operator cancelled")
    auth=api(3000,"/api/v1/auths/signin",body={"email":input("Production admin email: ").strip(),"password":getpass.getpass("Production admin password: ")})
    require(auth.get("role")=="admin","production admin required")
    runs=api(3000,"/api/v1/runs",auth["token"])
    require("runs" in runs and not runs["runs"],"active production runs; finish them before migration")
    del auth
    root.mkdir(parents=True,mode=0o700)
    write_json(root/"original-container.json",live)
    write_env(root/"runtime.env",e)
    ca_target=root/"pgvector-ca.crt"
    shutil.copyfile(cam[0]["Source"],ca_target)
    require(digest(ca_target)==digest(Path(cam[0]["Source"])),"CA copy mismatch")
    ca_target.chmod(0o644)
    ca_mount="type=bind,source="+str(ca_target)+",target="+CA+",readonly"
    # This creates only a new, empty schema; stage and public tables stay untouched.
    log(cmd("docker","exec","-e","TETHYS_NEW_SCHEMA="+schema,STAGE,"python","-c",PG_CREATE))
    data_tar=root/"data.tar"
    energy_tar=root/"energy.tar"
    energy_copy=root/"energy-snapshot"
    new_volume_path=None
    old_stopped=False
    old_renamed=False
    publication_attempted=False
    original_id=live["Id"]
    def create(name,port,energy_path,restart):
        argv=["docker","create","--name",name,"--restart",restart,"--network","bridge",
              "--env-file",str(root/"runtime.env"),"--publish",port,
              "--mount","type=volume,source="+volume+",target="+DATA+",volume-nocopy",
              "--mount","type=bind,source="+str(energy_path)+",target="+ENERGY+("" if mounts[ENERGY]["RW"] else ",readonly"),
              "--mount",ca_mount]
        for host in hosts:argv+=["--add-host",host]
        return cmd(*argv,NEW_IMAGE)
    try:
        require(inspect(LIVE)["Id"]==original_id,"production changed before maintenance")
        # No writes to original app data after this point.
        cmd("docker","stop","-t","60",LIVE)
        old_stopped=True
        require(not inspect(LIVE)["State"]["Running"],"old container did not stop")
        log("PASS old production stopped; cold data backup begins")
        cmd("tar","--acls","--xattrs","--numeric-owner","-cpf",str(data_tar),"-C",str(source),".")
        energy_snapshot(energy,energy_copy)
        cmd("tar","--acls","--xattrs","--numeric-owner","-cpf",str(energy_tar),"-C",str(energy_copy),".")
        sums={p.name:digest(p) for p in (data_tar,energy_tar)}
        with (root/"SHA256SUMS").open("x") as f:
            for name,d in sums.items():f.write(d+"  "+name+"\n")
        require(all(digest(root/name)==d for name,d in sums.items()),"backup archive verification failed")
        cmd("docker","volume","create",volume)
        vm=json.loads(cmd("docker","volume","inspect",volume))[0]
        require(vm["Driver"]=="local","new volume is not local")
        new_volume_path=Path(vm["Mountpoint"]).resolve()
        require(new_volume_path.is_dir() and not any(new_volume_path.iterdir()),"new volume is not empty")
        cmd("tar","--acls","--xattrs","--numeric-owner","-xpf",str(data_tar),"-C",str(new_volume_path))
        log("PASS cold backup archives hashed; data restored into independent named volume")
        counts=patch_clone(new_volume_path/"webui.db",origins,e)
        write_json(root/"migration.json",{"old_container_id":original_id,"rollback_name":rollback,"new_volume":volume,"pg_schema":schema,"origins":origins,"precutover_counts":counts,"backup_sha256":sums})
        # Boot check on isolated loopback only, with a copy of the energy ledger.
        # The original production listener remains stopped.
        create(smoke,"127.0.0.1:3301:8080",energy_copy,"no")
        cmd("docker","start",smoke)
        wait_health(smoke,3301,NEW_IMAGE)
        log(cmd("docker","exec","-e","ENABLE_DB_MIGRATIONS=false","-e","TETHYS_NEW_SCHEMA="+schema,smoke,"python","-c",PG_VERIFY))
        log(cmd("docker","exec",smoke,"python","-c",EMBED_VERIFY))
        cmd("docker","stop","-t","30",smoke)
        cmd("docker","rm",smoke)
        with closing(sqlite3.connect((new_volume_path/"webui.db").as_uri()+"?mode=ro",uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            require(db.execute("PRAGMA quick_check").fetchall()==[("ok",)],"post-boot SQLite integrity failed")
            require(db_inventory(db)[0]==counts,"production records changed during isolated boot")
        log("PASS isolated Community boot, pgvector, embeddings and unchanged data counts")
        cmd("docker","rename",LIVE,rollback)
        old_renamed=True
        create(LIVE,"3000:8080",energy,"unless-stopped")
        publication_attempted=True
        cmd("docker","start",LIVE)
        wait_health(LIVE,3000,NEW_IMAGE)
        final=inspect(LIVE)
        require(final["HostConfig"]["PortBindings"]==h["PortBindings"] and final["Image"]==NEW_IMAGE,"final production binding/image mismatch")
        require(not inspect(rollback)["State"]["Running"],"old production unexpectedly running")
        write_json(root/"published.json",{"new_container_id":final["Id"],"rollback_container_id":original_id})
        log("PRODUCTION CUTOVER HEALTH PASS")
        log("Backup: "+str(root))
        log("Rollback container: "+rollback)
        log("Old data volume retained: "+mounts[DATA]["Name"])
        log("New data volume: "+volume)
        log("Post-publication rollback must be operator-approved; new writes would diverge.")
    except BaseException:
        if not publication_attempted:
            # Nobody could write through the new production port yet.
            # Keep candidate data, archive and schema for inspection.
            try:
                if exists(smoke):
                    if inspect(smoke)["State"]["Running"]:cmd("docker","stop","-t","30",smoke)
                if old_renamed:
                    if exists(LIVE):
                        require(inspect(LIVE)["Image"]==NEW_IMAGE and not inspect(LIVE)["State"]["Running"],"unexpected replacement; manual recovery required")
                        cmd("docker","rename",LIVE,"open-webui-failed-"+stamp)
                    cmd("docker","rename",rollback,LIVE)
                if old_stopped or not inspect(LIVE)["State"]["Running"]:
                    require(inspect(LIVE)["Id"]==original_id,"wrong rollback container")
                    cmd("docker","start",LIVE)
                wait_health(LIVE,3000,OLD_IMAGE)
                log("PASS pre-publication rollback: original production restored")
            except Exception:
                log("ROLLBACK INCOMPLETE: original container/data preserved; inspect locally")
        else:
            log("PUBLICATION ATTEMPTED: no automatic rollback; preserve both data sets and inspect health")
        log("Local migration directory: "+str(root))
        raise

if __name__=="__main__":
    try:main()
    except Exception as exc:
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,file=sys.stderr)
        sys.exit(1)
