#!/usr/bin/env python3
"""Install the CI-built UI and three reviewed Python source patches in place."""
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import tarfile
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
reasoning = runpy.run_path(str(ROOT / 'patch_tool_retry_reasoning.py'))
ui = runpy.run_path(str(ROOT / 'patch_tool_retry_ui.py'))
helper = runpy.run_path(str(ROOT / 'ops/hotfix-call-tool-brackets.py'))
PATHS = (reasoning['MIDDLEWARE'], reasoning['ROUTER'], ui['API'])
UPSTREAM = 'f8e9e6cef585b4bb83029d717ac4bef47ddb2a28'
MARKER = b'Save retry settings'


def unpack(artifact, destination, revision):
    manifest = json.loads((artifact / 'manifest.json').read_text())
    archive = artifact / 'frontend.tar.gz'
    if manifest.get('revision') != revision or manifest.get('upstream') != UPSTREAM:
        raise ValueError('Artifact revision does not match this checkout')
    with archive.open('rb') as f:
        digest = hashlib.file_digest(f, 'sha256').hexdigest()
    if digest != manifest.get('sha256'):
        raise ValueError('Artifact SHA256 mismatch')
    with tarfile.open(archive, 'r:gz') as tar:
        seen = set()
        for member in tar.getmembers():
            path = Path(member.name)
            if (path.is_absolute() or '..' in path.parts or not path.parts or path.parts[0] != 'build'
                    or not (member.isfile() or member.isdir()) or path in seen):
                raise ValueError('Unsafe archive member')
            seen.add(path)
        # No links, special files, duplicate paths or traversal; destination is private.
        tar.extractall(destination, filter="data")
    build = destination / 'build'
    if not (build / 'index.html').is_file() or not (build / '_app').is_dir():
        raise ValueError('Incomplete frontend bundle')
    if not any(MARKER in p.read_bytes() for p in (build / '_app').rglob('*.js')):
        raise ValueError('Tool retry UI missing from compiled bundle')
    return build


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifact-dir', required=True, type=Path)
    parser.add_argument('--container', default='open-webui')
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    revision = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip()
    docker = helper['docker']
    container = args.container
    def read():
        return {p: docker('exec', '-u', '0', container, 'cat', '/app/' + p,
                          stdout=subprocess.PIPE).stdout.decode() for p in PATHS}
    def write(before, after):
        helper['write_sources'](container, {'/app/' + p: s for p,s in before.items()},
                                {'/app/' + p: s for p,s in after.items()})
    def inside(code, *values):
        return docker('exec', '-u', '0', container, 'python', '-c', code, *values)
    label = docker('inspect', '--format', '{{ index .Config.Labels "org.tethys.openwebui.revision" }}',
                   container, stdout=subprocess.PIPE).stdout.decode().strip()
    if label != UPSTREAM:
        raise ValueError('Running container is not the pinned Community upstream; refusing to replace frontend')
    old = read()
    new = reasoning['plan'](old)
    new[ui['API']] = ui['patch_api'](old[ui['API']])
    compile(new[ui['API']], ui['API'], 'exec')
    with tempfile.TemporaryDirectory(prefix='tethys-retry-ui-') as temp:
        build = unpack(args.artifact_dir, Path(temp), revision)
        inside("from pathlib import Path; p=Path('/app/build'); assert p.is_dir() and not p.is_symlink() and (p/'index.html').is_file()")
        if args.check:
            print('PASS artifact, pinned Community container and backend source compatibility')
            return
        if not helper['healthy'](container):
            raise RuntimeError('Existing OWUI unhealthy; refusing restart.')
        state = Path.home() / '.local/state/tethys-tool-retry-ui'
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        backup = Path(tempfile.mkdtemp(prefix='owui-', dir=state))
        for p, content in old.items():
            dest = backup / Path(p).name
            dest.write_text(content)
            dest.chmod(0o600)
        suffix = uuid.uuid4().hex[:12]
        staged = '/app/build.tethys-next-' + suffix
        rollback = '/app/build.tethys-rollback-' + suffix
        (backup/'frontend-rollback-path').write_text(rollback+'\n')
        (backup/'revision').write_text(revision+'\n')
        print('Backend rollback:', backup, 'Frontend rollback:', rollback, flush=True)
        # Stage a complete bundle without merging/overwriting the active assets.
        docker('cp', str(build), container+':'+staged)
        inside("from pathlib import Path;import sys;p=Path(sys.argv[1]);assert (p/'index.html').is_file() and (p/'_app').is_dir()", staged)
        swapped = False
        try:
            write(old, new)
            if read() != new:
                raise RuntimeError('Backend verification failed')
            inside("""import os,sys
active='/app/build'; staged,rollback=sys.argv[1:]
assert not os.path.exists(rollback)
os.rename(active,rollback)
try:
    os.rename(staged,active)
except BaseException:
    os.rename(rollback,active)
    raise
""", staged, rollback)
            swapped = True
            docker('restart', container)
            helper['wait_health'](container)
            if read() != new:
                raise RuntimeError('Backend drift during restart')
            # The route must exist and deny unauthenticated access.
            inside("""import urllib.request,urllib.error
assert urllib.request.urlopen('http://127.0.0.1:8080/',timeout=10).status==200
try:
    urllib.request.urlopen('http://127.0.0.1:8080/api/v1/configs/tethys/tool-retry',timeout=10)
except urllib.error.HTTPError as ex:
    assert ex.code in (401,403),ex.code
else:
    raise RuntimeError('Unauthenticated admin route unexpectedly accessible')
""")
        except Exception:
            actual = read()
            if any(actual[p] not in (old[p], new[p]) for p in PATHS):
                raise RuntimeError('Concurrent backend source change; review ' + str(backup))
            write(actual, old)
            if swapped:
                inside("""import os,sys
old,failed=sys.argv[1:]
os.rename('/app/build',failed)
try:
    os.rename(old,'/app/build')
except BaseException:
    os.rename(failed,'/app/build')
    raise
""", rollback, staged)
            docker('restart', container)
            helper['wait_health'](container)
            raise
        print('PASS tool retry UI installed; OWUI healthy; hard-refresh the browser.')
        print('Live-only update; retained rollback bundle. Rebuild branch for a persistent image.')


if __name__ == '__main__':
    main()
