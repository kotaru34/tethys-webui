#!/usr/bin/env python3
"""Upgrade a reviewed Tethys dispatcher revision and recover literal JSON controls."""
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
patch = runpy.run_path(str(ROOT / 'patch_tool_json_controls.py'))
helper = runpy.run_path(str(ROOT / 'ops/hotfix-call-tool-brackets.py'))
BUNDLE = json.loads((ROOT / 'ops/tool-json-upgrade.json').read_text())
BASE = '/app/backend/open_webui/utils/'
SEARCH, DISCOVERY, CALLING, MIDDLEWARE = (BASE + name for name in
    ('tool_search.py', 'tethys_tool_search.py', 'tool_calling.py', 'middleware.py'))
PATHS = (SEARCH, DISCOVERY, CALLING, MIDDLEWARE)
CALLING_HASH = '33f5093dba6180e3178b434b95aad46abe0ebeb0ffbdc95c351d589f30874b57'
OLD_STOP = "Tethys schema discovery made no progress; finish with available tools and results."
NEW_STOP = "Tethys tool discovery or execution made no progress; finish with available tools and results."


def digest(content):
    return hashlib.sha256(content.encode('utf-8')).hexdigest()


def upgrade_search(source):
    current = digest(source)
    if current == BUNDLE['target']:
        return source
    edits = BUNDLE['transitions'].get(current)
    if edits is None:
        raise ValueError(f'Unreviewed tool_search.py revision: {current}; no files changed')
    lines = source.splitlines(keepends=True)
    for start, end, new in reversed(edits):
        lines[start:end] = [new]
    latest = ''.join(lines)
    if digest(latest) != BUNDLE['base']:
        raise ValueError('Dispatcher transition did not reconstruct reviewed base')
    updated = patch['patch_search'](latest)
    if digest(updated) != BUNDLE['target']:
        raise ValueError('Dispatcher repair target hash mismatch')
    return updated


def upgrade_helper(source):
    current = digest(source)
    if current == BUNDLE['helper_target']:
        return source
    if current not in BUNDLE['helper_allowed']:
        raise ValueError(f'Unreviewed tethys_tool_search.py revision: {current}; no files changed')
    latest = (ROOT / 'tool_discovery/tethys.py').read_text()
    if digest(latest) != BUNDLE['helper_base']:
        raise ValueError('Repository helper differs from reviewed source')
    updated = patch['patch_helper'](latest)
    if digest(updated) != BUNDLE['helper_target']:
        raise ValueError('Helper repair target hash mismatch')
    return updated


def plan(sources):
    if digest(sources[CALLING]) != CALLING_HASH:
        raise ValueError('Unreviewed tool_calling.py revision; no files changed')
    middle = sources[MIDDLEWARE]
    if middle.count(OLD_STOP) == 1 and NEW_STOP not in middle:
        middle = middle.replace(OLD_STOP, NEW_STOP)
    elif middle.count(NEW_STOP) != 1 or OLD_STOP in middle:
        raise ValueError('Tethys native discovery middleware anchor missing; no files changed')
    result = {**sources, SEARCH: upgrade_search(sources[SEARCH]),
              DISCOVERY: upgrade_helper(sources[DISCOVERY]), MIDDLEWARE: middle}
    for path, content in result.items():
        compile(content, path, 'exec')
    return result


SMOKE = r'''
import json
from open_webui.utils.tool_search import split_tool_call_batches, resolve_tool_call, _dispatch_read
command = "cat <<'EOF'\nfirst\tline\r\nEOF\n"
broken = '{"command":"' + command + '"}'
tools = {
    'call_tool': {'tool_id':'builtin:call_tool','spec':{'strict':False}},
    'terminal': {'spec':{'parameters':{'type':'object','properties':{'command':{'type':'string'}},'required':['command']}}}
}
for params in (broken, {'command':command}, json.dumps({'command':command})):
    raw = json.dumps({'calls':[{'tool_name':'terminal','params':params}]})
    members = split_tool_call_batches([{'id':'smoke','function':{'name':'call_tool','arguments':raw}}], tools)
    assert len(members)==1 and not members[0].get('execution_error')
    assert resolve_tool_call(members[0],tools) is None
    assert members[0]['function']['name']=='terminal'
    assert json.loads(members[0]['function']['arguments'])=={'command':command}
for value in ('{"command":"unfinished', '{"command":', '{"command":"a\x00b"}',
              '{"command":"a","command":"b\n"}', '{"command":"a\\\nb"}'):
    try:
        _dispatch_read(value, 'smoke.params')
    except ValueError:
        pass
    else:
        raise AssertionError('unsafe repair accepted')
print('PASS original command bytes preserved; malformed/duplicate/ambiguous inputs remain rejected')
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--container', default='open-webui')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    docker = helper['docker']
    container = args.container

    def read():
        return {p: docker('exec','-u','0',container,'cat',p,stdout=subprocess.PIPE).stdout.decode()
                for p in PATHS}

    old = read()
    new = plan(old)
    if args.check or old == new:
        print('PASS reviewed dispatcher source compatibility;', 'already installed' if old == new else 'upgrade applicable')
        return
    if not helper['healthy'](container):
        raise RuntimeError('Existing OWUI unhealthy; refusing restart.')
    state=Path.home()/'.local/state/tethys-tool-json-dispatcher'
    state.mkdir(mode=0o700,parents=True,exist_ok=True)
    backup=Path(tempfile.mkdtemp(prefix='owui-',dir=state))
    for path, content in old.items():
        target = backup / Path(path).name
        target.write_text(content)
        target.chmod(0o600)
    print('Source rollback:',backup,flush=True)
    helper['write_sources'](container,old,new)
    try:
        if read()!=new:
            raise RuntimeError('Installed source verification failed')
        docker('restart',container)
        helper['wait_health'](container)
        docker('exec','-w','/app/backend',container,'python','-B','-c',SMOKE)
        if read()!=new:
            raise RuntimeError('Source drift during restart')
    except Exception:
        actual = read()
        if actual != new:
            raise RuntimeError('Concurrent source change; refusing automatic rollback; see '+str(backup))
        helper['write_sources'](container,actual,old)
        docker('restart',container)
        helper['wait_health'](container)
        raise
    print('PASS current Tethys dispatcher installed; OWUI healthy.')
    print('Live-only change; persistent branch build includes equivalent repair.')


if __name__ == '__main__':
    main()
