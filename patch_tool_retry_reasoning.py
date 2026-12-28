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
        if source.count(NEW_ROUTER) != 1 or not source.endswith(HELPERS):
            raise ValueError('Existing tool retry router differs from v1')
        return source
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
