#!/usr/bin/env python3
"""Install the native tool retry override without replacing the running image."""
import argparse
import json
from pathlib import Path
import runpy
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
patch = runpy.run_path(str(ROOT / 'patch_tool_retry_reasoning.py'))
helper = runpy.run_path(str(ROOT / 'ops/hotfix-call-tool-brackets.py'))
PATHS = (patch['MIDDLEWARE'], patch['ROUTER'])


CONFIG_COMMAND = patch['CONFIG_SOURCE'] + """
import fcntl
import os
import sys
import tempfile

path = tethys_retry_config_path()
action, updates = sys.argv[1:]
updates = _tethys_json.loads(updates)
if action == 'show':
    if path.exists():
        config = tethys_validate_retry_config(_tethys_json.loads(path.read_text(encoding='utf-8')))
    else:
        config = tethys_validate_retry_config({})
    print(_tethys_json.dumps(config, indent=2))
else:
    # Docker exec runs as the normal container user, so the running service
    # can read the private file without broadening filesystem permissions.
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path.with_suffix('.lock'), os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(fd, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists() and action != 'reset':
            current = tethys_validate_retry_config(_tethys_json.loads(path.read_text(encoding='utf-8')))
        else:
            current = tethys_validate_retry_config({})
        config = tethys_validate_retry_config({**current, **updates})
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                             prefix='.tethys-tool-retry-', delete=False) as file:
                tmp = file.name
                _tethys_json.dump(config, file, indent=2)
                file.write(chr(10))
                file.flush()
                os.fsync(file.fileno())
            os.replace(tmp, path)
        finally:
            if tmp and os.path.exists(tmp):
                os.unlink(tmp)
    print(_tethys_json.dumps(config, indent=2))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--container', default='open-webui')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--configure', action='store_true', help='Change persistent settings without restart')
    mode.add_argument('--show-config', action='store_true')
    mode.add_argument('--reset-config', action='store_true')
    parser.add_argument('--scope', choices=('off', 'admins', 'all', 'selected'))
    parser.add_argument('--force-after', type=int, help='Consecutive failed rounds before forced mode (1-100)')
    parser.add_argument('--force-mode', choices=('original', 'low', 'medium', 'high', 'custom'))
    parser.add_argument('--force-budget', type=int, help='Token budget for custom forced mode')
    users = parser.add_mutually_exclusive_group()
    users.add_argument('--user-id', action='append', dest='user_ids', help='Selected user ID; repeat to replace allowlist')
    users.add_argument('--clear-users', action='store_true')
    args = parser.parse_args()
    docker = helper['docker']
    container = args.container
    changes = {key: getattr(args, key) for key in ('scope', 'force_after', 'force_mode', 'force_budget', 'user_ids')
               if getattr(args, key) is not None}
    if args.clear_users:
        changes['user_ids'] = []
    if changes and not (args.configure or args.reset_config):
        parser.error('Settings require --configure or --reset-config')
    if args.configure or args.show_config or args.reset_config:
        action = 'show' if args.show_config else ('reset' if args.reset_config else 'configure')
        docker('exec', container, 'python', '-c', CONFIG_COMMAND, action, json.dumps(changes))
        return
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
