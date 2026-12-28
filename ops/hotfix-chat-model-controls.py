#!/usr/bin/env python3
"""Install CI-built chat-local model controls into the pinned Community container.

No DB schema/migration or access-grant changes. Exact source anchor and artifact
checks, backup and rollback. The previous tool-retry overlay must already exist.
"""
import argparse
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
patch = runpy.run_path(str(ROOT / 'patch_chat_model_controls.py'))
prior = runpy.run_path(str(ROOT / 'ops/hotfix-tool-retry-ui.py'))
helper = prior['helper']
docker = helper['docker']
MAIN = '/app/' + patch['MAIN']
UPSTREAM = prior['UPSTREAM']
TRANSACTION = prior['FRONTEND_TRANSACTION']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifact-dir', required=True, type=Path)
    parser.add_argument('--container', default='open-webui')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    revision = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip()
    container = args.container

    def inside(code, *values):
        return docker('exec','-u','0',container,'python','-c',code,*values)

    def read(path):
        return docker('exec','-u','0',container,'cat',path,stdout=subprocess.PIPE).stdout.decode()

    def write(before, after):
        helper['write_sources'](container, {MAIN: before}, {MAIN: after})

    label = docker('inspect','--format','{{ index .Config.Labels "org.tethys.openwebui.revision" }}',
                   container,stdout=subprocess.PIPE).stdout.decode().strip()
    if label != UPSTREAM:
        raise ValueError('Not the expected pinned Community upstream')
    old = read(MAIN)
    if 'prepare_control_run' not in old or 'ninfer_cache_worker' not in old:
        raise ValueError('Required model-control or NInfer lifecycle overlay is missing')
    for path, marker in [
        ('/app/backend/open_webui/routers/configs.py', '# Tethys tool retry admin API v1'),
        ('/app/backend/open_webui/utils/middleware.py', '# Tethys tool failure visibility v1'),
    ]:
        if marker not in read(path):
            raise ValueError('Required previous overlay is missing: ' + path)
    new = patch['patch_main'](old)
    manifest = json.loads((args.artifact_dir/'manifest.json').read_text())
    if manifest.get('revision') != revision:
        raise ValueError('Artifact must match this exact checkout')
    with tempfile.TemporaryDirectory(prefix='tethys-chat-controls-') as tmp:
        build = prior['unpack'](args.artifact_dir, Path(tmp), revision)
        if not any(b'Default for new chats' in p.read_bytes() for p in (build/'_app').rglob('*.js')):
            raise ValueError('Chat-local model control UI missing from compiled bundle')
        inside("from pathlib import Path; p=Path('/app/build'); assert p.is_dir() and not p.is_symlink() and (p/'index.html').is_file()")
        if not helper['healthy'](container):
            raise RuntimeError('OWUI unhealthy; refusing update')
        if not args.apply:
            print('PASS checked pinned source, previous overlays, artifact and health; use --apply')
            return
        state = Path.home()/'.local/state/tethys-chat-model-controls'
        state.mkdir(mode=0o700,parents=True,exist_ok=True)
        backup = Path(tempfile.mkdtemp(prefix='owui-',dir=state))
        (backup/'main.py').write_text(old)
        (backup/'main.py').chmod(0o600)
        suffix = uuid.uuid4().hex[:12]
        staged = '/app/build.tethys-controls-next-'+suffix
        rollback = '/app/build.tethys-controls-rollback-'+suffix
        (backup/'revision').write_text(revision+'\n')
        (backup/'frontend-rollback-path').write_text(rollback+'\n')
        print('Backend rollback:', backup, 'Frontend rollback:', rollback, flush=True)
        docker('cp',str(build),container+':'+staged)
        inside("from pathlib import Path;import sys;p=Path(sys.argv[1]);assert (p/'index.html').is_file() and (p/'_app').is_dir()",staged)
        swapped = False
        try:
            if old != new:
                write(old,new)
            if read(MAIN) != new:
                raise RuntimeError('Backend verification failed')
            inside(TRANSACTION,'install','/app/build',staged,rollback)
            swapped = True
            docker('restart',container)
            helper['wait_health'](container)
            if read(MAIN) != new:
                raise RuntimeError('Backend source drift during restart')
            inside("import urllib.request; assert urllib.request.urlopen('http://127.0.0.1:8080/',timeout=10).status==200")
        except Exception:
            actual = read(MAIN)
            if actual not in (old,new):
                raise RuntimeError('Concurrent source change; inspect rollback: '+str(backup))
            if actual != old:
                write(actual,old)
            if swapped:
                inside(TRANSACTION,'restore','/app/build',staged,rollback)
            docker('restart',container)
            helper['wait_health'](container)
            raise
        print('PASS chat-local model controls installed; OWUI healthy; refresh browsers.')
        print('Live-only overlay; build this branch for a durable container image.')


if __name__ == '__main__':
    main()
