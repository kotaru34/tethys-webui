#!/usr/bin/env python3
"""Install the tested NInfer lifecycle overlay into an existing Tethys OWUI container.

No image recreation, database migration, credential output, or alteration of settings.
The existing source anchors must match the pinned overlay. Source rollback is automatic.
"""
import argparse
import ast
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import patch_cache_lifecycle as patch

ROOT = '/app/backend/open_webui/'
HOOKS = {
    'routers/openai.py': patch.hook_openai,
    'main.py': patch.hook_main,
    'models/chats.py': patch.hook_model,
    'routers/chats.py': patch.hook_chats,
}
HELPER = 'utils/tethys_ninfer_cache.py'


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest() if text is not None else None


def docker(*args, **kwargs):
    return subprocess.run(['docker', *args], check=True, **kwargs)


def run_python(container, program, data=None, timeout=90):
    completed = docker('exec', '-i', '-w', '/app/backend', container, 'python', '-c', program,
                       input=data, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=timeout)
    return completed.stdout


READ = r"""
import json,pathlib,sys
root=pathlib.Path('/app/backend/open_webui')
out={}
for name in json.load(sys.stdin):
    p=root/name
    if p.is_symlink(): raise RuntimeError('unexpected source symlink')
    out[name]=p.read_text() if p.exists() else None
print(json.dumps(out))
"""


def read_sources(container):
    return json.loads(run_python(container, READ, json.dumps([*HOOKS, HELPER])))


def plan(old, helper):
    if old[HELPER] is not None:
        expected = {
            'routers/openai.py': ('from open_webui.utils.tethys_ninfer_cache import inject', 1),
            'main.py': ('ninfer_cache_task = asyncio.create_task(ninfer_cache_worker())', 1),
            'models/chats.py': ('from open_webui.utils.tethys_ninfer_cache import retire_chats', 5),
            'routers/chats.py': ('from open_webui.utils.tethys_ninfer_cache import retire_chats', 1),
        }
        if old[HELPER] == helper and all(old.get(f) and old[f].count(anchor) == count
                                        for f, (anchor, count) in expected.items()):
            return dict(old)
        raise RuntimeError('Existing lifecycle overlay differs or is incomplete; refusing replacement')
    new = {HELPER: helper}
    for path, transform in HOOKS.items():
        if old[path] is None or 'tethys_ninfer_cache' in old[path]:
            raise RuntimeError('Unexpected missing or partially patched OWUI source: ' + path)
        new[path] = transform(old[path])
    for name, source in new.items():
        compile(source, name, 'exec')
    return new


WRITE = r"""
import hashlib,json,os,pathlib,sys,tempfile
root=pathlib.Path('/app/backend/open_webui')
changes=json.load(sys.stdin)
original={}
for name, entry in changes.items():
    p=root/name
    if p.is_symlink(): raise RuntimeError('unexpected source symlink: '+name)
    before=p.read_bytes() if p.exists() else None
    h=hashlib.sha256(before).hexdigest() if before is not None else None
    if h!=entry['expected']: raise RuntimeError('Source changed during preflight: '+name)
    if entry['text'] is not None: compile(entry['text'],str(p),'exec')
    original[name]=(before,p.stat() if before is not None else None)
def put(name,data,st):
    p=root/name
    if data is None:
        p.unlink(missing_ok=True)
        return
    owner=st or p.parent.stat()
    fd,temp=tempfile.mkstemp(dir=p.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            os.fchmod(f.fileno(), (st.st_mode & 0o777) if st is not None else 0o644)
            os.fchown(f.fileno(),owner.st_uid,owner.st_gid)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp,p)
    finally:
        if os.path.exists(temp): os.unlink(temp)
written=[]
try:
    for name,entry in changes.items():
        text=entry['text']
        put(name,text.encode() if text is not None else None,original[name][1])
        written.append(name)
except BaseException:
    for name in reversed(written): put(name,*original[name])
    raise
"""


def write_sources(container, old, new):
    # Install helper before hooks; remove helper after hooks on rollback.
    paths = ([HELPER, *HOOKS] if new[HELPER] is not None else [*HOOKS, HELPER])
    changes = {p: {'expected': digest(old[p]), 'text': new[p]} for p in paths if old[p] != new[p]}
    if changes:
        docker('exec', '-u', '0', '-i', container, 'python', '-c', WRITE,
               input=json.dumps(changes), text=True, timeout=60)


def healthy(container):
    check = "import urllib.request; assert urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=3).status==200"
    try:
        return subprocess.run(['docker', 'exec', container, 'python', '-c', check],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=10).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def wait_health(container, seconds=180):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if healthy(container):
            return
        time.sleep(2)
    raise RuntimeError('OWUI health endpoint did not recover')


# Read actual administrator-configured providers using the same functions as the lifecycle worker.
# Never print credentials, URLs, prompts, or personal chat IDs. The post-install POST uses a fresh
# random namespace, so no existing user's checkpoint can be invalidated.
PROBE = r"""
import asyncio,sys,types,uuid
module=types.ModuleType('tethys_ninfer_cache_preflight')
source=sys.stdin.read()
exec(compile(source,'<cache-probe>','exec'),module.__dict__)
async def main():
    from open_webui.routers.openai import get_openai_runtime_config
    enabled,urls,keys,configs=await get_openai_runtime_config()
    checked=0
    supported=0
    for i,url in enumerate(urls):
        if not isinstance(url,str) or not module.eligible_url(url):
            continue
        cfg=configs.get(str(i),configs.get(url,{})) or {}
        if cfg.get('azure') or cfg.get('provider')=='azure':
            continue
        if cfg.get('api_type')=='responses':
            continue
        checked+=1
        headers=await module.resolve(url.rstrip('/'))
        if headers is not None and await module.supports(url,headers):
            if sys.argv[1]=='apply':
                key=module.Ledger.new_key()
                if not await module.send(url,key,headers):
                    continue
            supported+=1
    print('NINFER_PROVIDER_PROBE', int(bool(enabled)),checked,supported,flush=True)
asyncio.run(main())
"""


def provider_probe(container, helper, apply=False):
    p = docker('exec', '-i', '-w', '/app/backend', container, 'python', '-c', PROBE,
               'apply' if apply else 'check', input=helper, text=True, stdout=subprocess.PIPE,
               stderr=subprocess.PIPE, timeout=120)
    lines = [line for line in p.stdout.splitlines() if line.startswith('NINFER_PROVIDER_PROBE ')]
    if not lines:
        raise RuntimeError('Provider capability probe returned no result')
    _, enabled, checked, supported = lines[-1].split()
    if enabled != '1' or int(supported) == 0:
        raise RuntimeError(f'No eligible configured Chat Completions provider confirmed NInfer invalidation (checked={checked}); check provider URL/proxy')
    print(f'PASS NInfer provider capability (eligible={checked}, supported={supported}, POST={apply})', flush=True)


LEDGER = r"""
import sqlite3,pathlib
from open_webui.env import DATA_DIR
p=pathlib.Path(DATA_DIR)/'tethys-ninfer-cache.sqlite3'
if not p.is_file(): raise SystemExit(1)
with sqlite3.connect(p.as_uri()+'?mode=ro',uri=True) as db:
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {'cache_chats','cache_providers','cache_outbox'} <= tables
print('PASS cache lifecycle ledger')
"""


def wait_ledger(container):
    until = time.monotonic() + 30
    while time.monotonic() < until:
        p = subprocess.run(['docker','exec','-w','/app/backend',container,'python','-c',LEDGER],
                           stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=15,text=True)
        if p.returncode == 0 and 'PASS cache lifecycle ledger' in p.stdout:
            print('PASS cache lifecycle outbox initialized', flush=True)
            return
        time.sleep(2)
    raise RuntimeError('Lifecycle outbox was not initialized by the application')


def backup_sources(old):
    os.umask(0o077)
    root = Path.home()/'.local/state/tethys-ninfer-cache-lifecycle'
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix='owui-',dir=root))
    for name,source in old.items():
        if source is not None:
            p=backup/name; p.parent.mkdir(parents=True,exist_ok=True); p.write_text(source)
    (backup/'hashes.json').write_text(json.dumps({p:digest(v) for p,v in old.items()},indent=2))
    return backup


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--container',default='open-webui')
    parser.add_argument('--check',action='store_true',help='Only verify source anchors and GET capability')
    args=parser.parse_args()
    helper=(REPO/'cache_lifecycle/lifecycle.py').read_text()
    old=read_sources(args.container)
    new=plan(old,helper)
    if not healthy(args.container):
        raise RuntimeError('Existing OWUI is not healthy')
    provider_probe(args.container,helper)
    if args.check:
        print('PASS OWUI source compatibility')
        return
    if old==new:
        provider_probe(args.container,helper,apply=True)
        wait_ledger(args.container)
        print('PASS integration already installed')
        return
    backup=backup_sources(old)
    print('Source rollback backup:',backup,flush=True)
    write_sources(args.container,old,new)
    try:
        if read_sources(args.container)!=new:
            raise RuntimeError('Installed source verification failed')
        docker('restart',args.container)
        wait_health(args.container)
        if read_sources(args.container)!=new:
            raise RuntimeError('Installed source changed after restart')
        wait_ledger(args.container)
        provider_probe(args.container,helper,apply=True)
    except BaseException:
        print('OWUI acceptance failed; restoring original sources',flush=True)
        try:
            write_sources(args.container,new,old)
            docker('restart',args.container)
            wait_health(args.container)
        except Exception as error:
            raise RuntimeError(f'Automatic rollback could not finish; original files: {backup}') from error
        print('ROLLBACK_PASS original OWUI sources restored',flush=True)
        raise
    print('PASS OWUI NInfer cache lifecycle installed; provider and outbox verified')
    print('Live-container hotfix; recreating from an older image removes the source changes.')


if __name__=='__main__':
    try: main()
    except subprocess.CalledProcessError as e:
        # Docker/DB output can contain credentials. Do not print captured stdout/stderr.
        raise SystemExit(f'Container command failed (exit {e.returncode}); inspect locally if necessary')
