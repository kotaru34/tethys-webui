#!/usr/bin/env python3
"""Install only the reviewed Tethys discovery helper after existing dispatcher hotfixes.
The persistent build uses patch_tool_discovery.py. This live-only alternative
refuses source drift and rolls back on unsuccessful restart.
"""
import argparse
import ast
from pathlib import Path
import runpy
import subprocess
import tempfile

ROOT=Path(__file__).resolve().parents[1]
BASE="ce9a073ac710ce0ebc4c9a883e0ff64bee937d06"
PATH="/app/backend/open_webui/utils/tethys_tool_search.py"
MIDDLEWARE="/app/backend/open_webui/utils/middleware.py"

def plan(live,base,new):
    def canonical(s):
        return ast.dump(ast.parse(s),include_attributes=False)
    if canonical(live)==canonical(new):
        return live
    if canonical(live)!=canonical(base):
        raise RuntimeError("Discovery helper source differs from reviewed base; no files changed.")
    return new

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--container",default="open-webui")
    parser.add_argument("--check",action="store_true")
    args=parser.parse_args()
    helper=runpy.run_path(str(ROOT/"ops/hotfix-call-tool-brackets.py"))
    docker=helper["docker"]
    def read(path):
        return docker("exec","-u","0",args.container,"cat",path,stdout=subprocess.PIPE).stdout.decode()
    old=read(PATH)
    middleware=read(MIDDLEWARE)
    if "tethys_next_no_progress(tethys_no_progress, response_tool_calls, results)" not in middleware:
        raise RuntimeError("Tethys middleware hook absent; use persistent build.")
    base=subprocess.check_output(["git","-C",str(ROOT),"show",BASE+":tool_discovery/tethys.py"],text=True)
    desired=(ROOT/"tool_discovery/tethys.py").read_text()
    new=plan(old,base,desired)
    if args.check or old==new:
        print("PASS compatible discovery source", "already installed" if old==new else "patch applicable")
        return
    if not helper["healthy"](args.container):
        raise RuntimeError("Existing OWUI unhealthy; refusing restart.")
    state=Path.home()/".local/state/tethys-search-resilience"
    state.mkdir(mode=0o700,parents=True,exist_ok=True)
    backup=Path(tempfile.mkdtemp(prefix="owui-",dir=state))/"tethys_tool_search.py"
    backup.write_text(old)
    backup.chmod(0o600)
    print("Source rollback:",str(backup),flush=True)
    write=helper["write_sources"]
    write(args.container,{PATH:old},{PATH:new})
    try:
        if read(PATH)!=new:
            raise RuntimeError("Source verification failed")
        docker("restart",args.container)
        helper["wait_health"](args.container)
        if read(PATH)!=new:
            raise RuntimeError("Source changed during restart")
    except Exception:
        write(args.container,{PATH:new},{PATH:old})
        docker("restart",args.container)
        helper["wait_health"](args.container)
        raise
    print("PASS Tethys Search resilience helper installed; OWUI healthy")
    print("Live-only patch: persistent build is required to survive container recreation")

if __name__=="__main__":
    main()
