"""One-request NInfer reasoning override for failed native tool rounds."""
import ast
import sys
from pathlib import Path

MIDDLEWARE = 'backend/open_webui/utils/middleware.py'
ROUTER = 'backend/open_webui/routers/openai.py'
MARK = '# Tethys native tool retry reasoning v1'
HELPERS = '''

# Tethys native tool retry reasoning v1
from contextlib import contextmanager as _tethys_contextmanager
from contextvars import ContextVar as _TethysContextVar

_tethys_retry_request = _TethysContextVar('tethys_retry_request', default=None)
_TETHYS_MAX_FAST_RETRIES = 2


def tethys_retry_round(previous, output):
    """Count consecutive failed tool rounds, not assistant text or historical calls."""
    failed = [item for item in output if item.get('type') == 'function_call_output'
              and item.get('status') == 'failed']
    if not failed:
        return 0
    return min(previous + 1, _TETHYS_MAX_FAST_RETRIES + 1)


def tethys_fast_retry(count, output, final_answer_requested, user):
    if (getattr(user, 'role', None) != 'admin' or final_answer_requested
            or not 1 <= count <= _TETHYS_MAX_FAST_RETRIES):
        return False
    # Never encourage repeating a rejected or suppressed action.
    for item in output:
        if item.get('type') != 'function_call_output':
            continue
        if item.get('status') == 'failed':
            for part in item.get('output', []):
                text = str(part.get('text', '')).lower()
                if any(marker in text for marker in (
                    'not approved', 'permission denied', 'access denied', 'not authorized',
                    'tool-call iteration limit', 'retry_disposition', 'do not repeat',
                )):
                    return False
    return True


@_tethys_contextmanager
def tethys_retry_scope(request, enabled):
    token = _tethys_retry_request.set(request if enabled else None)
    try:
        yield
    finally:
        _tethys_retry_request.reset(token)


def tethys_retry_payload(payload):
    # NInfer rejects thinking_budget=0. Remove the budget and use its explicit
    # no-thinking controls instead, keeping the normal completion limit.
    result = {**payload, 'reasoning_effort': 'none', 'enable_thinking': False}
    result.pop('thinking_budget', None)
    kwargs = result.get('chat_template_kwargs')
    if isinstance(kwargs, dict) and 'enable_thinking' in kwargs:
        result['chat_template_kwargs'] = {**kwargs, 'enable_thinking': False}
    return result


async def tethys_maybe_retry_payload(request, payload, metadata, user, url, headers,
                                     *, compatible, supports):
    if (_tethys_retry_request.get() is not request or not compatible
            or getattr(user, 'role', None) != 'admin'
            or (metadata or {}).get('task')):
        return payload
    auth = {k: v for k, v in headers.items() if k.lower() in ('authorization', 'api-key')}
    if not await supports(url, auth):
        return payload
    return tethys_retry_payload(payload)
'''

V1_HELPERS = HELPERS
CONFIG_SOURCE = '''
import json as _tethys_json
from pathlib import Path as _TethysPath

_TETHYS_DEFAULT_RETRY_CONFIG = {
    'scope': 'admins', 'user_ids': [], 'force_after': 3, 'force_mode': 'original',
    'force_budget': 2048,
}
_TETHYS_RETRY_BUDGETS = {'low': 800, 'medium': 2048, 'high': 40960}


def tethys_retry_config_path():
    from open_webui.env import DATA_DIR
    return _TethysPath(DATA_DIR) / 'tethys-tool-retry.json'


def tethys_validate_retry_config(value):
    if not isinstance(value, dict) or set(value) - set(_TETHYS_DEFAULT_RETRY_CONFIG):
        raise ValueError('Invalid tool retry configuration keys')
    config = {**_TETHYS_DEFAULT_RETRY_CONFIG, **value}
    if config['scope'] not in ('off', 'admins', 'all', 'selected'):
        raise ValueError('Invalid scope')
    ids = config['user_ids']
    if not isinstance(ids, list) or not all(isinstance(x, str) and 0 < len(x) <= 128 for x in ids):
        raise ValueError('Invalid user IDs')
    if type(config['force_after']) is not int or not 1 <= config['force_after'] <= 100:
        raise ValueError('force_after must be between 1 and 100')
    if config['force_mode'] not in ('original', 'low', 'medium', 'high', 'custom'):
        raise ValueError('Invalid forced thinking mode')
    if type(config['force_budget']) is not int or not 1 <= config['force_budget'] <= 1000000:
        raise ValueError('force_budget must be a positive integer, up to 1000000')
    config['user_ids'] = list(dict.fromkeys(ids))
    return config


def tethys_load_retry_config():
    path = tethys_retry_config_path()
    try:
        return tethys_validate_retry_config(_tethys_json.loads(path.read_text(encoding='utf-8')))
    except FileNotFoundError:
        return tethys_validate_retry_config({})
    except (OSError, ValueError, TypeError, RecursionError):
        # Fail closed on malformed configuration, never enable community by accident.
        return tethys_validate_retry_config({'scope': 'off'})
'''

HELPERS = '''

# Tethys native tool retry reasoning v1
from contextlib import contextmanager as _tethys_contextmanager
from contextvars import ContextVar as _TethysContextVar

_tethys_retry_request = _TethysContextVar('tethys_retry_request', default=None)
''' + CONFIG_SOURCE + '''

def tethys_retry_round(previous, output):
    """Count consecutive failed tool rounds, not assistant text or historical calls."""
    failed = [item for item in output if item.get('type') == 'function_call_output'
              and item.get('status') == 'failed']
    return min(previous + 1, 100) if failed else 0


def tethys_retry_user_allowed(config, user):
    role = getattr(user, 'role', None)
    if role not in ('admin', 'user') or config['scope'] == 'off':
        return False
    return (role == 'admin' or config['scope'] == 'all'
            or (config['scope'] == 'selected' and getattr(user, 'id', None) in config['user_ids']))


def tethys_fast_retry(count, output, final_answer_requested, user):
    """Return one immutable per-request override; None means the original profile."""
    if final_answer_requested or count < 1:
        return None
    config = tethys_load_retry_config()
    if not tethys_retry_user_allowed(config, user):
        return None
    # Never encourage repeating a rejected or suppressed action.
    for item in output:
        if item.get('type') != 'function_call_output' or item.get('status') != 'failed':
            continue
        for part in item.get('output', []):
            text = str(part.get('text', '')).lower()
            if any(marker in text for marker in (
                'not approved', 'permission denied', 'access denied', 'not authorized',
                'tool-call iteration limit', 'retry_disposition', 'do not repeat',
            )):
                return None
    if count < config['force_after']:
        return ('fast', None)
    mode = config['force_mode']
    if mode == 'original':
        return None
    budget = config['force_budget'] if mode == 'custom' else _TETHYS_RETRY_BUDGETS[mode]
    return ('force', budget)


@_tethys_contextmanager
def tethys_retry_scope(request, decision):
    token = _tethys_retry_request.set((request, decision) if decision else None)
    try:
        yield
    finally:
        _tethys_retry_request.reset(token)


def tethys_retry_payload(payload, decision):
    mode, budget = decision
    enabled = mode == 'force'
    result = {**payload, 'reasoning_effort': 'medium' if enabled else 'none',
              'enable_thinking': enabled}
    if enabled:
        # Keep the original output limits and leave room for actual tool JSON.
        limit = result.get('max_completion_tokens', result.get('max_tokens'))
        if type(limit) is int and limit > 0:
            reserve = min(1024, limit // 2)
            budget = max(1, min(budget, limit - reserve))
        result['thinking_budget'] = budget
    else:
        # NInfer rejects a literal thinking_budget=0.
        result.pop('thinking_budget', None)
    kwargs = result.get('chat_template_kwargs')
    if isinstance(kwargs, dict) and 'enable_thinking' in kwargs:
        result['chat_template_kwargs'] = {**kwargs, 'enable_thinking': enabled}
    return result


async def tethys_maybe_retry_payload(request, payload, metadata, user, url, headers,
                                     *, compatible, supports):
    scoped = _tethys_retry_request.get()
    if (scoped is None or scoped[0] is not request or not compatible
            or (metadata or {}).get('task')
            or not tethys_retry_user_allowed(tethys_load_retry_config(), user)):
        return payload
    auth = {k: v for k, v in headers.items() if k.lower() in ('authorization', 'api-key')}
    if not await supports(url, auth):
        return payload
    return tethys_retry_payload(payload, scoped[1])
'''

OLD_CALL = """                        res = await generate_chat_completion(
                            request,
                            new_form_data,
                            user,
                            bypass_system_prompt=True,
                        )

                        if isinstance(res, StreamingResponse):"""
NEW_CALL = """                        # Tethys native tool retry reasoning v1
                        from open_webui.routers.openai import (
                            tethys_retry_round, tethys_fast_retry, tethys_retry_scope,
                        )
                        tethys_retry_failures = tethys_retry_round(tethys_retry_failures, output)
                        with tethys_retry_scope(
                            request, tethys_fast_retry(tethys_retry_failures, output, final_answer_requested, user)
                        ):
                            res = await generate_chat_completion(
                                request,
                                new_form_data,
                                user,
                                bypass_system_prompt=True,
                            )

                        if isinstance(res, StreamingResponse):"""
CACHE_ANCHOR = """    if not is_responses and not api_config.get('azure') and api_config.get('provider') != 'azure':
        from open_webui.utils.tethys_ninfer_cache import inject
        await inject(payload, metadata, user, url, headers, native_connection=tether_model is None)

"""
STREAM_ANCHOR = "    is_streaming_request = bool(payload.get('stream', False))"
OLD_ROUTER = CACHE_ANCHOR + STREAM_ANCHOR
NEW_ROUTER = CACHE_ANCHOR + """    # Tethys native tool retry reasoning v1
    from open_webui.utils.tethys_ninfer_cache import supports as tethys_ninfer_supports
    payload = await tethys_maybe_retry_payload(
        request, payload, metadata, user, url, headers,
        compatible=not (is_responses or tether_model is not None or api_config.get('azure')
                        or api_config.get('provider') == 'azure' or model.get('pipeline')),
        supports=tethys_ninfer_supports,
    )

""" + STREAM_ANCHOR


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f'Unsupported source anchor ({source.count(old)}): {old[:100]!r}')
    return source.replace(old, new, 1)


def patch_middleware(source):
    if MARK in source:
        if source.count(NEW_CALL) != 1 or source.count('                tethys_retry_failures = 0\n') != 1:
            raise ValueError('Existing tool retry middleware differs from v1')
        return source
    source = replace_once(source, '                tool_call_iterations = 0\n',
                          '                tool_call_iterations = 0\n                tethys_retry_failures = 0\n')
    return replace_once(source, OLD_CALL, NEW_CALL)


def patch_router(source):
    if MARK in source:
        if source.count(NEW_ROUTER) != 1:
            raise ValueError('Existing tool retry router hook differs from reviewed source')
        if source.endswith(HELPERS):
            return source
        if source.endswith(V1_HELPERS):
            return source[:-len(V1_HELPERS)] + HELPERS
        raise ValueError('Existing tool retry helper differs from reviewed versions')
    if 'open_webui.utils.tethys_ninfer_cache import inject' not in source:
        raise ValueError('NInfer cache capability gate missing; install cache lifecycle first')
    return replace_once(source, OLD_ROUTER, NEW_ROUTER) + HELPERS


def plan(sources):
    result = {MIDDLEWARE: patch_middleware(sources[MIDDLEWARE]),
              ROUTER: patch_router(sources[ROUTER])}
    for path, source in result.items():
        ast.parse(source, filename=path)
        compile(source, path, 'exec')
    return result


def apply(root):
    root = Path(root)
    sources = {path: (root / path).read_text() for path in (MIDDLEWARE, ROUTER)}
    for path, source in plan(sources).items():
        if source != sources[path]:
            (root / path).write_text(source)


if __name__ == '__main__':
    apply(sys.argv[1])
