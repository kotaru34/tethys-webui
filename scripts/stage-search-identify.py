#!/usr/bin/env python3
"""Read-only identification of staged native Search source; never executes it."""
import ast
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

REPO = "https://github.com/kotaru34/tethys-search.git"
REVISIONS = (
    "316475656f9fc811203da83c875466e620136b1e",
    "99d8211e38f4b32c0a759547eff13fdffc61b1c3",
)
STAGE = "open-webui-stage"
READ = """
import hashlib, json, os, sqlite3
from pathlib import Path
p=Path('/app/backend/data/webui.db')
with sqlite3.connect(p.as_uri()+'?mode=ro', uri=True) as db:
    row=db.execute('SELECT content FROM tool WHERE id=?',('tethys_search',)).fetchone()
assert row and isinstance(row[0],str)
assert hashlib.sha256(row[0].encode()).hexdigest()==os.environ['TETHYS_COMMUNITY_SEARCH_NATIVE_SHA256']
print(json.dumps(row[0]))
"""


def cmd(*args):
    p = subprocess.run(args, capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError(f"{args[0]} command failed")
    return p.stdout


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def tree(s):
    return ast.dump(ast.parse(s), include_attributes=False)


def nodes(s):
    # Compare named top-level statements and class members by AST, without
    # exposing actual installed text, constants, credentials or URLs.
    out = {}
    counts = {}
    def add(key, node):
        n = counts.get(key, 0)
        counts[key] = n + 1
        out[f"{key}#{n+1}"] = digest(ast.dump(node, include_attributes=False))
    for node in ast.parse(s).body:
        if isinstance(node, ast.ClassDef):
            add("class:" + node.name + ":header", ast.ClassDef(
                name=node.name, bases=node.bases, keywords=node.keywords,
                body=[], decorator_list=node.decorator_list,
                **({"type_params":node.type_params} if hasattr(node,"type_params") else {})))
            for child in node.body:
                add("class:" + node.name + ":" + type(child).__name__ + ":" + getattr(child,"name",""), child)
        else:
            add(type(node).__name__ + ":" + getattr(node,"name",""), node)
    return out


def main():
    stage = json.loads(cmd("docker","inspect",STAGE))[0]
    live = json.loads(cmd("docker","inspect","open-webui"))[0]
    assert stage["Id"] != live["Id"] and stage["State"]["Running"]
    assert stage["HostConfig"]["PortBindings"].get("8080/tcp") == [{"HostIp":"127.0.0.1","HostPort":"3300"}]
    assert not ({m["Source"] for m in stage["Mounts"]} & {m["Source"] for m in live["Mounts"]})
    installed = json.loads(cmd("docker","exec",STAGE,"python","-c",READ))
    print("Installed:", digest(installed), "bytes:", len(installed.encode()), flush=True)
    actual_tree = tree(installed)
    actual_nodes = nodes(installed)
    with tempfile.TemporaryDirectory(prefix="tethys-search-identify-") as tmp:
        root = Path(tmp)/"repo"
        cmd("git","init","-q",str(root))
        for revision in REVISIONS:
            cmd("git","-C",str(root),"fetch","--depth=1",REPO,revision)
            cmd("git","-C",str(root),"checkout","--detach","FETCH_HEAD")
            assert cmd("git","-C",str(root),"rev-parse","HEAD").strip()==revision
            out=Path(tmp)/revision[:7]
            cmd(sys.executable,str(root/"scripts/build_owui_simple_tool.py"),"--out",str(out))
            expected=(out/"tethys_search.py").read_text()
            expected_nodes=nodes(expected)
            changed=[k for k in actual_nodes.keys() & expected_nodes.keys() if actual_nodes[k]!=expected_nodes[k]]
            missing=expected_nodes.keys()-actual_nodes.keys()
            extra=actual_nodes.keys()-expected_nodes.keys()
            # Print only counts and reviewed-source names. Never print unexpected
            # installed identifiers, values, function bodies or raw diffs.
            print(json.dumps({
                "revision":revision,"sha256":digest(expected),
                "exact":installed==expected,
                "same_ast":actual_tree==tree(expected),
                "same_without_outer_whitespace":installed.strip()==expected.strip(),
                "changed_node_count":len(changed),
                "missing_node_count":len(missing),"extra_node_count":len(extra),
                "changed_reviewed_nodes":sorted(changed)[:25],
                "missing_reviewed_nodes":sorted(missing)[:25],
            }),flush=True)
    print("READ-ONLY IDENTIFICATION COMPLETE; no tool executed or changed",flush=True)


if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("STOP:",str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__,file=sys.stderr)
        sys.exit(1)
