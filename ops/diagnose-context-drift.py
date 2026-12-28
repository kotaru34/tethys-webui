#!/usr/bin/env python3
"""Read-only incident diagnosis. No prompts, tool arguments, IDs of other users or secrets are printed."""
import argparse
import asyncio
from collections import Counter
import hashlib
import json
from pathlib import Path
import subprocess
import unicodedata

TITLE = 'continue tethys-search development'
WORDS = ('приведи пример', 'явный вызов через call_tool', 'прямой вызов', 'невозможен или менее точен')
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


def signature(value):
    for text in strings(value):
        s = ' '.join(unicodedata.normalize('NFKC', text).casefold().split())
        matches = sum(w in s for w in WORDS)
        if matches >= 3 and WORDS[1] in s:
            return True
    return False


def digest(value):
    return hashlib.sha256(str(value).encode('utf-8', 'surrogatepass')).hexdigest()[:16]


def role(value):
    return value if isinstance(value, str) and value in ROLE_NAMES else 'unknown'


def analyze(row):
    # row comes from explicit SELECT below, never serialize it directly
    mid, parent, r, created, updated, content, output, summary = row
    result = {'message': digest(mid), 'parent': digest(parent) if parent else None, 'role': role(r),
              'created_at': created, 'updated_at': updated, 'hits': []}
    content, output = decode(content), decode(output)
    if signature(content):
        result['hits'].append('stored_content')
    if signature(summary):
        result['hits'].append('context_summary')
    counts = Counter()
    if isinstance(output, list):
        for idx, item in enumerate(output):
            if not isinstance(item, dict):
                continue
            typ = item.get('type')
            typ = typ if isinstance(typ, str) and typ in ITEM_NAMES else 'other'
            counts[typ] += 1
            if signature(item):
                result['hits'].append({'item_index': idx, 'type': typ})
    elif signature(output):
        result['hits'].append('unstructured_output')
    if counts:
        result['output_types'] = dict(counts)
    return result


def explain(rows):
    reports = [analyze(row) for row in rows]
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
        incidents.append({**r, 'ancestor_signature_hits': [
            {'message': a['message'], 'role': a['role'], 'hits': a['hits']}
            for a in reversed(ancestors) if a['hits']],
            'ancestor_user_turns': sum(a['role'] == 'user' for a in ancestors),
            'last_ancestor_user': next((a['message'] for a in ancestors if a['role'] == 'user'), None)})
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
                "AND lower(CAST(m.content AS TEXT)) LIKE :needle"),
                {'owner': owner, 'cid': chat_id, 'needle': '%call_tool%'})).all()
            other_hits = [created for created, content in matches if signature(decode(content))]
            report['chats'].append({'chat_id': chat_id, **explain(rows),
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
                                     'signature_in_source': signature(raw.decode('utf-8', 'replace'))}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--container', default='open-webui')
    parser.add_argument('--title', default=TITLE)
    parser.add_argument('--chat-id')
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
    subprocess.run(['docker', 'exec', '-i', '-w', '/app/backend', args.container, 'python', '-B', '-', '--inside',
                    '--title', args.title, *(['--chat-id', args.chat_id] if args.chat_id else [])],
                   input=Path(__file__).read_bytes(), check=True)


if __name__ == '__main__':
    main()
