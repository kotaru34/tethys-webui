#!/usr/bin/env python3
"""Real HTTP memory acceptance against loopback-only Community staging.
Never writes production data. Uses the operator's normal staging admin login;
temporary test accounts and memories are cleaned through native API.
"""
import copy
import getpass
import json
import secrets
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

BASE = "http://127.0.0.1:3300"
STAGE = "open-webui-stage"
SCHEMA = "tethys_stage_9304f20"
OPENER = build_opener(ProxyHandler({}))


def check(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def call(path, token=None, body=None, method=None, expected=200):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = Request(BASE + path, data=json.dumps(body).encode() if body is not None else None,
                  headers=headers, method=method)
    try:
        with OPENER.open(req, timeout=90) as r:
            status = r.status
            data = r.read()
    except HTTPError as e:
        status = e.code
        data = b"null"
    check(status == expected, f"{method or ('POST' if body is not None else 'GET')} {path} returned {status}, expected {expected}")
    return json.loads(data) if data else None


def docker(*args):
    p = subprocess.run(["docker", *args], capture_output=True, text=True)
    check(p.returncode == 0, "docker " + args[0] + " failed")
    return p.stdout


def guard():
    stage = json.loads(docker("inspect", STAGE))[0]
    live = json.loads(docker("inspect", "open-webui"))[0]
    check(stage["Id"] != live["Id"] and stage["State"]["Running"] and live["State"]["Running"], "stage/live guard")
    check(stage["HostConfig"]["PortBindings"].get("8080/tcp") == [{"HostIp": "127.0.0.1", "HostPort": "3300"}], "not loopback staging")
    check(not ({m["Source"] for m in stage["Mounts"]} & {m["Source"] for m in live["Mounts"]}), "shared live mount")
    env = dict(s.split("=", 1) for s in stage["Config"]["Env"])
    check(SCHEMA in env.get("PGVECTOR_DB_URL", "") and env.get("VECTOR_DB") == "pgvector", "not staged vector configuration")
    check(call("/health").get("status") is True and call("/api/version").get("version") == "0.14.0", "stage not healthy")
    print("PASS staging identity and mount guard", flush=True)


def login(email, password):
    return call("/api/v1/auths/signin", body={"email": email, "password": password})


def pg_counts(users):
    probe = """
import os,json,sys
from sqlalchemy import create_engine,text
with create_engine(os.environ['PGVECTOR_DB_URL']).connect() as c:
    assert c.execute(text('select current_schema()')).scalar()=='tethys_stage_9304f20'
    assert c.execute(text("select to_regclass('public.document_chunk')")).scalar() is None
    ids=json.loads(sys.argv[1])
    counts=[]
    for uid in ids:
        counts.append(c.execute(text('select count(*), min(vector_dims(vector)), max(vector_dims(vector)) from document_chunk where collection_name=:n'),{'n':'user-memory-'+uid}).one())
    print(json.dumps([list(r) for r in counts]))
"""
    return json.loads(docker("exec", STAGE, "python", "-c", probe, json.dumps(users)))


def main():
    guard()
    admin = login(input("Staging admin email: ").strip(), getpass.getpass("Staging admin password: "))
    check(admin.get("role") == "admin", "admin login required")
    token = admin["token"]
    old = call("/api/v1/users/default/permissions", token)
    check(isinstance(old, dict), "missing permissions")
    modified = not old["features"].get("memories")
    users, mems = [], []
    cleanup_errors = []
    run = secrets.token_hex(6)
    try:
        if modified:
            new = copy.deepcopy(old)
            new["features"]["memories"] = True
            call("/api/v1/users/default/permissions", token, new)
            print("NOTICE temporarily enabled staging default memory permission", flush=True)
        for label in ("a", "b"):
            email = f"stage-{run}-{label}@example.test"
            password = "Stage!42-" + secrets.token_urlsafe(24)
            u = call("/api/v1/auths/signup", body={"name": "Stage fixture " + label, "email": email, "password": password})
            users.append({"id": u["id"], "token": u["token"], "email": email})
            check(u.get("role") == "pending", "new user not pending")
            call("/api/v1/memories/", u["token"], expected=401)
            call("/api/models", u["token"], expected=401)
            call("/api/v1/users/" + u["id"] + "/update", u["token"], {"role": "user"}, expected=401)
            call("/api/v1/users/" + u["id"] + "/update", token, {"role": "user"})
            active = login(email, password)
            check(active["role"] == "user" and active["id"] == u["id"], "manual approval failed")
            users[-1]["token"] = active["token"]
            users[-1]["approved"] = True
            check(call("/api/models", active["token"])["data"] == [], "user without native model grant sees model")
        print("PASS pending, self-promotion denied, admin approval, native model ACL", flush=True)
        # Identical semantic topic, different unique markers; exercise native add
        # and vector query as each account, not direct fixture DB insertion.
        for i, u in enumerate(users):
            content = f"TETHYS_STAGE_{run}_{i}: The fictional research station studies lunar geology."
            started = time.monotonic()
            m = call("/api/v1/memories/add", u["token"], {"content": content, "type": "user"})
            check(m and m.get("id"), "memory add missing ID")
            mems.append(m["id"])
            print(f"PASS memory add account {i+1}: {time.monotonic()-started:.3f}s", flush=True)
        check(pg_counts([u["id"] for u in users]) == [[1,384,384],[1,384,384]], "expected separate 384d rows")
        print("PASS actual OWUI-created pgvector rows in distinct user collections", flush=True)
        for i, u in enumerate(users):
            own, foreign = mems[i], mems[1-i]
            t = u["token"]
            items = call("/api/v1/memories/", t)
            check([m["id"] for m in items] == [own], "list leaked or lost memory")
            items = call("/api/v1/memories/search", t, {"query": "TETHYS_STAGE_" + run})
            check([m["id"] for m in items] == [own], "SQL search leaked or lost memory")
            check(call("/api/v1/memories/search", t, {"memory_id": foreign}) == [], "cross-user memory ID visible")
            started = time.monotonic()
            result = call("/api/v1/memories/query", t, {"content": "The fictional research station studies lunar geology.", "k": 10})
            ids = [v for group in (result or {}).get("ids", []) for v in group]
            check(ids == [own], "semantic query leaked or lost memory")
            print(f"PASS vector query account {i+1}: {time.monotonic()-started:.3f}s", flush=True)
            call("/api/v1/memories/" + foreign + "/update", t, {"content": "forbidden"}, expected=404)
            check(call("/api/v1/memories/" + foreign, t, method="DELETE") is False, "cross-user delete permitted")
        check(pg_counts([u["id"] for u in users]) == [[1,384,384],[1,384,384]], "foreign deletion affected rows")
        print("PASS two-account SQL and vector isolation, cross-user update/delete denied", flush=True)
    finally:
        for i, u in enumerate(users):
            try:
                # The account is random and was created exclusively by this run.
                if i < len(mems):
                    check(call("/api/v1/memories/" + mems[i], u["token"], method="DELETE") is True, "fixture memory deletion failed")
                # Also remove possible partial SQL rows after a failed embedding.
                if u.get("approved"):
                    for m in call("/api/v1/memories/", u["token"]):
                        check(call("/api/v1/memories/" + m["id"], u["token"], method="DELETE") is True, "partial fixture memory deletion failed")
            except Exception:
                cleanup_errors.append("memory cleanup account " + str(i+1))
        if users:
            try:
                check(all(row[0] == 0 for row in pg_counts([u["id"] for u in users])), "fixture vector rows remain")
            except Exception:
                cleanup_errors.append("vector cleanup verification")
        for u in users:
            try:
                check(call("/api/v1/users/" + u["id"], token, method="DELETE") is True, "fixture user deletion failed")
            except Exception:
                cleanup_errors.append("test user " + u["email"])
        if modified:
            try:
                call("/api/v1/users/default/permissions", token, old)
            except Exception:
                cleanup_errors.append("restore staging permissions")
        try:
            call("/api/v1/auths/signout", token, {}, method="POST")
        except Exception:
            pass
        check(not cleanup_errors, "cleanup incomplete: " + ", ".join(cleanup_errors))
        print("PASS fixture users and vector rows removed; staging permissions restored", flush=True)
    print("ALL STAGE HTTP MEMORY TESTS PASSED", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("STOP:", str(e) if isinstance(e, RuntimeError) else type(e).__name__, file=sys.stderr)
        sys.exit(1)
