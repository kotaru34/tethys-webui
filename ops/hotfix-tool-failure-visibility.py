#!/usr/bin/env python3
"""Install admin failure visibility in the running OWUI without rebuilding UI."""
import argparse
from pathlib import Path
import runpy
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
patch = runpy.run_path(str(ROOT / 'patch_tool_failure_visibility.py'))
helper = runpy.run_path(str(ROOT / 'ops/hotfix-call-tool-brackets.py'))
PATH = '/app/' + patch['MIDDLEWARE']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--container', default='open-webui')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    container = args.container
    docker = helper['docker']

    def read():
        return docker('exec', '-u', '0', container, 'cat', PATH,
                      stdout=subprocess.PIPE).stdout.decode()

    old = read()
    new = patch['patch'](old)
    if args.check or old == new:
        print('PASS tool failure visibility source;', 'already installed' if old == new else 'patch applicable')
        return
    if not helper['healthy'](container):
        raise RuntimeError('Existing OWUI unhealthy; refusing restart.')
    state = Path.home() / '.local/state/tethys-tool-failure-visibility'
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix='owui-', dir=state))
    file = backup / 'middleware.py'
    file.write_text(old)
    file.chmod(0o600)
    print('Source rollback:', backup, flush=True)

    def write(before, after):
        helper['write_sources'](container, {PATH: before}, {PATH: after})

    # Do not roll back someone else's concurrent install.
    write(old, new)
    try:
        if read() != new:
            raise RuntimeError('Source verification failed')
        docker('restart', container)
        helper['wait_health'](container)
        if read() != new:
            raise RuntimeError('Source drift during restart')
        # Import the actual running container module, not a local fixture.
        docker('exec', container, 'python', '-c', """
from types import SimpleNamespace
from open_webui.utils.middleware import tethys_expose_failed_tools, _is_tool_result_error
call = {'type':'function_call','call_id':'test','name':'call_tool','hidden':True,'status':'completed'}
result = {'type':'function_call_output','call_id':'test','status':'failed','output':[{'type':'input_text','text':'Error: Tool arguments must be a complete JSON object.'}]}
tethys_expose_failed_tools([call,result], SimpleNamespace(role='admin'))
assert call['status']=='failed' and call['hidden'] is False
assert _is_tool_result_error('{"ok":false,"exit_code":1,"timed_out":false,"output":"failure"}')
print('PASS installed failure visibility and terminal classification')
""")
    except Exception:
        actual = read()
        if actual != new:
            raise RuntimeError('Concurrent source change; refusing rollback; see ' + str(backup))
        write(actual, old)
        docker('restart', container)
        helper['wait_health'](container)
        raise
    print('PASS admin tool failures visible in new native responses; OWUI healthy.')
    print('Live-only change; persistent branch build includes the same patch.')


if __name__ == '__main__':
    main()
