#!/usr/bin/env python3
"""Compare pinned staging Search with reviewed C011 AST and probe public fetch.
No production writes, no secrets or raw tool responses printed. Does not test
OWUI role invocation or prove backend egress isolation.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

REPO = "https://github.com/kotaru34/tethys-search.git"
REV = "316475656f9fc811203da83c875466e620136b1e"
STAGE = "open-webui-stage"
EXPECTED_IMAGE = "9304f20f014b02bcf65931a44368effe68104811"

PROBE = r"""
import ast, asyncio, hashlib, json, os, sqlite3, sys, time, types, uuid
from pathlib import Path

db = Path("/app/backend/data/webui.db")
with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as con:
    row = con.execute("SELECT content FROM tool WHERE id=?", ("tethys_search",)).fetchone()
assert row and isinstance(row[0], str)
source = row[0]
digest = hashlib.sha256(source.encode()).hexdigest()
print("Installed native tool SHA256:", digest, flush=True)
print("Reviewed candidate SHA256:", sys.argv[1], flush=True)
assert os.environ.get("TETHYS_COMMUNITY_SEARCH_NATIVE_ID") == "tethys_search"
assert digest == os.environ.get("TETHYS_COMMUNITY_SEARCH_NATIVE_SHA256") == "9db464a54fcd5407e206d1a21911936f7ccab0537fe1b8a1f08fe63213f2049b", "configured source pin mismatch"
reviewed = sys.stdin.buffer.read()
assert hashlib.sha256(reviewed).hexdigest() == sys.argv[1] == "642d4e65ef8174bab889d74e848e716de460717de37e03391a49f0778806be83", "reviewed source digest mismatch"
if ast.dump(ast.parse(source, type_comments=True), include_attributes=False) != ast.dump(ast.parse(reviewed, type_comments=True), include_attributes=False):
    print("STOP: installed source AST differs from reviewed C011 candidate; no execution", flush=True)
    sys.exit(2)
print("PASS installed exact-source pin and reviewed C011 AST", flush=True)
base = Path("/app/backend/data/tethys-search")
for name in ("client.json", "ca.pem", "model.secret", "consent.secret"):
    assert (base / name).is_file(), "missing Search config file"
print("PASS cloned Search configuration files exist", flush=True)

# Execute only the exact pinned, AST-matched installed adapter in staging.
module = types.ModuleType("tethys_stage_search_probe")
sys.modules[module.__name__] = module
exec(compile(source, "reviewed_tethys_search", "exec"), module.__dict__)
tool = module.Tools()
user = {"id": str(uuid.uuid4()), "role": "user"}
chat = {"chat_id": str(uuid.uuid4())}

async def main():
    failed = []
    for profile in ("standard", "private", "tor"):
        start = time.monotonic()
        raw = await asyncio.wait_for(tool.read_webpage(
            url="https://example.com/", profile=profile,
            __user__=user, __metadata__=chat), timeout=180)
        result = json.loads(raw)
        status = result.get("status")
        observed = result.get("profile")
        evidence = isinstance(result.get("markdown"), str) and bool(result["markdown"].strip())
        print(json.dumps({"profile":profile, "observed_profile":observed,
              "status":status, "evidence":evidence,
              "elapsed_s":round(time.monotonic()-start,3)}), flush=True)
        if observed != profile or status not in ("ok","partial") or not evidence:
            failed.append(profile)
    if failed:
        raise RuntimeError("public fetch acceptance incomplete: " + ",".join(failed))
    print("PASS real adapter public fetch in all three profiles", flush=True)

asyncio.run(main())
"""


def run(*args):
    p = subprocess.run(args, text=True, capture_output=True)
    if p.returncode:
        raise RuntimeError(args[0] + " command failed")
    return p.stdout


def main():
    stage = json.loads(run("docker", "inspect", STAGE))[0]
    live = json.loads(run("docker", "inspect", "open-webui"))[0]
    assert stage["Id"] != live["Id"] and stage["State"]["Running"]
    assert stage["HostConfig"]["PortBindings"].get("8080/tcp") == [{"HostIp":"127.0.0.1","HostPort":"3300"}]
    assert not ({m["Source"] for m in stage["Mounts"]} & {m["Source"] for m in live["Mounts"]})
    assert stage["Config"]["Labels"]["org.opencontainers.image.revision"] == EXPECTED_IMAGE
    print("PASS staging guard", flush=True)
    with tempfile.TemporaryDirectory(prefix="tethys-search-review-") as tmp:
        root = Path(tmp) / "repo"
        run("git", "init", "-q", str(root))
        run("git", "-C", str(root), "fetch", "--depth=1", REPO, REV)
        run("git", "-C", str(root), "checkout", "--detach", "FETCH_HEAD")
        assert run("git", "-C", str(root), "rev-parse", "HEAD").strip() == REV
        out = Path(tmp) / "built"
        run(sys.executable, str(root / "scripts/build_owui_simple_tool.py"), "--out", str(out))
        reviewed = (out / "tethys_search.py").read_bytes()
        digest = hashlib.sha256(reviewed).hexdigest()
        assert digest == "642d4e65ef8174bab889d74e848e716de460717de37e03391a49f0778806be83", "reviewed build digest mismatch"
        print("PASS rebuilt reviewed candidate", REV, flush=True)
        proc = subprocess.run(["docker", "exec", "-i", "-e", "ENABLE_DB_MIGRATIONS=false", STAGE,
                               "python", "-u", "-c", PROBE, digest], input=reviewed, stderr=subprocess.DEVNULL)
        if proc.returncode:
            raise RuntimeError("adapter probe stopped (exit %d)" % proc.returncode)
    print("SEARCH TRANSPORT PASS; native role invocation and SSRF/egress still outstanding", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("STOP:", str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__, file=sys.stderr)
        sys.exit(1)
