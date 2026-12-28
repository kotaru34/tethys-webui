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
TRIAL_CONFIG = DROP.with_suffix('.json')
RECOVERY = Path('/run/tethys-power-guard/recovery.json')
GIB = 1024**3
MIB = 1024**2
# Reviewed against src/serve/serve_options.cpp at NInfer 0210032.
REQUIRED_SWITCH_FLAGS = {'--mtp-joint-acceptance', '--mtp-staged-drafts',
                         '--mtp-constrained', '--gdn-async-commit'}
VALUE_FLAGS = {'--draft-tokens', '--mtp-draft-vocab', '--draft-model',
               '--dspark-window', '--draft-min-p', '--dspark-adaptive',
               '--ngram-draft-tokens', '--mtp-batch-drafts', '--adaptive-draft-tokens',
               '--ngram-min-match', '--draft-context-rows', '--cpu-verify-workers'}
SWITCH_FLAGS = REQUIRED_SWITCH_FLAGS | {'--no-mtp-constrained', '--mtp-rows-verify',
               '--ngram-prefetch', '--cpu-verify-misses', '--lm-head-draft', '--mtp-experts-q4'}
OPTIONAL_VALUE_FLAGS = {'--relaxed-drafting'}
# These are core model/decode settings, not speculative-only options.
KEEP_FLAGS = {'--gdn-head-map', '--gdn-state-fp16', '--ngram-flag-wait',
              '--ngram-volume', '--ngram-keepalive-ms', '--ngram-ram-mib'}
REMOVE_FLAGS = VALUE_FLAGS | SWITCH_FLAGS | OPTIONAL_VALUE_FLAGS
RELATED_PREFIXES = ('--mtp-', '--no-mtp-', '--draft-', '--gdn-', '--ngram-',
                    '--adaptive-draft', '--cpu-verify-', '--dspark',
                    '--lm-head-draft', '--relaxed-drafting')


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


def val(args, key, merged=False):
    indices = [i for i,a in enumerate(args) if a==key]
    require(indices and (merged or len(indices)==1) and indices[-1]+1 < len(args), 'Missing/duplicate '+key)
    return args[indices[-1]+1]


def plan(args, merged=False):
    """Refuse any unreviewed speculative flags instead of guessing at their grammar."""
    require(val(args, '--spec', merged) == 'mtp' and val(args, '--draft-tokens', merged) == '7',
            'Expected the reviewed seven-draft MTP profile')
    require(val(args, '--mtp-draft-vocab', merged) == 'off', 'Unreviewed MTP vocab profile')
    for key in REQUIRED_SWITCH_FLAGS:
        require(args.count(key) >= 1 if merged else args.count(key)==1, 'Expected '+key)
    for k,v in (('--max-concurrency','2'), ('--prefill-chunk','4096'), ('--prefill-cpu-share','0')):
        require(val(args,k,merged) == v, 'Unexpected '+k)
    require(not any(a == '--config' or a.startswith('--config=') for a in args), 'Config-driven argv not reviewed')
    unknown = {a for a in args if a.startswith(RELATED_PREFIXES)
               and a not in REMOVE_FLAGS | KEEP_FLAGS}
    require(not unknown, 'Unreviewed speculation-related option(s): ' +
            ', '.join(sorted(a.split('=',1)[0] if re.fullmatch(r'--[a-z][a-z0-9-]{0,80}(?:=.*)?',a)
                             else '<unrecognized option syntax>' for a in unknown)))
    if '--speed' in args:
        require(val(args,'--speed',merged) != 'fast', '--speed fast can reenable speculation')
    require('--no-mtp-constrained' not in args or
            max(i for i,a in enumerate(args) if a in ('--mtp-constrained','--no-mtp-constrained'))
            == max(i for i,a in enumerate(args) if a=='--mtp-constrained'),
            'Effective MTP constrained profile differs')
    require(not any(k in args for k in ('--context-store-peer','--context-store-s3-endpoint',
                                        '--context-store-s3-bucket')),
            'Remote checkpoint store not isolated by trial path')
    original = Path(val(args,'--context-store',merged))
    require(original.is_absolute() and original.name and '..' not in original.parts,
            'Expected an absolute context-store directory')
    trial = original.with_name(original.name+'.tethys-mtp-ab')
    return rewrite(args, trial), original, trial


def rewrite(args, trial):
    new = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == '--spec':
            new += [a,'none']
            i += 2
        elif a in VALUE_FLAGS:
            require(i+1 < len(args) and not args[i+1].startswith('--'), 'Missing value for '+a)
            i += 2
        elif a in OPTIONAL_VALUE_FLAGS:
            i += 1
            if i < len(args) and re.match(r'^[+-]?[0-9.]',args[i]):
                require(re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?',args[i])
                        and 0 <= float(args[i]) <= 1, 'Invalid optional probability for '+a)
                i += 1
        elif a in SWITCH_FLAGS:
            i += 1
        elif a == '--context-store':
            new += [a,str(trial)]
            i += 2
        else:
            new.append(a)
            i += 1
    return new


def unique_object(pairs):
    result = {}
    for key,value in pairs:
        require(key not in result, 'Duplicate JSON config key: '+key)
        result[key]=value
    return result


def config_words(config):
    require(isinstance(config,dict), 'Config must be a JSON object')
    words=[]
    for key,value in config.items():
        require(isinstance(key,str) and key and not key.startswith('-') and key not in ('api-key','config'),
                'Unreviewed config key')
        flag='--'+key
        if type(value) is bool:
            if value:
                words.append(flag)
        elif isinstance(value,list):
            require(key in ('graft','lora','allowed-host','context-store-peer'), 'Unreviewed array option')
            for item in value:
                require(type(item) in (str,int,float), 'Unreviewed array item')
                words.extend((flag,word(item)))
        else:
            require(type(value) in (str,int,float),'Unreviewed config value type')
            words.extend((flag,word(value)))
    return words


def word(value):
    if type(value) is float and value.is_integer() and abs(value)<2**53:
        return str(int(value))
    return value if isinstance(value,str) else json.dumps(value,allow_nan=False)


def plan_with_config(args, config, target_path):
    require(args.count('--config')==1, 'Expected exactly one --config FILE')
    pos=args.index('--config')
    require(pos+1<len(args), 'Missing config path')
    cli=args[:pos]+args[pos+2:]
    # NInfer reads ordered JSON options first, then CLI, so last scalar wins.
    effective=config_words(config)+cli
    _,original,trial=plan(effective,merged=True)
    target= rewrite(cli,trial)
    target.extend(('--config',str(target_path)))
    if '--spec' not in target:
        target.extend(('--spec','none'))
    new_config=dict(config)
    for flag in REMOVE_FLAGS:
        new_config.pop(flag[2:],None)
    if 'spec' in new_config:
        new_config['spec']='none'
    if 'context-store' in new_config:
        new_config['context-store']=str(trial)
    # The copied config retains all other flags, including ordered repeatable arrays.
    return target,original,trial,new_config,effective


def quote_systemd(s):
    # ':' disables environment expansion; '%' must still be escaped for specifiers.
    require(not any(ord(c) < 32 for c in s), 'Control byte in service argv')
    return '"' + s.replace('\\','\\\\').replace('"','\\"').replace('%','%%') + '"'


def render(args):
    return ('# Tethys temporary MTP A/B v1\n[Service]\nExecStart=\nExecStart=:'
            + ' '.join(quote_systemd(x) for x in args)+'\n').encode()


def put(data, path=DROP, owner=None):
    require(not path.parent.is_symlink() and not path.is_symlink(), 'Unsafe override path')
    path.parent.mkdir(parents=True, exist_ok=True)
    fd,p = tempfile.mkstemp(prefix='.mtp-ab-',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            os.fchmod(f.fileno(),0o600)
            if owner is not None:
                os.fchown(f.fileno(),owner.pw_uid,owner.pw_gid)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(p,path)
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
    config_bytes=None
    config_source=None
    source_bytes=None
    if '--config' in base:
        config_source=Path(val(base,'--config'))
        if not config_source.is_absolute():
            config_source=(Path('/proc')/str(p)/'cwd'/config_source).resolve()
        source_bytes=config_source.read_bytes()
        config=json.loads(source_bytes,object_pairs_hook=unique_object)
        target,original,trial,new_config,effective=plan_with_config(base,config,TRIAL_CONFIG)
        config_bytes=(json.dumps(new_config,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode()
    else:
        target,original,trial=plan(base)
        effective=base
    override = render(target)
    current = DROP.exists()
    if current:
        require(DROP.read_bytes()==override, 'Override differs from reviewed plan; inspect manually')
        if config_bytes is not None:
            require(not TRIAL_CONFIG.is_symlink() and TRIAL_CONFIG.read_bytes()==config_bytes,
                    'Trial config differs from reviewed plan')
    elif config_bytes is not None:
        require(not TRIAL_CONFIG.exists() and not TRIAL_CONFIG.is_symlink(), 'Stale trial config; inspect manually')
    expect = target if current else base
    exe = (Path('/proc')/str(p)/'exe').resolve()
    require(exe==Path(base[0]).resolve() and argv(p)==expect, 'Live argv differs from expected direct unit')
    health,load=api('/health'),api('/v1/load')
    version=health.get('version','')
    require(re.fullmatch(r'0\.25\.0-rtx3090\+0210032[0-9a-f]*',version) is not None, 'Unreviewed NInfer version: '+str(version))
    require(load.get('model')=='Qwen3.8-Flash-Next', 'Wrong model')
    require(health.get('status')=='ok', 'Engine not healthy')
    print('MODE', 'MTP_OFF_TRIAL' if current else 'MTP_7', 'VERSION',version,flush=True)
    print('PLAN: --spec none; remove speculative-only flags; preserve core GDN/ngram options; separate checkpoint store; base unit untouched',flush=True)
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
        disk=Path(val(effective,'--context-nvme-dir',True))
        require(disk.is_dir(), 'Missing NVMe scratch directory')
        nvme=int(val(effective,'--context-nvme-mib',True))*MIB
        store=int(val(effective,'--context-store-max-gib',True))*GIB
        same_fs=original.stat().st_dev==disk.stat().st_dev
        free=shutil.disk_usage(disk).free+scratch_bytes(p,disk)
        require(free >= 2*nvme+(store if same_fs else 0), 'Insufficient disk headroom for trial store and NVMe tier')
        if not same_fs:
            require(shutil.disk_usage(original).free>=store, 'Insufficient space for trial store')
    if config_source is not None:
        require(config_source.read_bytes()==source_bytes,'Original config changed during preflight')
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
            if config_bytes is not None:
                put(config_bytes,TRIAL_CONFIG,owner)
            put(override)
        else:
            DROP.unlink()
            if config_bytes is not None:
                TRIAL_CONFIG.unlink()
        run('systemctl','daemon-reload')
        run('systemctl','start',*STACK)
        wait_ready(target if desired else base,version,exe,load['capacity'])
        print('MTP_AB_PASS', 'MTP_OFF_TRIAL' if desired else 'MTP_7_RESTORED',flush=True)
    except BaseException:
        print('SWITCH_FAILED; restoring prior runtime configuration',flush=True)
        run('systemctl','stop',*STACK)
        if current:
            if config_bytes is not None:
                put(config_bytes,TRIAL_CONFIG,owner)
            put(override)
        else:
            if DROP.exists() and DROP.read_bytes()==override:
                DROP.unlink()
            if config_bytes is not None and TRIAL_CONFIG.exists() and TRIAL_CONFIG.read_bytes()==config_bytes:
                TRIAL_CONFIG.unlink()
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
