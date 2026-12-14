#!/usr/bin/env python3
"""Stage a checksum-verified Community image without changing the live container.

Run as root on the Docker host. All credentials are read from local files.
Refuses existing staging paths, containers and PG schemas; never deletes them.
This is a loopback-only integration candidate, not an egress boundary or cutover.
"""
import argparse
from contextlib import closing
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import time
from urllib.parse import quote, urlencode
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


def set_config(db, values, model, tool, tool_sha):
    require(db.is_file() and not db.is_symlink(), "staging webui.db missing")
    with closing(sqlite3.connect(db)) as con, con:
        columns = {r[1] for r in con.execute("PRAGMA table_info(config)")}
        require({"key", "value", "updated_at"}.issubset(columns), "unexpected v0.14 config schema")
        row = con.execute("SELECT id FROM model WHERE id=?", (model,)).fetchone()
        require(row is not None, "reviewed model ID missing in clone")
        row = con.execute("SELECT content FROM tool WHERE id=?", (tool,)).fetchone()
        require(row and isinstance(row[0], str) and hashlib.sha256(row[0].encode()).hexdigest() == tool_sha,
                "reviewed native search source hash mismatch in clone")
        for table in ("memory", "knowledge"):
            require(con.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0,
                    "existing memory/knowledge requires separate vector migration review")
        for k, v in values.items():
            con.execute("INSERT INTO config(key,value,updated_at) VALUES(?,?,?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
                        (k, json.dumps(v), int(time.time())))
        require(con.execute("PRAGMA quick_check").fetchall() == [("ok",)], "staging DB quick_check failed")
    print("PASS cloned config, exact tool hash and model; no memory/knowledge rows", flush=True)


PG_PREPARE = """
import os,re
from sqlalchemy import create_engine,text
schema=os.environ['TETHYS_STAGE_SCHEMA']
assert re.fullmatch(r'tethys_stage_[a-f0-9]{7}',schema)
engine=create_engine(os.environ['TETHYS_STAGE_PG_BASE_URL'])
with engine.begin() as c:
    assert c.execute(text('select ssl from pg_stat_ssl where pid=pg_backend_pid()')).scalar() is True
    assert c.execute(text("select extversion from pg_extension where extname='vector'")).scalar()
    assert c.execute(text("select to_regclass('public.document_chunk')")).scalar() is None
    assert c.execute(text("select to_regnamespace(:schema)"),{'schema':schema}).scalar() is None
    c.execute(text('CREATE SCHEMA '+schema))
engine.dispose()
engine=create_engine(os.environ['PGVECTOR_DB_URL'])
with engine.connect() as c:
    assert c.execute(text('select current_schema()')).scalar()==schema
    assert c.execute(text('select ssl from pg_stat_ssl where pid=pg_backend_pid()')).scalar() is True
print('PASS stage schema, pinned TLS and search_path')
"""

PG_VERIFY = """
import os
from sqlalchemy import create_engine,text
engine=create_engine(os.environ['PGVECTOR_DB_URL'])
schema=os.environ['TETHYS_STAGE_SCHEMA']
with engine.connect() as c:
    assert c.execute(text('select current_schema()')).scalar()==schema
    assert c.execute(text("select to_regclass('public.document_chunk')")).scalar() is None
    assert c.execute(text("select to_regclass(:table)"),{'table':schema+'.document_chunk'}).scalar() is not None
    typ=c.execute(text("select format_type(a.atttypid,a.atttypmod) from pg_attribute a join pg_class t on a.attrelid=t.oid join pg_namespace n on n.oid=t.relnamespace where n.nspname=:schema and t.relname='document_chunk' and a.attname='vector'"),{'schema':schema}).scalar()
    assert typ=='vector(384)'
print('PASS stage vector table (384d); public table absent')
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--expected-image-id", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--native-tool", required=True)
    parser.add_argument("--native-sha", required=True)
    parser.add_argument("--pg-host", required=True)
    parser.add_argument("--pg-port", type=int, default=5432)
    parser.add_argument("--pg-user", default="openwebui")
    parser.add_argument("--pg-db", default="openwebui")
    parser.add_argument("--live-name", default="open-webui")
    parser.add_argument("--stage-name", default="open-webui-stage")
    parser.add_argument("--live-port", type=int, default=3000)
    parser.add_argument("--stage-port", type=int, default=3300)
    parser.add_argument("--stage-parent", type=Path, default=Path("/var/lib/tethys-community-stage"))
    args = parser.parse_args()
    require(os.geteuid() == 0, "run with sudo")
    require(re.fullmatch(r"[a-f0-9]{40}", args.revision), "invalid source revision")
    require(re.fullmatch(r"sha256:[a-f0-9]{64}", args.expected_image_id), "invalid image ID")
    require(re.fullmatch(r"[a-f0-9]{64}", args.native_sha), "invalid native tool hash")
    require(args.live_name != args.stage_name and args.live_port != args.stage_port, "stage overlaps live")
    require(ipaddress.ip_address(args.pg_host).version == 4, "expected pinned IPv4 TLS endpoint")
    os.umask(0o077)
    short = args.revision[:7]
    image = "tethys-webui:community-" + short
    schema = "tethys_stage_" + short
    root = args.stage_parent.resolve() / short
    require(not root.exists() and not root.is_symlink(), "stage directory exists; inspect it first")
    require(args.stage_name not in command("docker", "ps", "-a", "--format", "{{.Names}}").splitlines(),
            "stage container already exists; inspect it first")
    require(health(args.live_port), "live instance is not healthy")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.settimeout(1)
        require(listener.connect_ex(("127.0.0.1", args.stage_port)) != 0, "stage port already has a listener")
    local = verify_archive(args.artifact.resolve(), image, args.revision, args.expected_image_id)
    live = inspect("inspect", args.live_name)
    old = inspect("image", "inspect", live["Image"])
    require(live["State"]["Running"], "live container is stopped")
    for field in ("Cmd", "Entrypoint", "User", "WorkingDir"):
        require(normalized(live["Config"], field) == normalized(old["Config"], field),
                f"custom live {field} requires manual review; no changes made")
    host = live["HostConfig"]
    require(host.get("NetworkMode") in ("default", "bridge")
            and not host.get("Privileged") and not host.get("Devices")
            and not host.get("DeviceRequests") and not host.get("Links"),
            "unexpected live network/device/privilege configuration")
    mounts = {m["Destination"]: Path(m["Source"]).resolve() for m in live["Mounts"]}
    require(set(mounts) == {"/app/backend/data", "/var/lib/tethys-energy"}, "unexpected live mount set")
    require(all(p.is_dir() for p in mounts.values()), "live mount source missing")
    live_env = env_map(live["Config"])
    base_env = env_map(old["Config"])
    # Do not carry old image build metadata into the candidate.
    env = {k: v for k, v in live_env.items() if base_env.get(k) != v}
    require(live_env.get("DATABASE_URL", "") in ("", "sqlite:////app/backend/data/webui.db"),
            "nonstandard live database requires separate review")
    require(not any(live_env.get(k) for k in ("REDIS_URL", "WEBSOCKET_REDIS_URL", "REDIS_SENTINEL_HOSTS")),
            "shared Redis requires an isolated staging configuration")
    require(live_env.get("STORAGE_PROVIDER", "local") in ("", "local"), "external storage requires separate review")
    require(live_env.get("WEBUI_AUTH", "true").lower() == "true", "live authentication is disabled")
    require(not any(mounts["/app/backend/data"].rglob("chroma.sqlite3")), "existing Chroma data requires review")
    token = (args.state_dir / "embedding.token").read_text().strip()
    password = (args.state_dir / "pgvector.password").read_text().strip()
    ca = args.state_dir / "pgvector-ca.crt"
    require(token and password and ca.is_file(), "missing backend credentials or pinned CA")
    require(all("\n" not in v and "\r" not in v for v in env.values()), "multiline runtime env requires review")
    root.mkdir(parents=True, mode=0o700)
    print("Stage directory created; no live mounts will be used by staging", flush=True)
    data, energy = root / "data", root / "energy"
    copy_snapshot(mounts["/app/backend/data"], data)
    copy_snapshot(mounts["/var/lib/tethys-energy"], energy)
    ca_target = root / "pgvector-ca.crt"
    shutil.copyfile(ca, ca_target)
    ca_target.chmod(0o644)
    ca_in_container = "/run/tethys-pgvector/ca.crt"
    pg_base = ("postgresql://" + quote(args.pg_user, safe="") + ":" + quote(password, safe="")
               + "@" + args.pg_host + ":" + str(args.pg_port) + "/" + quote(args.pg_db, safe=""))
    query = {"sslmode": "verify-full", "sslrootcert": ca_in_container, "gssencmode": "disable"}
    pg_plain = pg_base + "?" + urlencode(query)
    pg_scoped = pg_base + "?" + urlencode({**query, "options": "-csearch_path=" + schema + ",public"})
    web_url = f"http://127.0.0.1:{args.stage_port}"
    embedding_url = "http://host.docker.internal:8767/v1"
    env.update({
        "DATABASE_URL": "sqlite:////app/backend/data/webui.db",
        "DATA_DIR": "/app/backend/data",
        "WEBUI_SECRET_KEY": secrets.token_hex(32),
        "WEBUI_AUTH": "true", "WEBUI_URL": web_url,
        "WEBUI_AUTH_COOKIE_SECURE": "false", "WEBUI_SESSION_COOKIE_SECURE": "false",
        "WEBUI_AUTH_TRUSTED_EMAIL_HEADER": "", "WEBUI_AUTH_TRUSTED_NAME_HEADER": "",
        "WEBUI_AUTH_TRUSTED_GROUPS_HEADER": "", "WEBUI_AUTH_TRUSTED_ROLE_HEADER": "",
        "ENABLE_PERSISTENT_CONFIG": "true", "BYPASS_MODEL_ACCESS_CONTROL": "false",
        "BYPASS_RETRIEVAL_ACCESS_CONTROL": "false",
        "ENABLE_SIGNUP": "true", "DEFAULT_USER_ROLE": "pending", "ENABLE_OAUTH_SIGNUP": "false",
        "WEBHOOK_URL": "",
        "VECTOR_DB": "pgvector", "PGVECTOR_DB_URL": pg_scoped,
        "PGVECTOR_INITIALIZE_MAX_VECTOR_LENGTH": "384", "PGVECTOR_CREATE_EXTENSION": "false",
        "PGVECTOR_PGCRYPTO": "false", "PGVECTOR_USE_HALFVEC": "false",
        "PGVECTOR_POOL_SIZE": "4", "PGVECTOR_POOL_MAX_OVERFLOW": "4",
        "EMBEDDING_ENGINE": "openai", "EMBEDDING_MODEL": "embeddinggemma-300m-384",
        "EMBEDDING_OPENAI_API_BASE_URL": embedding_url, "EMBEDDING_OPENAI_API_KEY": token,
        "EMBEDDING_BATCH_SIZE": "4", "EMBEDDING_CONCURRENT_REQUESTS": "1",
        "ENABLE_MEMORIES": "true", "ENABLE_MEMORY_BACKGROUND_REVIEW": "false",
        "TETHYS_COMMUNITY_MODEL_ID": args.model,
        "TETHYS_COMMUNITY_SEARCH_TOOL_IDS": "[]",
        "TETHYS_COMMUNITY_SEARCH_NATIVE_ID": args.native_tool,
        "TETHYS_COMMUNITY_SEARCH_NATIVE_SHA256": args.native_sha,
    })
    set_config(data / "webui.db", {
        "rag.embedding_engine": "openai", "rag.embedding_model": "embeddinggemma-300m-384",
        "rag.openai.api_base_url": embedding_url, "rag.openai.api_key": token,
        "rag.embedding_batch_size": 4, "rag.embedding_concurrent_requests": 1,
        "memories.enable": True, "memories.background_review.enable": False,
        "webui.url": web_url, "webhook_url": "",
        "ui.enable_signup": True, "ui.default_user_role": "pending", "oauth.enable_signup": False,
    }, args.model, args.native_tool, args.native_sha)
    require(all("\n" not in v and "\r" not in v for v in env.values()), "multiline runtime env requires review")

    def write_env(path, values):
        with path.open("x") as f:
            for k, v in values.items():
                f.write(k + "=" + v + "\n")
        path.chmod(0o600)

    runtime_env, probe_env = root / "runtime.env", root / "probe.env"
    write_env(runtime_env, env)
    write_env(probe_env, {"PGVECTOR_DB_URL": pg_scoped, "TETHYS_STAGE_PG_BASE_URL": pg_plain,
                          "TETHYS_STAGE_SCHEMA": schema})
    ca_mount = f"type=bind,source={ca_target},target={ca_in_container},readonly"
    base = ["docker", "run", "--rm", "--network", "bridge", "--env-file", str(probe_env),
            "--mount", ca_mount, "--entrypoint", "python", local["Id"], "-c"]
    print(command(*base, PG_PREPARE), flush=True)
    command("docker", "run", "-d", "--name", args.stage_name, "--restart", "no", "--network", "bridge",
            "--add-host", "host.docker.internal:host-gateway", "--env-file", str(runtime_env),
            "--publish", f"127.0.0.1:{args.stage_port}:8080",
            "--mount", f"type=bind,source={data},target=/app/backend/data",
            "--mount", f"type=bind,source={energy},target=/var/lib/tethys-energy",
            "--mount", ca_mount, local["Id"])
    stage = inspect("inspect", args.stage_name)
    require(stage["Image"] == local["Id"], "unexpected staging image")
    require(stage["HostConfig"]["PortBindings"]["8080/tcp"] ==
            [{"HostIp": "127.0.0.1", "HostPort": str(args.stage_port)}], "unexpected staging port binding")
    print("Stage started, checking health...", flush=True)
    for _ in range(90):
        if health(args.stage_port):
            break
        require(inspect("inspect", args.stage_name)["State"]["Running"], "stage exited; inspect redacted logs")
        time.sleep(2)
    else:
        raise RuntimeError("stage health timeout")
    # Slim deliberately initializes the remote vector client only on first use.
    # Run the actual factory with the stage's own runtime env and cloned mounts;
    # disabling migrations avoids concurrent SQLite migrations in this probe.
    command("docker", "exec", "-e", "ENABLE_DB_MIGRATIONS=false", args.stage_name,
            "python", "-c",
            "from open_webui.retrieval.vector.factory import get_vector_db_client; get_vector_db_client()")
    print(command(*base, PG_VERIFY), flush=True)
    with urlopen(web_url + "/api/version", timeout=10) as response:
        version = json.load(response).get("version")
    require(version == "0.14.0", "unexpected stage API version")
    require(health(args.live_port) and inspect("inspect", args.live_name)["Id"] == live["Id"],
            "live health/identity changed while staging")
    probe_env.unlink()
    print("STAGE BOOT PASS; live container unchanged; browser and security acceptance outstanding", flush=True)
    print("Stage:", web_url, "root:", root, "schema:", schema, flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Never output traceback or DB connection parameters.
        print("STAGE STOP:", str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__, file=sys.stderr)
        sys.exit(1)
