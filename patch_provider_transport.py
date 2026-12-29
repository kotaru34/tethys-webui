#!/usr/bin/env python3
"""Compose bounded local NInfer pre-header retries and saved-run termination metadata."""
import argparse
import ast
import os
import shutil
import stat
import tempfile
import time
from pathlib import Path

ROUTER = Path('backend/open_webui/routers/openai.py')
MIDDLEWARE = Path('backend/open_webui/utils/middleware.py')
HELPER = Path('backend/open_webui/utils/tethys_provider_transport.py')
MARK = '# Tethys provider transport v1'
HELPER_SOURCE = '''"""Transport-only retries: never execute or replay tools."""
import asyncio
import logging
from urllib.parse import urlsplit

import aiohttp

log = logging.getLogger(__name__)
DELAYS = (0.25, 1.0)


def local_proxy(url):
    try:
        u = urlsplit(url)
        return (u.scheme == 'http' and u.hostname in ('host.docker.internal', 'localhost', '127.0.0.1', '::1')
                and u.port == 8080 and u.path == '/v1/chat/completions'
                and not (u.username or u.password or u.query or u.fragment))
    except (ValueError, TypeError):
        return False


async def request_inference(session, *, eligible, **kwargs):
    # The request body is a serialized JSON string, not an already consumed stream.
    # A provider stream that has started is never retried, even if it later fails.
    if not (eligible and local_proxy(kwargs.get('url', ''))
            and kwargs.get('method') == 'POST' and isinstance(kwargs.get('data'), (str, bytes))):
        return await session.request(**kwargs)
    for attempt in range(len(DELAYS) + 1):
        try:
            response = await session.request(**kwargs)
        except (aiohttp.ServerDisconnectedError, aiohttp.ClientOSError, ConnectionResetError) as exc:
            if attempt == len(DELAYS):
                log.warning('NInfer transport retries exhausted: kind=%s', type(exc).__name__)
                raise
            kind = type(exc).__name__
        else:
            if (response.status not in (502, 503)
                    or response.headers.get('X-Tethys-Transport-Retryable') != '1'
                    or attempt == len(DELAYS)):
                return response
            kind = 'HTTP_' + str(response.status)
            response.close()
        log.warning('Retrying NInfer pre-header inference request: attempt=%d/%d kind=%s',
                    attempt + 1, len(DELAYS), kind)
        await asyncio.sleep(DELAYS[attempt])


def termination(last_reason, error_seen=False, cancelled=False):
    if error_seen:
        return 'error'
    if cancelled:
        return 'cancelled'
    if last_reason in ('stop', 'completed'):
        return 'completed'
    if last_reason in ('length', 'content_filter', 'incomplete', 'failed'):
        return 'incomplete'
    if last_reason in ('tool_calls', 'function_call'):
        return 'tool_calls'
    return 'unknown'
'''

OLD_REQUEST = """        r = await session.request(
            method='POST',
            url=request_url,
            data=payload,
            headers=headers,
            cookies=cookies,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
            timeout=get_client_timeout(stream=is_streaming_request),
        )"""
NEW_REQUEST = """        # Tethys provider transport v1
        from open_webui.utils.tethys_provider_transport import request_inference
        r = await request_inference(
            session,
            eligible=is_streaming_request and not (
                is_responses or tether_model is not None or api_config.get('azure')
                or api_config.get('provider') == 'azure' or model.get('pipeline')
            ),
            method='POST',
            url=request_url,
            data=payload,
            headers=headers,
            cookies=cookies,
            ssl=AIOHTTP_CLIENT_SESSION_SSL,
            timeout=get_client_timeout(stream=is_streaming_request),
        )"""

OLD_STATE = "            finish_reason = None\n            last_response_id = None\n"
NEW_STATE = """            finish_reason = None
            # Tethys provider transport v1
            from open_webui.utils.tethys_provider_transport import termination as tethys_termination
            tethys_generation_error = False
            last_response_id = None
"""
OLD_EMIT = "            async def emit_message_error(error_content):\n"
NEW_EMIT = OLD_EMIT + "                nonlocal tethys_generation_error\n                tethys_generation_error = True\n"
OLD_FINAL = """                            'meta': {'response_ended_at': time.time()},
                            'output': current_output,"""
NEW_FINAL = """                            'meta': {'response_ended_at': time.time(),
                                     'generation_termination': tethys_termination(finish_reason, tethys_generation_error),
                                     'last_provider_finish_reason': finish_reason},
                            **({'finish_reason': finish_reason} if finish_reason else {}),
                            'output': current_output,"""
OLD_CANCEL = """                                'done': True,
                                'output': cancelled_output,"""
NEW_CANCEL = """                                'done': True,
                                'meta': {'response_ended_at': time.time(),
                                         'generation_termination': tethys_termination(finish_reason, tethys_generation_error, cancelled=True),
                                         'last_provider_finish_reason': finish_reason},
                                **({'finish_reason': finish_reason} if finish_reason else {}),
                                'output': cancelled_output,"""
OLD_EXCEPTION = "                        {'output': failed_output},"
NEW_EXCEPTION = """                        {'output': failed_output,
                         'meta': {'response_ended_at': time.time(), 'generation_termination': 'error',
                                  'last_provider_finish_reason': finish_reason},
                         **({'finish_reason': finish_reason} if finish_reason else {})},"""


def once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f'Unsupported source anchor ({source.count(old)}): {old[:90]!r}')
    return source.replace(old, new, 1)


def patch_router(source):
    if MARK in source:
        if source.count(NEW_REQUEST) != 1:
            raise ValueError('Existing provider transport router hook differs from reviewed source')
        return source
    # Restrict the replacement to generate_chat_completion only.
    nodes = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.AsyncFunctionDef)
             and n.name == 'generate_chat_completion']
    if len(nodes) != 1:
        raise ValueError('Unexpected generate_chat_completion definition')
    n = nodes[0]
    lines = source.splitlines(keepends=True)
    return ''.join(lines[:n.lineno-1]) + once(''.join(lines[n.lineno-1:n.end_lineno]), OLD_REQUEST, NEW_REQUEST) + ''.join(lines[n.end_lineno:])


def patch_middleware(source):
    pairs = ((OLD_STATE, NEW_STATE), (OLD_EMIT, NEW_EMIT), (OLD_FINAL, NEW_FINAL),
             (OLD_CANCEL, NEW_CANCEL), (OLD_EXCEPTION, NEW_EXCEPTION))
    if MARK in source:
        if any(source.count(new) != 1 for _, new in pairs):
            raise ValueError('Existing provider transport middleware hook differs from reviewed source')
        return source
    for old, new in pairs:
        source = once(source, old, new)
    return source


def plan(router, middleware):
    output = {ROUTER: patch_router(router), MIDDLEWARE: patch_middleware(middleware), HELPER: HELPER_SOURCE}
    for path, source in output.items():
        compile(source, str(path), 'exec')
    return output


def atomic_write(path, source):
    meta = path.stat() if path.exists() else None
    fd, filename = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    try:
        if meta:
            os.fchmod(fd, stat.S_IMODE(meta.st_mode))
            os.fchown(fd, meta.st_uid, meta.st_gid)
        else:
            os.fchmod(fd, 0o644)
        with os.fdopen(fd, 'w') as stream:
            stream.write(source)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(filename, path)
    finally:
        Path(filename).unlink(missing_ok=True)


def apply(root, *, check=False, build=False):
    output = plan((root / ROUTER).read_text(), (root / MIDDLEWARE).read_text())
    if (root / HELPER).exists() and (root / HELPER).read_text() != HELPER_SOURCE:
        raise ValueError('Refusing to overwrite an unexpected provider transport helper')
    changed = {p: source for p, source in output.items() if not (root/p).exists()
               or (root/p).read_text() != source}
    if not changed:
        print('ALREADY_PATCHED')
        return
    if check:
        print('CHECK_OK', ', '.join(map(str, changed)))
        return
    if build:
        for p, source in changed.items():
            (root/p).write_text(source)
        print('BUILD_PROVIDER_TRANSPORT_PASS')
        return
    # Back up before modifying anything. Refuse collisions and restore if a write fails.
    backup = root / ('tethys-provider-transport-backup-' + time.strftime('%Y%m%d-%H%M%S'))
    backup.mkdir(mode=0o700)
    for p in changed:
        if (root/p).exists():
            (backup/p).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root/p, backup/p)
    try:
        for p, source in changed.items():
            atomic_write(root/p, source)
    except BaseException:
        for p in changed:
            if (backup/p).exists():
                shutil.copy2(backup/p, root/p)
            else:
                (root/p).unlink(missing_ok=True)
        raise
    print('PASS: provider transport and saved termination metadata; backup:', backup)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--build', action='store_true')
    args = parser.parse_args()
    apply(args.root, check=args.check, build=args.build)
