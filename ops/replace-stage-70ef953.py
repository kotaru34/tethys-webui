#!/usr/bin/env python3
"""Replace the disposable old stage, using its isolated vector namespace.
Never stop, rename, write to, or mount production data. No production cutover.
"""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time
from urllib.request import urlopen

def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def command(*args, capture=True):
    p = subprocess.run(args, text=True, capture_output=capture)
    # Do not dump Docker/SQL errors that might contain credentials.
    require(p.returncode == 0, f"{args[0]} {args[1]} failed (exit {p.returncode}); no automatic cleanup")
    return p.stdout.strip() if capture else ""


def inspect(*args):
    return json.loads(command("docker", *args))[0]


def env_map(config):
    return dict(item.split("=", 1) for item in (config.get("Env") or []) if "=" in item)


def normalized(config, key):
    value = config.get(key)
    if key in ("Cmd", "Entrypoint", "Env", "Shell", "OnBuild"):
        return value or []
    if key in ("Labels", "ExposedPorts", "Volumes", "Healthcheck"):
        return value or {}
    return value or ""


def verify_archive(artifact, image, revision, expected_id):
    require((artifact / "SOURCE_REVISION").read_text().strip() == revision, "artifact revision mismatch")
    archive = artifact / "image.tar.gz"
    fields = (artifact / "SHA256SUMS").read_text().strip().split()
    require(len(fields) == 2 and fields[1].lstrip("*") == "image.tar.gz"
            and re.fullmatch(r"[a-f0-9]{64}", fields[0]), "unexpected checksum manifest")
    with archive.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    require(digest == fields[0], "artifact archive SHA256 mismatch")
    packaged_id = (artifact / "IMAGE_ID").read_text().strip()
    require(re.fullmatch(r"sha256:[a-f0-9]{64}", packaged_id), "invalid package image ID")
    local = inspect("image", "inspect", image)
    require(local["Id"] == expected_id, "loaded image ID changed since operator check")
    require((local["Config"].get("Labels") or {}).get("org.opencontainers.image.revision") == revision,
            "loaded image revision mismatch")
    with tarfile.open(archive, "r:gz") as tar:
        manifest = json.load(tar.extractfile("manifest.json"))
        entries = [e for e in manifest if image in (e.get("RepoTags") or [])]
        require(len(entries) == 1, "archive does not contain exactly one matching tag")
        config_bytes = tar.extractfile(entries[0]["Config"]).read()
        archived = json.loads(config_bytes)
    config_digest = "sha256:" + hashlib.sha256(config_bytes).hexdigest()
    require(archived.get("rootfs", {}).get("diff_ids") == local.get("RootFS", {}).get("Layers"),
            "loaded root filesystem differs from the accepted archive")
    for key in ("Cmd", "Entrypoint", "Env", "User", "WorkingDir", "Labels", "ExposedPorts",
                "Volumes", "Healthcheck", "StopSignal", "Shell", "OnBuild"):
        require(normalized(archived["config"], key) == normalized(local["Config"], key),
                f"loaded image configuration differs from archive: {key}")
    require(archived.get("architecture") == local.get("Architecture")
            and archived.get("os") == local.get("Os"), "image platform mismatch")
    print("PASS archive SHA256, exact config, platform, rootfs diff IDs and revision", flush=True)
    if packaged_id != expected_id:
        print("NOTICE package ID differs from local ID; config digest:", config_digest, flush=True)
    return local


def health(port):
    try:
        with urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as response:
            return response.status == 200
    except Exception:
        return False


def copy_snapshot(source, target):
    target.mkdir()
    command("cp", "-a", "--reflink=auto", str(source) + "/.", str(target) + "/")
    # Replace each copied SQLite database with its own online consistent snapshot.
    # Sidecars in the live directory are never modified or removed by this script.
    count = 0
    for p in list(target.rglob("*")):
        if p.is_symlink() or not p.is_file():
            continue
        with p.open("rb") as f:
            if f.read(16) != b"SQLite format 3\x00":
                continue
        original = source / p.relative_to(target)
        require(not original.is_symlink(), "SQLite source became a symlink")
        st = p.stat()
        tmp = p.with_name(p.name + ".stage-backup-tmp")
        require(not tmp.exists(), "unexpected SQLite temporary file")
        with closing(sqlite3.connect(original.as_uri() + "?mode=ro", uri=True, timeout=15)) as src:
            with closing(sqlite3.connect(tmp)) as dst:
                src.backup(dst, pages=128, sleep=.05)
                require(dst.execute("PRAGMA quick_check").fetchall() == [("ok",)], "SQLite snapshot check failed")
                dst.commit()
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = p.with_name(p.name + suffix)
            if sidecar.exists() or sidecar.is_symlink():
                sidecar.unlink()
        os.chown(tmp, st.st_uid, st.st_gid)
        os.chmod(tmp, st.st_mode & 0o777)
        os.replace(tmp, p)
        count += 1
    print(f"PASS copied independent mount; SQLite online snapshots: {count}", flush=True)




REV = "70ef953511a465f9cb2f13cd5c7caa8bc1c5c98e"
IMAGE = "tethys-webui:community-70ef953"
LIVE = "open-webui"
STAGE = "open-webui-stage"
RETIRED = "open-webui-stage-pre70ef953"
PG_PROBE = """
import json, os
from sqlalchemy import create_engine, text
engine=create_engine(os.environ['PGVECTOR_DB_URL'])
with engine.connect() as c:
    row=c.execute(text("select current_schema(), current_database(), (select n.nspname from pg_class t join pg_namespace n on n.oid=t.relnamespace where t.oid=to_regclass('document_chunk')), (select ssl from pg_stat_ssl where pid=pg_backend_pid())")).one()
    print(json.dumps(list(row)))
engine.dispose()
"""

def vector_identity(name):
    schema, database, table_schema, tls = json.loads(command("docker", "exec", name, "python", "-c", PG_PROBE))
    require(isinstance(schema, str) and schema != "public" and table_schema == schema and tls is True,
            "vector namespace/TLS check failed")
    return schema, database


def mounts(container):
    return {m["Destination"]: (Path(m["Source"]).resolve(), m["RW"]) for m in container["Mounts"]}


def overlaps(a, b):
    return a == b or a in b.parents or b in a.parents


def configure(db, model, controls):
    require(db.is_file() and not db.is_symlink(), "stage database missing")
    with closing(sqlite3.connect(db)) as con, con:
        require(con.execute("PRAGMA quick_check").fetchall() == [("ok",)], "stage database corrupt")
        row=con.execute("SELECT params FROM model WHERE id=?", (model,)).fetchone()
        require(row is not None, "configured stage model not found")
        params=json.loads(row[0] or "{}")
        require(isinstance(params, dict), "unexpected model parameters")
        existing=params.get("model_controls") or {}
        require(isinstance(existing, dict), "unexpected controls")
        params["model_controls"]={**existing, **controls}
        con.execute("UPDATE model SET params=? WHERE id=?", (json.dumps(params), model))
        row=con.execute("SELECT value FROM config WHERE key='ui.visibility'").fetchone()
        visibility=json.loads(row[0]) if row else {}
        require(isinstance(visibility, dict), "unexpected interface visibility")
        values={
            "ui.visibility": {**visibility, "chat.single_model_selector": False},
            "chat.tool_search.enable": True,
            "chat.tool_search.engine": "tethys",
            "chat.tool_search.defer_threshold": 0,
            "chat.tool_search.list_tools": True,
            "chat.tool_search.tethys.include_descriptions": True,
            "chat.tool_search.tethys.description_max_chars": 100,
            "chat.tool_search.tethys.max_batch": 5,
            "chat.tool_search.tethys.no_progress_limit": 3,
            "automations.enable": False,
            "automations.webhooks.enable": False,
            "memories.background_review.enable": False,
            "webhook_url": "",
        }
        for key,value in values.items():
            con.execute("INSERT INTO config(key,value,updated_at) VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                        (key,json.dumps(value),int(time.time())))
    print("PASS staging controls, Tethys discovery, background automations disabled",flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact",type=Path,required=True)
    parser.add_argument("--controls",type=Path,required=True)
    parser.add_argument("--expected-image-id",required=True)
    args=parser.parse_args()
    require(os.geteuid()==0,"run with sudo")
    os.umask(0o077)
    root=Path("/var/lib/tethys-community-stage/70ef953")
    require(not root.exists() and not root.is_symlink(),"candidate stage directory already exists")
    names=command("docker","ps","-a","--format","{{.Names}}").splitlines()
    require(RETIRED not in names and STAGE in names and LIVE in names,"unexpected container names")
    local=verify_archive(args.artifact.resolve(),IMAGE,REV,args.expected_image_id)
    live=inspect("inspect",LIVE)
    old=inspect("inspect",STAGE)
    require(live["State"]["Running"] and old["State"]["Running"] and health(3000) and health(3300),"live or existing stage not healthy")
    require(old["Id"]!=live["Id"],"stage aliases live")
    require(old["HostConfig"]["PortBindings"].get("8080/tcp")==[{"HostIp":"127.0.0.1","HostPort":"3300"}],"unexpected old stage port binding")
    host=old["HostConfig"]
    require(host.get("NetworkMode") in ("default","bridge") and not host.get("Privileged")
            and not host.get("Devices") and not host.get("DeviceRequests") and not host.get("Links"),
            "unexpected stage host configuration")
    expected={"/app/backend/data","/var/lib/tethys-energy","/run/tethys-pgvector/ca.crt"}
    stage_mounts=mounts(old)
    live_mounts=mounts(live)
    require(set(stage_mounts)==expected,"unexpected old stage mounts")
    for destination in ("/app/backend/data","/var/lib/tethys-energy"):
        source,rw=stage_mounts[destination]
        require(rw and source.is_dir(),"stage writable mount missing")
        require(not any(overlaps(source,p) for p,_ in live_mounts.values()),"stage mount overlaps production")
        require(not overlaps(source,root),"new stage overlaps old stage data")
    ca,rw=stage_mounts["/run/tethys-pgvector/ca.crt"]
    require(not rw and ca.is_file(),"stage CA mount must be read only")
    stage_schema,stage_database=vector_identity(STAGE)
    live_schema,live_database=vector_identity(LIVE)
    require(stage_schema.startswith("tethys_stage_") and stage_schema!=live_schema,
            "stage vector schema is not independently scoped")
    print("PASS independent stage SQL/energy paths and vector schemas; stage:",stage_schema,"live:",live_schema,flush=True)
    old_image=inspect("image","inspect",old["Image"])
    for field in ("Cmd","Entrypoint","User","WorkingDir"):
        require(normalized(old["Config"],field)==normalized(old_image["Config"],field),
                "custom old stage startup requires manual review")
    old_env=env_map(old["Config"])
    base_env=env_map(old_image["Config"])
    require(old_env.get("DATABASE_URL","") in ("","sqlite:////app/backend/data/webui.db"),"stage SQL not local SQLite")
    require(old_env.get("STORAGE_PROVIDER","local") in ("","local"),"external storage requires separate review")
    require(not any(old_env.get(k) for k in ("REDIS_URL","WEBSOCKET_REDIS_URL","REDIS_SENTINEL_HOSTS")),"shared Redis unsupported")
    require(old_env.get("WEBUI_AUTH","true").lower()=="true","stage authentication disabled")
    require(old_env.get("VECTOR_DB")=="pgvector" and bool(old_env.get("PGVECTOR_DB_URL")),"stage pgvector not configured")
    model=old_env.get("TETHYS_COMMUNITY_MODEL_ID")
    require(bool(model),"stage model id missing")
    controls=json.loads(args.controls.read_text())["model_controls"]
    require(isinstance(controls,dict) and bool(controls),"missing example controls")
    env={k:v for k,v in old_env.items() if base_env.get(k)!=v}
    env.update({"ENABLE_AUTOMATIONS":"false","ENABLE_AUTOMATION_WEBHOOKS":"false",
                "ENABLE_MEMORY_BACKGROUND_REVIEW":"false","WEBHOOK_URL":"",
                "WEBUI_URL":"http://127.0.0.1:3300","DATABASE_URL":"sqlite:////app/backend/data/webui.db",
                "VECTOR_DB":"pgvector","PGVECTOR_DB_URL":old_env["PGVECTOR_DB_URL"]})
    require(all("\n" not in v and "\r" not in v for v in env.values()),"multiline environment requires review")
    extra_hosts=host.get("ExtraHosts") or []
    require(all(h=="host.docker.internal:host-gateway" for h in extra_hosts),"unexpected stage host aliases")
    # All checks above are read-only. Retire only the disposable stage.
    root.mkdir(parents=True,mode=0o700)
    command("docker","stop",STAGE)
    command("docker","rename",STAGE,RETIRED)
    data,energy=root/"data",root/"energy"
    copy_snapshot(stage_mounts["/app/backend/data"][0],data)
    copy_snapshot(stage_mounts["/var/lib/tethys-energy"][0],energy)
    configure(data/"webui.db",model,controls)
    new_ca=root/"pgvector-ca.crt"
    shutil.copyfile(ca,new_ca)
    new_ca.chmod(0o644)
    env_path=root/"runtime.env"
    with env_path.open("x") as f:
        for key,value in env.items():
            f.write(key+"="+value+"\n")
    env_path.chmod(0o600)
    command("docker","run","-d","--name",STAGE,"--restart","no","--network","bridge",
            "--add-host","host.docker.internal:host-gateway","--env-file",str(env_path),
            "--publish","127.0.0.1:3300:8080",
            "--mount",f"type=bind,source={data},target=/app/backend/data",
            "--mount",f"type=bind,source={energy},target=/var/lib/tethys-energy",
            "--mount",f"type=bind,source={new_ca},target=/run/tethys-pgvector/ca.crt,readonly",
            local["Id"])
    for _ in range(90):
        if health(3300): break
        require(inspect("inspect",STAGE)["State"]["Running"],"new stage exited")
        time.sleep(2)
    else:
        raise RuntimeError("new stage health timeout")
    now=inspect("inspect",STAGE)
    require(now["Image"]==local["Id"],"stage image mismatch")
    require(now["HostConfig"]["PortBindings"]["8080/tcp"]==[{"HostIp":"127.0.0.1","HostPort":"3300"}],"new stage bind mismatch")
    require(vector_identity(STAGE)==(stage_schema,stage_database),"stage vector namespace changed")
    with closing(sqlite3.connect((data/"webui.db").as_uri()+"?mode=ro",uri=True)) as con:
        require(con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='tethys_control_guidance'").fetchone() is not None,
                "guidance journal not initialized")
    require(health(3000) and inspect("inspect",LIVE)["Id"]==live["Id"],"production identity/health changed")
    print("STAGE BOOT PASS: 127.0.0.1:3300, old stage retired, production unchanged",flush=True)
    print("NOTE: old staging vector schema reused; not a fresh production database snapshot. Live NInfer acceptance pending.",flush=True)


if __name__=="__main__":
    try: main()
    except Exception as exc:
        print("STAGE STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,file=sys.stderr)
        sys.exit(1)
