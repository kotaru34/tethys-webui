#!/usr/bin/env python3
"""Temporary NInfer 0.25 Flash-Next MTP isolation; runtime systemd override only."""
import argparse
import json
import os
from pathlib import Path
import pwd
import re
import shlex
import shutil
import signal
import subprocess as sp
import tempfile
import time
import urllib.request

STACK = ('ninfer.service', 'ninfer-nvml-helper.service', 'ninfer-power-proxy.service')
GUARD = 'tethys-power-guard.timer'
UNIT = Path('/etc/systemd/system/ninfer.service')
DROP = Path('/run/systemd/system/ninfer.service.d/99-tethys-mtp-ab.conf')
RECOVERY = Path('/run/tethys-power-guard/recovery.json')
GIB = 1024**3
MIB = 1024**2
VALUE_FLAGS = {'--draft-tokens', '--mtp-draft-vocab'}
SWITCH_FLAGS = {'--mtp-joint-acceptance', '--mtp-staged-drafts', '--mtp-constrained',
                '--gdn-async-commit'}


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def out(*args):
    return sp.check_output(args, text=True).strip()


def run(*args, timeout=300):
    sp.run(args, check=True, timeout=timeout)


def getprop(unit, key):
    return out('systemctl', 'show', '-p', key, '--value', unit)


def check_stack():
    require(all(getprop(u, 'ActiveState') == 'active' for u in (*STACK, GUARD)),
            'Incomplete guarded power stack')
    require(not RECOVERY.exists(), 'Guard recovery in progress or latched; resolve it first')


def pid():
    return int(getprop(STACK[0], 'MainPID'))


def argv(p):
    require(p > 0, 'No live NInfer process')
    return [os.fsdecode(x) for x in (Path('/proc')/str(p)/'cmdline').read_bytes().split(b'\0') if x]


def api(path):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open('http://127.0.0.1:8081'+path, timeout=5) as r:
        return json.load(r)


def idle(load):
    req = load['requests']
    return all(req.get(k, 0) == 0 for k in ('running', 'waiting', 'admitted', 'queue_total',
        'materializing', 'replaying', 'paused', 'prefilling', 'decode_ready'))


def unit_args(text):
    lines = [x for x in text.splitlines() if x.startswith('ExecStart=')]
    require(len(lines) == 1 and lines[0].startswith('ExecStart=:'), 'Unexpected direct ExecStart format')
    return shlex.split(lines[0][len('ExecStart=:'):])


def val(args, key):
    require(args.count(key) == 1 and args.index(key)+1 < len(args), 'Missing/duplicate '+key)
    return args[args.index(key)+1]


def plan(args):
    """Refuse any unreviewed speculative flags instead of guessing at their grammar."""
    require(val(args, '--spec') == 'mtp' and val(args, '--draft-tokens') == '7',
            'Expected the reviewed seven-draft MTP profile')
    require(val(args, '--mtp-draft-vocab') == 'off', 'Unreviewed MTP vocab profile')
    for key in SWITCH_FLAGS:
        require(args.count(key) == 1, 'Expected exactly one '+key)
    for k,v in (('--max-concurrency','2'), ('--prefill-chunk','4096'), ('--prefill-cpu-share','0')):
        require(val(args,k) == v, 'Unexpected '+k)
    require(not any(a == '--config' or a.startswith('--config=') for a in args), 'Config-driven argv not reviewed')
    require(not any(a in ('--lm-head-draft','--relaxed-drafting') or
        (a.startswith(('--mtp-', '--draft-', '--gdn-', '--ngram-draft', '--ngram-prefetch',
                       '--adaptive-draft', '--cpu-verify-', '--dspark')) and a not in VALUE_FLAGS | SWITCH_FLAGS)
        for a in args), 'Unreviewed speculation-related argument')
    original = Path(val(args,'--context-store'))
    require(original.is_absolute() and original.name and '..' not in original.parts,
            'Expected an absolute context-store directory')
    trial = original.with_name(original.name+'.tethys-mtp-ab')
    new = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == '--spec':
            new += [a,'none']
            i += 2
        elif a in VALUE_FLAGS:
            i += 2
        elif a in SWITCH_FLAGS:
            i += 1
        elif a == '--context-store':
            new += [a,str(trial)]
            i += 2
        else:
            new.append(a)
            i += 1
    return new, original, trial


def quote_systemd(s):
    # ':' disables environment expansion; '%' must still be escaped for specifiers.
    require(not any(ord(c) < 32 for c in s), 'Control byte in service argv')
    return '"' + s.replace('\\','\\\\').replace('"','\\"').replace('%','%%') + '"'


def render(args):
    return ('# Tethys temporary MTP A/B v1\n[Service]\nExecStart=\nExecStart=:'
            + ' '.join(quote_systemd(x) for x in args)+'\n').encode()


def put(data):
    require(not DROP.parent.is_symlink() and not DROP.is_symlink(), 'Unsafe override path')
    DROP.parent.mkdir(parents=True, exist_ok=True)
    fd,p = tempfile.mkstemp(prefix='.mtp-ab-',dir=DROP.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            os.fchmod(f.fileno(),0o600)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(p,DROP)
    finally:
        if os.path.exists(p):
            os.unlink(p)


def wait_ready(expected, version, executable, capacity):
    deadline = time.monotonic()+660
    since = None
    last = 0
    while time.monotonic() < deadline:
        now = time.monotonic()
        require(not RECOVERY.exists(), 'Guard intervened during startup; inspect incident')
        try:
            p = pid()
            if p > 0 and argv(p) == expected and (Path('/proc')/str(p)/'exe').resolve() == executable:
                health,load = api('/health'),api('/v1/load')
                if (health.get('version') == version and health.get('status') == 'ok'
                        and load.get('model') == 'Qwen3.8-Flash-Next'):
                    cap = load['capacity']
                    # Preserve context/concurrency/tier policy, not the MTP-dependent state slot count.
                    for k in ('max_concurrency','max_context','kv_capacity_tokens'):
                        if k in capacity:
                            require(cap.get(k)==capacity[k], 'Unexpected capacity change: '+k)
                    if 'host_context_bytes' in capacity:
                        require(abs(cap['host_context_bytes']-capacity['host_context_bytes']) <= 2*MIB,
                                'Unexpected host-context capacity change')
                    if since is None:
                        since = now
                        print('HTTP_HEALTHY',json.dumps(cap),flush=True)
                    if now-since >= 35:
                        check_stack()
                        return
                else:
                    since = None
            else:
                since = None
        except (OSError,ValueError,KeyError):
            since = None
        if now>=last:
            print('STARTUP_WAIT',flush=True)
            last=now+30
        time.sleep(2)
    raise RuntimeError('NInfer readiness or effective argv verification timed out')


def scratch_bytes(p, root):
    best=0
    for fd in (Path('/proc')/str(p)/'fd').iterdir():
        try:
            if '.tier (deleted)' in os.readlink(fd) and str(root)+'/' in os.readlink(fd):
                best=max(best,fd.stat().st_blocks*512)
        except OSError:
            pass
    return best


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--check', action='store_true')
    action.add_argument('--apply', action='store_true')
    action.add_argument('--restore', action='store_true')
    a = parser.parse_args()
    require(os.geteuid()==0 and os.environ.get('SUDO_USER') not in (None,'root'), 'Run via sudo as service owner')
    owner = pwd.getpwnam(os.environ['SUDO_USER'])
    require(getprop(STACK[0],'User')==owner.pw_name, 'Wrong NInfer service owner')
    require(getprop(STACK[0],'FragmentPath')==str(UNIT) and not UNIT.is_symlink(), 'Unexpected base service')
    check_stack()
    require(not DROP.is_symlink(), 'Unsafe override symlink')
    p = pid()
    base = unit_args(UNIT.read_text())
    target, original, trial = plan(base)
    override = render(target)
    current = DROP.exists()
    if current:
        require(DROP.read_bytes()==override, 'Override differs from reviewed plan; inspect manually')
    expect = target if current else base
    exe = (Path('/proc')/str(p)/'exe').resolve()
    require(exe==Path(base[0]).resolve() and argv(p)==expect, 'Live argv differs from expected direct unit')
    health,load=api('/health'),api('/v1/load')
    version=health.get('version','')
    require(re.fullmatch(r'0\.25\.0-rtx3090\+0210032[0-9a-f]*',version) is not None, 'Unreviewed NInfer version: '+str(version))
    require(load.get('model')=='Qwen3.8-Flash-Next', 'Wrong model')
    require(health.get('status')=='ok', 'Engine not healthy')
    print('MODE', 'MTP_OFF_TRIAL' if current else 'MTP_7', 'VERSION',version,flush=True)
    print('PLAN: --spec none; remove draft tokens and MTP/GDN-only flags; separate checkpoint store; base unit untouched',flush=True)
    if a.check:
        print('CHECK_PASS', 'IDLE' if idle(load) else 'BUSY (stop tasks before applying)',flush=True)
        return
    desired=not a.restore
    if current==desired:
        print('ALREADY_IN_REQUESTED_MODE',flush=True)
        return
    require(idle(load), 'Stop new requests and wait for idle before switching')
    # Separate store prevents incompatible geometry from evicting normal persistent checkpoints.
    if desired:
        require(original.is_dir() and not original.is_symlink(), 'Original context store missing/unsafe')
        require(not trial.is_symlink() and (not trial.exists() or trial.is_dir()), 'Unsafe trial store')
        disk=Path(val(base,'--context-nvme-dir'))
        require(disk.is_dir(), 'Missing NVMe scratch directory')
        nvme=int(val(base,'--context-nvme-mib'))*MIB
        store=int(val(base,'--context-store-max-gib'))*GIB
        same_fs=original.stat().st_dev==disk.stat().st_dev
        free=shutil.disk_usage(disk).free+scratch_bytes(p,disk)
        require(free >= 2*nvme+(store if same_fs else 0), 'Insufficient disk headroom for trial store and NVMe tier')
        if not same_fs:
            require(shutil.disk_usage(original).free>=store, 'Insufficient space for trial store')
    if not idle(api('/v1/load')) or pid()!=p or argv(p)!=expect:
        raise RuntimeError('Live state changed; retry when idle')
    def abort(signum, frame):
        raise KeyboardInterrupt('signal '+str(signum))
    for sig in (signal.SIGTERM,signal.SIGHUP):
        signal.signal(sig,abort)
    print('Switching entire managed inference stack; volatile checkpoints will be lost',flush=True)
    try:
        run('systemctl','stop',*STACK)
        if desired:
            # No explicit removal of either store, even on restore.
            if not trial.exists():
                trial.mkdir(mode=0o700)
                os.chown(trial,owner.pw_uid,owner.pw_gid)
            require(trial.stat().st_uid==owner.pw_uid,'Unexpected trial store owner')
            put(override)
        else:
            DROP.unlink()
        run('systemctl','daemon-reload')
        run('systemctl','start',*STACK)
        wait_ready(target if desired else base,version,exe,load['capacity'])
        print('MTP_AB_PASS', 'MTP_OFF_TRIAL' if desired else 'MTP_7_RESTORED',flush=True)
    except BaseException:
        print('SWITCH_FAILED; restoring prior runtime configuration',flush=True)
        run('systemctl','stop',*STACK)
        if current:
            put(override)
        elif DROP.exists() and DROP.read_bytes()==override:
            DROP.unlink()
        run('systemctl','daemon-reload')
        if RECOVERY.exists():
            print('Guard recovery/latch present: prior config restored, stack left stopped for inspection',flush=True)
        else:
            run('systemctl','start',*STACK)
            wait_ready(expect,version,exe,load['capacity'])
            print('ROLLBACK_PASS',flush=True)
        raise


if __name__=='__main__':
    main()
