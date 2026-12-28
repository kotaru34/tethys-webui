#!/usr/bin/env python3
"""Install the native tool retry override without replacing the running image."""
import argparse
from pathlib import Path
import runpy
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
patch = runpy.run_path(str(ROOT / 'patch_tool_retry_reasoning.py'))
helper = runpy.run_path(str(ROOT / 'ops/hotfix-call-tool-brackets.py'))
PATHS = (patch['MIDDLEWARE'], patch['ROUTER'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--container', default='open-webui')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    docker = helper['docker']
    container = args.container
    def read():
        return {p: docker('exec', '-u', '0', container, 'cat', '/app/' + p,
                          stdout=subprocess.PIPE).stdout.decode() for p in PATHS}
    old = read()
    new = patch['plan'](old)
    if args.check or old == new:
        print('PASS tool retry reasoning compatibility;', 'already installed' if old == new else 'patch applicable')
        return
    if not helper['healthy'](container):
        raise RuntimeError('Existing OWUI unhealthy; refusing restart.')
    state = Path.home() / '.local/state/tethys-tool-retry-reasoning'
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix='owui-', dir=state))
    for p, content in old.items():
        target = backup / Path(p).name
        target.write_text(content)
        target.chmod(0o600)
    print('Source rollback:', backup, flush=True)
    def write(before, after):
        helper['write_sources'](container, {'/app/' + p: s for p, s in before.items()},
                                {'/app/' + p: s for p, s in after.items()})
    try:
        write(old, new)
        if read() != new:
            raise RuntimeError('Source verification failed')
        docker('restart', container)
        helper['wait_health'](container)
        if read() != new:
            raise RuntimeError('Source drift during restart')
    except Exception:
        actual = read()
        if any(actual[p] not in (old[p], new[p]) for p in PATHS):
            raise RuntimeError('Concurrent source change; refusing to overwrite; see ' + str(backup))
        write(actual, old)
        docker('restart', container)
        helper['wait_health'](container)
        raise
    print('PASS native tool retry reasoning installed; OWUI healthy')
    print('Live-only change; persistent build includes the same patch.')


if __name__ == '__main__':
    main()
