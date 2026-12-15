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
OLD_IMAGE="sha256:5753f84505217cc05fdbe6c5061fba08abd138f06539a922d8740b176e8ab384"
NEW_IMAGE="sha256:fed8a6622103076f419c038a6c98fe1bb4cf5cbc765054e17aa6b3458768fd6e"
REV="70ef953511a465f9cb2f13cd5c7caa8bc1c5c98e"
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
def db_inventory(db):
    tables=("user","chat","chat_message","file","memory","knowledge","model","tool","group","group_member","access_grant")
    counts={t:db.execute('select count(*) from "'+t+'"').fetchone()[0] for t in tables}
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


def decode(value):
    return value if value is None or isinstance(value,(int,float)) else json.loads(value)

def put(db,key,value):
    db.execute("insert into config(key,value,updated_at) values(?,?,?) on conflict(key) do update set value=excluded.value,updated_at=excluded.updated_at",
               (key,json.dumps(value),int(time.time())))

SMOKE_ONLY={"automations.enable":False,"automations.webhooks.enable":False,
            "memories.background_review.enable":False,"webhook_url":""}

def patch_clone(path,controls):
    with closing(sqlite3.connect(path,timeout=10)) as db,db:
        require(db.execute("PRAGMA quick_check").fetchall()==[("ok",)],"restored SQLite quick_check failed")
        before,gid,gp=db_inventory(db)
        row=db.execute("select params from model where id=?",(MODEL,)).fetchone()
        params=decode(row[0]) or {}
        old=params.get("model_controls") or {}
        require(isinstance(old,dict) and set(old)=={"reasoning"},"production controls changed since preflight")
        require(set(controls)=={"thinking","task_mode"},"unexpected candidate controls")
        params["model_controls"]=controls
        db.execute("update model set params=? where id=?",(json.dumps(params),MODEL))
        vis=decode(db.execute("select value from config where key='ui.visibility'").fetchone()[0]) if db.execute("select 1 from config where key='ui.visibility'").fetchone() else {}
        require(vis is None or isinstance(vis,dict),"unexpected UI visibility map")
        for key,value in {
            "ui.visibility":{**(vis or {}),"chat.single_model_selector":False},
            "chat.tool_search.enable":True,
            "chat.tool_search.engine":"tethys",
            "chat.tool_search.defer_threshold":0,
            "chat.tool_search.list_tools":True,
            "chat.tool_search.tethys.include_descriptions":True,
            "chat.tool_search.tethys.description_max_chars":100,
            "chat.tool_search.tethys.max_batch":5,
            "chat.tool_search.tethys.no_progress_limit":3,
        }.items():put(db,key,value)
        restore={}
        for key,value in SMOKE_ONLY.items():
            restore[key]=db.execute("select value,updated_at from config where key=?",(key,)).fetchone()
            put(db,key,value)
        require(db_inventory(db)[0]==before,"data counts changed by config patch")
        log("PASS preserved data/ACL counts; replaced old reasoning control and enabled Tethys: "+json.dumps(before,sort_keys=True))
    return before,restore

def restore_smoke(path,restore,counts,controls):
    with closing(sqlite3.connect(path,timeout=10)) as db,db:
        for key,row in restore.items():
            if row is None:db.execute("delete from config where key=?",(key,))
            else:db.execute("insert into config(key,value,updated_at) values(?,?,?) on conflict(key) do update set value=excluded.value,updated_at=excluded.updated_at",(key,*row))
        require(db.execute("PRAGMA quick_check").fetchall()==[("ok",)],"candidate SQLite integrity failed")
        require(db_inventory(db)[0]==counts,"candidate data counts changed")
        params=decode(db.execute("select params from model where id=?",(MODEL,)).fetchone()[0])
        require(params.get("model_controls")==controls,"candidate controls changed")
        require(db.execute("select 1 from sqlite_master where type='table' and name='tethys_control_guidance'").fetchone(),"guidance journal missing")
    log("PASS restored original automation/webhook configuration; new journal initialized")

PG_COPY=r"""
import os,re
from sqlalchemy import create_engine,text
source=os.environ['TETHYS_SOURCE_SCHEMA']
target=os.environ['TETHYS_NEW_SCHEMA']
assert re.fullmatch(r'tethys_live_[a-f0-9]{7}_[0-9]{14}',source)
assert re.fullmatch(r'tethys_live_70ef953_[0-9]{14}',target)
assert source!=target
engine=create_engine(os.environ['PGVECTOR_DB_URL'])
with engine.begin() as c:
    assert c.execute(text('select current_schema()')).scalar()==source
    assert c.execute(text('select ssl from pg_stat_ssl where pid=pg_backend_pid()')).scalar() is True
    assert c.execute(text("select to_regclass('public.document_chunk')")).scalar() is None
    assert c.execute(text("select to_regnamespace(:s)"),{'s':target}).scalar() is None
    assert c.execute(text("select tablename from pg_tables where schemaname=:s"),{'s':source}).scalars().all()==['document_chunk']
    a=source+'.document_chunk'
    b=target+'.document_chunk'
    c.execute(text("SET LOCAL lock_timeout='10s'"))
    c.execute(text('LOCK TABLE '+a+' IN SHARE MODE'))
    cols=c.execute(text("select column_name from information_schema.columns where table_schema=:s and table_name='document_chunk' order by ordinal_position"),{'s':source}).scalars().all()
    assert set(cols)=={'id','vector','collection_name','text','vmetadata'}
    c.execute(text('CREATE SCHEMA '+target))
    c.execute(text('CREATE TABLE '+b+' (LIKE '+a+' INCLUDING ALL)'))
    c.execute(text('INSERT INTO '+b+' SELECT * FROM '+a))
    for x,y in ((a,b),(b,a)):
        assert c.execute(text('SELECT count(*) FROM (SELECT to_jsonb(t) FROM '+x+' t EXCEPT ALL SELECT to_jsonb(t) FROM '+y+' t) d')).scalar()==0
    count=c.execute(text('select count(*) from '+b)).scalar()
print('PASS independent production vector schema; exact rows copied:',count)
engine.dispose()
"""

PG_VERIFY=r"""
import os,re
from sqlalchemy import create_engine,text
from open_webui.retrieval.vector.factory import get_vector_db_client
get_vector_db_client()
source=os.environ['TETHYS_SOURCE_SCHEMA']
target=os.environ['TETHYS_NEW_SCHEMA']
assert re.fullmatch(r'tethys_live_[a-f0-9]{7}_[0-9]{14}',source)
assert re.fullmatch(r'tethys_live_70ef953_[0-9]{14}',target) and source!=target
engine=create_engine(os.environ['PGVECTOR_DB_URL'])
with engine.connect() as c:
    c.execute(text('SET TRANSACTION READ ONLY'))
    assert c.execute(text('select current_schema()')).scalar()==target
    assert c.execute(text('select ssl from pg_stat_ssl where pid=pg_backend_pid()')).scalar() is True
    assert c.execute(text("select to_regclass('public.document_chunk')")).scalar() is None
    typ=c.execute(text("select format_type(a.atttypid,a.atttypmod) from pg_attribute a join pg_class t on a.attrelid=t.oid join pg_namespace n on n.oid=t.relnamespace where n.nspname=current_schema() and t.relname='document_chunk' and a.attname='vector'")).scalar()
    assert typ=='vector(384)'
    for x,y in ((source,target),(target,source)):
        assert c.execute(text('SELECT count(*) FROM (SELECT to_jsonb(t) FROM '+x+'.document_chunk t EXCEPT ALL SELECT to_jsonb(t) FROM '+y+'.document_chunk t) d')).scalar()==0
    count=c.execute(text('select count(*) from document_chunk')).scalar()
print('PASS isolated pgvector TLS, exact vector rows, 384 dimensions:',count)
engine.dispose()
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
    parser.add_argument("--controls",type=Path,required=True)
    args=parser.parse_args()
    require(os.geteuid()==0,"run with sudo")
    os.umask(0o077)
    controls=json.loads(args.controls.read_text())["model_controls"]
    require(set(controls)=={"thinking","task_mode"},"unexpected candidate controls")
    live,stage=inspect(LIVE),inspect(STAGE)
    require(live["Image"]==OLD_IMAGE and stage["Image"]==NEW_IMAGE and stage["Config"]["Labels"]["org.opencontainers.image.revision"]==REV,"production or candidate image drift")
    require(live["State"]["Running"] and stage["State"]["Running"] and healthy(3000) and healthy(3300),"live or stage unhealthy")
    require(stage["HostConfig"]["PortBindings"].get("8080/tcp")==[{"HostIp":"127.0.0.1","HostPort":"3300"}],"stage binding drift")
    require(not ({m["Source"] for m in live["Mounts"]}&{m["Source"] for m in stage["Mounts"]}),"shared live/stage mounts")
    require(subprocess.run(["systemctl","is-active","--quiet","tethys-stage-lan.service"]).returncode!=0,"stop temporary LAN proxy first")
    h=live["HostConfig"]
    require(h["NetworkMode"]=="bridge" and h["PortBindings"]=={"8080/tcp":[{"HostIp":"","HostPort":"3000"}]} and h["RestartPolicy"]["Name"]=="unless-stopped","live runtime layout drift")
    require(not any(h.get(k) for k in ("Privileged","Devices","DeviceRequests","Links","CapAdd","CapDrop","SecurityOpt","Memory","NanoCpus","ReadonlyRootfs","PidMode")),"unexpected advanced host options")
    require(not (live["Config"].get("Labels") or {}).get("com.docker.compose.project"),"compose-managed container")
    old=json.loads(cmd("docker","image","inspect",OLD_IMAGE))[0]
    for k in ("Cmd","Entrypoint","User","WorkingDir"):
        require((live["Config"].get(k) or None)==(old["Config"].get(k) or None),"custom live "+k+" requires review")
    mounts={m["Destination"]:m for m in live["Mounts"]}
    require(set(mounts)=={DATA,ENERGY,CA} and mounts[DATA]["Type"]=="volume" and mounts[DATA]["RW"] and mounts[ENERGY]["Type"]=="bind" and mounts[ENERGY]["RW"] and not mounts[CA]["RW"],"unexpected live storage layout")
    source=Path(mounts[DATA]["Source"]).resolve()
    energy=Path(mounts[ENERGY]["Source"]).resolve()
    ca=Path(mounts[CA]["Source"]).resolve()
    require(source.is_dir() and energy.is_dir() and ca.is_file() and not any(source.rglob("chroma.sqlite3")),"live storage/vector state changed")
    with closing(sqlite3.connect((source/"webui.db").as_uri()+"?mode=ro",uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db_inventory(db)
        p=decode(db.execute("select params from model where id=?",(MODEL,)).fetchone()[0]) or {}
        require(set(p.get("model_controls") or {})=={"reasoning"},"live controls changed")
    le,base=env(live),env(old)
    e={k:v for k,v in le.items() if base.get(k)!=v}
    require(e.get("WEBUI_SECRET_KEY"),"explicit production secret missing")
    require(e.get("DATABASE_URL")=="sqlite:////app/backend/data/webui.db" and e.get("VECTOR_DB")=="pgvector" and e.get("PGVECTOR_INITIALIZE_MAX_VECTOR_LENGTH")=="384","production database config drift")
    require(e.get("STORAGE_PROVIDER","local") in ("","local") and not any(e.get(k) for k in ("REDIS_URL","WEBSOCKET_REDIS_URL","REDIS_SENTINEL_HOSTS")),"external storage or Redis unsupported")
    require(e.get("EMBEDDING_ENGINE")=="openai" and e.get("EMBEDDING_MODEL")=="embeddinggemma-300m-384" and e.get("EMBEDDING_OPENAI_API_BASE_URL")=="http://host.docker.internal:8767/v1","production embeddings drift")
    require(e.get("TETHYS_COMMUNITY_MODEL_ID")==MODEL and e.get("TETHYS_COMMUNITY_SEARCH_NATIVE_ID")==TOOL and e.get("TETHYS_COMMUNITY_SEARCH_NATIVE_SHA256")==PIN and e.get("TETHYS_COMMUNITY_SEARCH_TOOL_IDS")=="[]","native tool pin drift")
    for k,v in {"WEBUI_AUTH":"true","BYPASS_MODEL_ACCESS_CONTROL":"false","BYPASS_RETRIEVAL_ACCESS_CONTROL":"false","DEFAULT_USER_ROLE":"pending","ENABLE_SIGNUP":"true","ENABLE_OAUTH_SIGNUP":"false"}.items():
        require(e.get(k)==v,"production access configuration drift")
    stamp=datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M%S")
    schema="tethys_live_70ef953_"+stamp
    pg=urlsplit(e["PGVECTOR_DB_URL"])
    q=dict(parse_qsl(pg.query,keep_blank_values=True))
    match=re.fullmatch(r"-csearch_path=(tethys_live_9304f20_[0-9]{14}),public",q.get("options",""))
    require(q.get("sslmode")=="verify-full" and q.get("sslrootcert")==CA and match,"unexpected live PG TLS/search_path")
    old_schema=match.group(1)
    original_env=e.copy()
    q["options"]="-csearch_path="+schema+",public"
    e["PGVECTOR_DB_URL"]=urlunsplit((pg.scheme,pg.netloc,pg.path,urlencode(q),pg.fragment))
    # Do not import any staging environment or signing keys.
    hosts=list(h.get("ExtraHosts") or [])
    require(hosts in (["host.docker.internal:host-gateway"],["host.docker.internal:172.17.0.1"]),"unexpected production host aliases")
    root=Path("/var/lib/tethys-community-cutover")/stamp
    need=2*int(cmd("du","-sb","--",str(source)).split()[0])+int(cmd("du","-sb","--",str(energy)).split()[0])+2*1024**3
    require(shutil.disk_usage("/var/lib").free>need,"not enough free space for local backup and restored copy")
    volume="tethys-community-data-"+stamp
    rollback="open-webui-pre70ef953-"+stamp
    smoke="open-webui-cutover-check-"+stamp
    require(not root.exists() and not exists(rollback) and not exists(smoke),"migration name collision")
    require(subprocess.run(["docker","volume","inspect",volume],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode!=0,"new volume name collision")
    require(subprocess.run(["ss","-H","-ltn","sport = :3301"],capture_output=True,text=True,check=True).stdout.strip()=="","smoke port already occupied")
    log("Preserve production origin, ACL, signing key and energy ledger; clone "+old_schema+" -> "+schema)
    log("Replace legacy reasoning control; default Medium + Standard; Tethys discovery threshold 0 (tested staging settings).")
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
    write_env(root/"source.env",original_env)
    ca_target=root/"pgvector-ca.crt"
    shutil.copyfile(ca,ca_target)
    require(digest(ca_target)==digest(ca),"CA copy mismatch")
    ca_target.chmod(0o644)
    ca_mount="type=bind,source="+str(ca_target)+",target="+CA+",readonly"
    data_tar=root/"data.tar"
    energy_tar=root/"energy.tar"
    energy_copy=root/"energy-snapshot"
    new_volume_path=None
    old_stopped=False
    old_renamed=False
    publication_attempted=False
    original_id=live["Id"]
    def create(name,port,energy_path,restart,isolated=False):
        argv=["docker","create","--name",name,"--restart",restart,"--network","bridge",
              "--env-file",str(root/"runtime.env"),"--publish",port,
              "--mount","type=volume,source="+volume+",target="+DATA+",volume-nocopy",
              "--mount","type=bind,source="+str(energy_path)+",target="+ENERGY,
              "--mount",ca_mount]
        for host in hosts:argv+=["--add-host",host]
        if isolated:
            for k,v in {"ENABLE_AUTOMATIONS":"false","ENABLE_AUTOMATION_WEBHOOKS":"false","ENABLE_MEMORY_BACKGROUND_REVIEW":"false","WEBHOOK_URL":""}.items():argv+=["-e",k+"="+v]
        return cmd(*argv,NEW_IMAGE)
    try:
        require(inspect(LIVE)["Id"]==original_id,"production changed before maintenance")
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
        counts,restore=patch_clone(new_volume_path/"webui.db",controls)
        write_json(root/"migration.json",{"old_container_id":original_id,"rollback_name":rollback,"new_volume":volume,"old_pg_schema":old_schema,"new_pg_schema":schema,"precutover_counts":counts,"backup_sha256":sums})
        pgcmd=["docker","run","--rm","--network","bridge","--env-file",str(root/"source.env"),
               "--mount",ca_mount,"-e","TETHYS_SOURCE_SCHEMA="+old_schema,"-e","TETHYS_NEW_SCHEMA="+schema]
        for host in hosts:pgcmd+=["--add-host",host]
        log(cmd(*pgcmd,"--entrypoint","python",NEW_IMAGE,"-c",PG_COPY))
        create(smoke,"127.0.0.1:3301:8080",energy_copy,"no",True)
        cmd("docker","start",smoke)
        wait_health(smoke,3301,NEW_IMAGE)
        log(cmd("docker","exec","-e","ENABLE_DB_MIGRATIONS=false","-e","TETHYS_SOURCE_SCHEMA="+old_schema,"-e","TETHYS_NEW_SCHEMA="+schema,smoke,"python","-c",PG_VERIFY))
        log(cmd("docker","exec",smoke,"python","-c",EMBED_VERIFY))
        cmd("docker","stop","-t","30",smoke)
        cmd("docker","rm",smoke)
        restore_smoke(new_volume_path/"webui.db",restore,counts,controls)
        log("PASS isolated boot, exact vector copy, embeddings and unchanged data counts")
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
        log("Old vector schema retained: "+old_schema)
        log("New vector schema: "+schema)
        log("Post-publication rollback must be operator-approved; new writes would diverge.")
    except BaseException:
        if not publication_attempted:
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
        import traceback
        frames=traceback.extract_tb(exc.__traceback__)
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,file=sys.stderr)
        print("LOCATION:"," -> ".join(f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in frames),file=sys.stderr)
        sys.exit(1)
