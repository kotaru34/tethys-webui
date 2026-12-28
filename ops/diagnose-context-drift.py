#!/usr/bin/env python3
"""Read-only incident diagnosis. No prompts, tool arguments, IDs of other users or secrets are printed."""
import argparse
import asyncio
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import unicodedata

TITLE = 'continue tethys-search development'
PATTERNS = {
    'phantom_ru_tool_example': ('приведи пример', 'явный вызов через call_tool', 'прямой вызов', 'невозможен или менее точен'),
    'phantom_en_tool_accuracy': ('for which tasks', 'call_tool actually more accurate', 'direct call', 'give one concrete example'),
    'phantom_ru_previous_failure': ('продолжим', 'с чем именно был связан твой предыдущий провал', 'формулировкой ответа', 'как ты выбирал инструмент'),
}
ROLE_NAMES = {'user', 'assistant', 'system', 'tool', 'developer'}
ITEM_NAMES = {'message', 'reasoning', 'function_call', 'function_call_output', 'open_webui:context_compaction'}
BASE = Path('/app/backend/open_webui')


def decode(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, RecursionError):
            pass
    return value


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for part in value:
            yield from strings(part)
    elif isinstance(value, dict):
        for key, part in value.items():
            # Skip media data and unrelated metadata, not content.
            if key not in ('image_url', 'url', 'files', 'embeds', 'id', 'call_id', 'type', 'status'):
                yield from strings(part)


def signatures(value):
    hits = set()
    for text in strings(value):
        s = ' '.join(unicodedata.normalize('NFKC', text).casefold().split())
        for name, words in PATTERNS.items():
            if words[1] in s and sum(w in s for w in words) >= 3:
                hits.add(name)
    return sorted(hits)


def signature(value):
    return bool(signatures(value))


def digest(value):
    return hashlib.sha256(str(value).encode('utf-8', 'surrogatepass')).hexdigest()[:16]


def role(value):
    return value if isinstance(value, str) and value in ROLE_NAMES else 'unknown'


def analyze(row, chat_id=None):
    # row comes from explicit SELECT below, never serialize it directly
    mid, parent, r, created, updated, content, output, summary = row
    # OWUI stores composite primary keys but parent_id is the unprefixed message ID.
    if chat_id:
        mid = mid.removeprefix(f'{chat_id}-')
        parent = parent.removeprefix(f'{chat_id}-') if parent else parent
    result = {'message': digest(mid), 'parent': digest(parent) if parent else None, 'role': role(r),
              'created_at': created, 'updated_at': updated, 'hits': []}
    content, output = decode(content), decode(output)
    if r == 'user':
        result['content_fingerprint'] = digest(json.dumps(content, sort_keys=True, ensure_ascii=True))
    if signature(content):
        result['hits'].append('stored_content')
        result['content_signatures'] = signatures(content)
    if signature(summary):
        result['hits'].append('context_summary')
        result['summary_signatures'] = signatures(summary)
    counts = Counter()
    if isinstance(output, list):
        for idx, item in enumerate(output):
            if not isinstance(item, dict):
                continue
            typ = item.get('type')
            typ = typ if isinstance(typ, str) and typ in ITEM_NAMES else 'other'
            counts[typ] += 1
            if signature(item):
                hit = {'item_index': idx, 'type': typ, 'signatures': signatures(item)}
                for key in ('started_at', 'ended_at', 'duration'):
                    if type(item.get(key)) in (int, float):
                        hit[key] = item[key]
                result['hits'].append(hit)
    elif signature(output):
        result['hits'].append('unstructured_output')
    if counts:
        result['output_types'] = dict(counts)
    return result


def explain(rows, chat_id=None):
    reports = [analyze(row, chat_id) for row in rows]
    by_id = {r['message']: r for r in reports}
    incidents = []
    for r in reports:
        if not r['hits']:
            continue
        ancestors = []
        seen = {r['message']}
        node = r
        while node['parent'] and node['parent'] not in seen:
            seen.add(node['parent'])
            node = by_id.get(node['parent'])
            if node is None:
                break
            ancestors.append(node)
        last_user = next((a for a in ancestors if a['role'] == 'user'), None)
        incidents.append({**r, 'ancestor_signature_hits': [
            {'message': a['message'], 'role': a['role'], 'hits': a['hits']}
            for a in reversed(ancestors) if a['hits']],
            'ancestor_user_turns': sum(a['role'] == 'user' for a in ancestors),
            'last_ancestor_user': last_user['message'] if last_user else None,
            'last_ancestor_user_fingerprint': last_user.get('content_fingerprint') if last_user else None,
            'ancestor_chain_status': 'missing_parent' if node is None else ('cycle' if node['parent'] else 'root')})
    return {'scanned_messages': len(reports), 'roles': dict(Counter(r['role'] for r in reports)),
            'signature_hits': incidents,
            'compaction_items': sum(r.get('output_types', {}).get('open_webui:context_compaction', 0) for r in reports)}


async def fetch(args):
    from open_webui.internal.db import get_async_db
    from sqlalchemy import text
    async with get_async_db() as db:
        if db.bind.dialect.name == 'postgresql':
            await db.execute(text('SET TRANSACTION READ ONLY'))
        elif db.bind.dialect.name == 'sqlite':
            await db.execute(text('PRAGMA query_only=ON'))
        select = ('SELECT c.id,c.user_id FROM chat c JOIN "user" u ON u.id=c.user_id '
                  "WHERE u.role='admin' AND ")
        chats = (await db.execute(text(select + ('c.id=:value' if args.chat_id else 'c.title=:value')),
                                  {'value': args.chat_id or args.title})).all()
        report = {'matched_admin_chats': len(chats), 'chats': []}
        for chat_id, owner in chats:
            rows = (await db.execute(text(
                'SELECT id,parent_id,role,created_at,updated_at,content,output,context_summary '
                'FROM chat_message WHERE chat_id=:cid ORDER BY created_at,id'), {'cid': chat_id})).all()
            history = (await db.execute(text('SELECT chat FROM chat WHERE id=:cid'), {'cid': chat_id})).scalar()
            history = decode(history)
            legacy_history = history.get('history') if isinstance(history, dict) else None
            legacy = legacy_history.get('messages', {}) if isinstance(legacy_history, dict) else {}
            legacy_counts = Counter()
            if isinstance(legacy, dict):
                for value in legacy.values():
                    if isinstance(value, dict) and signature(value):
                        legacy_counts[role(value.get('role'))] += 1
            # Same owner's other chats, user content only. No raw text or foreign-user data.
            matches = (await db.execute(text(
                "SELECT m.created_at,m.content FROM chat_message m JOIN chat c ON c.id=m.chat_id "
                "WHERE c.user_id=:owner AND c.id<>:cid AND m.role='user' "
                ), {'owner': owner, 'cid': chat_id})).all()
            other_hits = [created for created, content in matches if signature(decode(content))]
            report['chats'].append({'chat_id': chat_id, **explain(rows, chat_id),
                'legacy_history_signature_roles': dict(legacy_counts),
                'same_owner_other_chat_user_hit_count': len(other_hits),
                'same_owner_other_chat_first_hit_at': min(other_hits) if other_hits else None})
        await db.rollback()
    report['source'] = {}
    for rel in ('routers/openai.py', 'utils/middleware.py', 'utils/context_compaction.py',
                'utils/tethys_ninfer_cache.py'):
        p = BASE / rel
        if p.exists():
            raw = p.read_bytes()
            report['source'][rel] = {'sha256': hashlib.sha256(raw).hexdigest(),
                                     'signature_in_source': signature(raw.decode('utf-8', 'replace')),
                                     'contains_diagnostic_trace': b'Tethys context trace v' in raw}
    return report


def ninfer_logs(paths):
    """Discover the active NInfer request-log file without echoing process argv."""
    found = set(Path(p).resolve() for p in paths)
    if found:
        return sorted(found)
    for proc in Path('/proc').iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            argv = (proc/'cmdline').read_bytes().decode('utf-8', 'replace').split(chr(0))
            if not argv or Path(argv[0]).name != 'ninfer-serve':
                continue
            for i, arg in enumerate(argv):
                if arg == '--request-log-jsonl' and i+1 < len(argv):
                    name = argv[i+1]
                elif arg.startswith('--request-log-jsonl='):
                    name = arg.split('=', 1)[1]
                else:
                    continue
                path = Path(name)
                if not path.is_absolute():
                    path = (proc/'cwd')/path
                if path.is_file():
                    found.add(path.resolve())
        except (OSError, ValueError):
            continue
    return sorted(found)


def ninfer_window(report, paths):
    windows = []
    for chat in report['chats']:
        for incident in chat['signature_hits']:
            for hit in incident['hits']:
                if not isinstance(hit, dict) or type(hit.get('started_at')) not in (int, float):
                    continue
                start = hit['started_at']
                end = hit.get('ended_at', start)
                if not isinstance(end, (int, float)):
                    end = start
                windows.append((start-60, max(start, end)+120))
    result = {'incident_windows_unix': windows, 'logs_found': len(paths), 'events': [],
              'note': 'Time overlap is correlation only, not proof of request identity.'}
    if not windows:
        return result
    for path in paths:
        try:
            with path.open('rb') as f:
                # Bound disk reads and report truncation instead of implying a complete search.
                size = os.fstat(f.fileno()).st_size
                if size > 256*1024*1024:
                    f.seek(size-256*1024*1024)
                    f.readline()
                    result['tail_only'] = True
                for line in f:
                    if b'"request_done"' not in line and b'"request_start"' not in line:
                        continue
                    try:
                        event = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    ts = event.get('timestamp_unix_ms')
                    if type(ts) not in (int, float) or not any(a <= ts/1000 <= b for a,b in windows):
                        continue
                    if event.get('event') not in ('request_done', 'request_start'):
                        continue
                    request = event.get('request') or {}
                    metrics = event.get('result') or {}
                    timing = event.get('timings_seconds') or {}
                    out = {'event': event['event'], 'timestamp_unix_ms': ts,
                           'request': digest(request.get('http_request_id')) if request.get('http_request_id') else None,
                           'server_request_number': request.get('request_id'),
                           'message_count': request.get('message_count'),
                           'tool_count': request.get('tool_count'),
                           'has_tool_history': request.get('has_tool_history'),
                           'thinking_budget': request.get('effective_thinking_budget')}
                    for k in ('prompt_tokens','completion_tokens','computed_prefill_tokens','prefix_cache_hit_tokens','tool_call_count'):
                        if type(metrics.get(k)) in (int,float):
                            out[k] = metrics[k]
                    if isinstance(metrics.get('prefix_reuse_path'), str):
                        # Fixed enum in NInfer, not generated text.
                        out['prefix_reuse_path'] = metrics['prefix_reuse_path'][:64]
                    if type(timing.get('total')) in (int,float):
                        out['total_seconds'] = timing['total']
                    if len(result['events']) < 60:
                        result['events'].append(out)
                    else:
                        result['events_truncated'] = True
        except OSError:
            result['unreadable_logs'] = result.get('unreadable_logs', 0)+1
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--container', default='open-webui')
    parser.add_argument('--title', default=TITLE)
    parser.add_argument('--chat-id')
    parser.add_argument('--ninfer-log', action='append', default=[], help='Optional host JSONL path; auto-discovered by --ninfer')
    parser.add_argument('--ninfer', action='store_true', help='Correlate with existing host NInfer request logs; no restart')
    parser.add_argument('--inside', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inside:
        report = asyncio.run(fetch(args))
        print('=== TETHYS_CONTEXT_DRIFT_BEGIN ===')
        print(json.dumps(report, ensure_ascii=True, indent=2))
        print('=== TETHYS_CONTEXT_DRIFT_END ===')
        return
    subprocess.run(['docker', 'inspect', '--format', 'container={{.Name}} image={{.Config.Image}} started={{.State.StartedAt}}',
                    args.container], check=True)
    completed = subprocess.run(['docker', 'exec', '-i', '-w', '/app/backend', args.container, 'python', '-B', '-', '--inside',
                    '--title', args.title, *(['--chat-id', args.chat_id] if args.chat_id else [])],
                   input=Path(__file__).read_bytes(), check=True, stdout=subprocess.PIPE)
    output = completed.stdout.decode('utf-8', 'replace')
    print(output, end='')
    if args.ninfer or args.ninfer_log:
        report = json.loads(output.split('=== TETHYS_CONTEXT_DRIFT_BEGIN ===',1)[1].split('=== TETHYS_CONTEXT_DRIFT_END ===',1)[0])
        print('=== TETHYS_NINFER_INCIDENT_BEGIN ===')
        print(json.dumps(ninfer_window(report, ninfer_logs(args.ninfer_log)), indent=2))
        print('=== TETHYS_NINFER_INCIDENT_END ===')


if __name__ == '__main__':
    main()
