#!/usr/bin/env python3
"""Opt-in, chat-scoped, time-limited provider request tracing, without content logging."""
import argparse
import ast
import importlib.util
import json
from pathlib import Path
import tempfile
import time

ROUTER = '/app/backend/open_webui/routers/openai.py'
CONTROL = '/tmp/tethys-context-trace.json'
MARKER = '# Tethys context trace v2'
TRACE = '''
    # Tethys context trace v2
    def _tethys_context_probe(body, stage, wire=None):
        try:
            import hashlib as _hashlib
            import json as _json
            import time as _time
            import unicodedata as _unicode
            from pathlib import Path as _Path
            if user.role != 'admin':
                return
            _meta = form_data.get('metadata') or {}
            _control = _json.loads(_Path('/tmp/tethys-context-trace.json').read_text())
            if not _meta.get('chat_id') or _meta.get('chat_id') != _control.get('chat_id'):
                return
            if not _time.time() < _control.get('expires_at', 0):
                return

            def _digest(value):
                return _hashlib.sha256(str(value).encode('utf-8', 'surrogatepass')).hexdigest()[:16]

            def _signature(value):
                if isinstance(value, str):
                    _s = ' '.join(_unicode.normalize('NFKC', value).casefold().split())
                    _patterns = (
                        ('приведи пример', 'явный вызов через call_tool', 'прямой вызов', 'невозможен или менее точен'),
                        ('for which tasks', 'call_tool actually more accurate', 'direct call', 'give one concrete example'),
                        ('продолжим', 'с чем именно был связан твой предыдущий провал', 'формулировкой ответа', 'как ты выбирал инструмент'),
                    )
                    return any(w[1] in _s and sum(x in _s for x in w) >= 3 for w in _patterns)
                if isinstance(value, list):
                    return any(_signature(x) for x in value)
                if isinstance(value, dict):
                    return any(_signature(v) for k, v in value.items()
                               if k not in ('image_url', 'url', 'files', 'embeds'))
                return False

            _items = body.get('messages', body.get('input', []))
            if not isinstance(_items, list):
                _items = []
            _roles = []
            _hits = []
            _users = []
            _summary = 0
            for _i, _m in enumerate(_items):
                if not isinstance(_m, dict):
                    continue
                _r = _m.get('role')
                _r = _r if _r in ('system','developer','user','assistant','tool') else 'other'
                _roles.append(_r)
                _c = _m.get('content')
                if _r == 'user':
                    _users.append(_digest(_json.dumps(_c, sort_keys=True, ensure_ascii=True)))
                if _r == 'system' and isinstance(_c, str) and '[CONVERSATION SUMMARY]' in _c:
                    _summary += 1
                if _signature(_m):
                    _hits.append({'index': _i, 'role': _r, 'content': _signature(_c)})
            _event = {
                'stage': stage, 'request': _tethys_probe_id,
                'chat': _digest(_meta['chat_id']),
                'message': _digest(_meta.get('message_id') or _meta.get('assistant_message_id')),
                'task': bool(_meta.get('task')), 'message_count': len(_items),
                'role_counts': {r: _roles.count(r) for r in sorted(set(_roles))},
                'tail_roles': _roles[-16:], 'user_fingerprints': _users[-8:],
                'signature_hits': _hits, 'tools_signature': _signature(body.get('tools')),
                'summary_messages': _summary,
                'cache_key': _digest(body['prompt_cache_key']) if body.get('prompt_cache_key') else None,
                'previous_response_id': bool(body.get('previous_response_id')),
                'continue_final_message': body.get('continue_final_message') is True,
                'add_generation_prompt_false': body.get('add_generation_prompt') is False,
                'wire_sha256': _hashlib.sha256(wire.encode() if isinstance(wire, str) else wire).hexdigest()
                               if isinstance(wire, (str, bytes)) else None,
            }
            log.warning('TETHYS_CONTEXT_TRACE %s', _json.dumps(_event, ensure_ascii=True))
            return True
        except Exception:
            # Diagnostics must not change provider behaviour or leak exception input.
            return

    import uuid as _tethys_probe_uuid
    _tethys_probe_id = _tethys_probe_uuid.uuid4().hex
    _tethys_trace_active = _tethys_context_probe(form_data, 'router_entry')
'''
OUT = "    payload = JSONCodec.dumps(payload)\n"
HOOK = """    payload = JSONCodec.dumps(payload)
    try:
        if _tethys_trace_active:
            _tethys_context_probe(JSONCodec.loads(payload), 'provider_wire', payload)
    except Exception:
        pass
"""


RESPONSE_ANCHOR = "        # Check if response is SSE\n"
RESPONSE_HOOK = """        if _tethys_trace_active:
            try:
                import hashlib as _trace_hashlib
                import json as _trace_json
                _provider_request = r.headers.get('x-request-id')
                log.warning('TETHYS_CONTEXT_TRACE %s', _trace_json.dumps({
                    'stage': 'provider_response_headers', 'request': _tethys_probe_id,
                    'provider_request': _trace_hashlib.sha256(_provider_request.encode()).hexdigest()[:16]
                                        if _provider_request else None,
                    'http_status': r.status,
                }))
            except Exception:
                pass

        # Check if response is SSE
"""


def patch(source):
    nodes = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.AsyncFunctionDef)
             and n.name == 'generate_chat_completion']
    if len(nodes) != 1:
        raise ValueError('Expected exactly one provider router')
    n = nodes[0]
    lines = source.splitlines(keepends=True)
    part = ''.join(lines[n.lineno-1:n.end_lineno])
    if MARKER in part:
        if part.count(TRACE) != 1 or part.count(HOOK) != 1 or part.count(RESPONSE_HOOK) != 1:
            raise ValueError('Existing trace differs from reviewed source')
        return source
    if '# Tethys context trace v1' in part:
        raise ValueError('Prior trace V1 installed; restore its saved router backup before V2')
    anchor = '    payload = {**form_data}\n'
    if part.count(anchor) != 1 or part.count(OUT) != 1 or part.count(RESPONSE_ANCHOR) != 1:
        raise ValueError('Incompatible router source; no change')
    part = part.replace(anchor, TRACE + '\n' + anchor, 1).replace(OUT, HOOK, 1).replace(RESPONSE_ANCHOR, RESPONSE_HOOK, 1)
    result = ''.join(lines[:n.lineno-1]) + part + ''.join(lines[n.end_lineno:])
    ast.parse(result)
    return result


def helper():
    spec = importlib.util.spec_from_file_location('hotfix_helpers', Path(__file__).with_name('hotfix-call-tool-brackets.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--container', default='open-webui')
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--check', action='store_true')
    action.add_argument('--install', action='store_true', help='Restarts OWUI; stop active tasks first')
    action.add_argument('--arm', metavar='CHAT_ID')
    action.add_argument('--disarm', action='store_true')
    parser.add_argument('--minutes', type=int, default=120)
    args = parser.parse_args()
    h = helper()
    c = args.container
    if args.disarm:
        h.docker('exec', c, 'python', '-c', 'from pathlib import Path; Path("/tmp/tethys-context-trace.json").unlink(missing_ok=True)')
        print('PASS trace disarmed')
        return
    def read():
        import subprocess
        return h.docker('exec', '-u', '0', c, 'cat', ROUTER, stdout=subprocess.PIPE).stdout.decode()
    old = read()
    new = patch(old)
    if args.check:
        print('PASS provider router compatibility; ' + ('installed' if old == new else 'patch applicable'))
        return
    if args.arm:
        if old != new:
            parser.error('Install tracing first, after stopping active tasks')
        if not 1 <= args.minutes <= 240 or not 1 <= len(args.arm) <= 128:
            parser.error('Invalid chat ID or duration (1..240 minutes)')
        code = """import json,os,sys,tempfile
fd,p=tempfile.mkstemp(prefix='tethys-trace-',dir='/tmp')
with os.fdopen(fd,'w') as f: json.dump(json.loads(sys.argv[1]),f)
os.replace(p,'/tmp/tethys-context-trace.json')"""
        h.docker('exec', c, 'python', '-c', code, json.dumps({'chat_id': args.arm, 'expires_at': time.time()+args.minutes*60}))
        print('PASS trace armed for selected admin chat; expires in', args.minutes, 'minutes')
        return
    if old == new:
        print('Already installed; no restart')
        return
    if not h.healthy(c):
        raise RuntimeError('OWUI unhealthy; refusing to modify')
    root = Path.home()/'.local/state/tethys-context-trace'
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    backup = Path(tempfile.mkdtemp(prefix='owui-', dir=root))/'openai.py'
    backup.write_text(old)
    backup.chmod(0o600)
    print('Source rollback:', backup, flush=True)
    h.write_sources(c, {ROUTER: old}, {ROUTER: new})
    try:
        if read() != new:
            raise RuntimeError('Source verification failed')
        h.docker('restart', c)
        h.wait_health(c)
        if read() != new:
            raise RuntimeError('Source verification after restart failed')
    except BaseException:
        h.write_sources(c, {ROUTER: new}, {ROUTER: old})
        h.docker('restart', c)
        h.wait_health(c)
        raise
    print('PASS trace installed, OWUI healthy; disabled until --arm')


if __name__ == '__main__':
    main()
