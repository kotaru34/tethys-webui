#!/usr/bin/env python3
"""Read-only diagnosis of native tool JSON failures. Never executes a target tool."""
import argparse
import asyncio
import copy
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

EXPECTED = {
    '9e0dff88c8ed6e59167c0a5b193fee3d62e912c7817dfb1c5ffb0b6651aa47f6': 'pinned upstream (unpatched)',
    '8dda2b92224999424cf3d1f69d953c4c891e25a07fd8c197d05507a6bb855b80': 'Tethys original 2026-12-14 (string params)',
    'e61905ecec1a3696128c4331412ec41f79351aa752c57002f43ab52f47a1813c': 'Tethys dispatcher before literal control repair',
    '3523b607582a150cafb5b9a827d8b29c9668b3075f702819049f034fa2569394': 'Tethys dispatcher with literal control repair',
}
BASE = Path('/app/backend/open_webui/utils')


def decode_db(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, RecursionError):
            return value
    return value


def kind(char):
    if not char:
        return 'EOF'
    if char in '{}[]:,':
        return char
    if char == '"':
        return 'double_quote'
    if char == "'":
        return 'single_quote'
    if char == chr(92):
        return 'backslash'
    if ord(char) < 32:
        return 'control_U+%04X' % ord(char)
    if char.isspace():
        return 'whitespace'
    if char.isdigit():
        return 'digit'
    return 'text'


def inspect_json(value):
    """No literal argument values or command fragments in the returned report."""
    report = {'initial_type': type(value).__name__, 'layers': []}
    for _ in range(3):
        if not isinstance(value, str):
            break
        raw = value
        entry = {'chars': len(raw), 'sha256': hashlib.sha256(raw.encode('utf-8', 'surrogatepass')).hexdigest()}
        report['layers'].append(entry)
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            entry.update(error=exc.msg, line=exc.lineno, column=exc.colno, offset=exc.pos,
                         before=kind(raw[exc.pos-1:exc.pos]) if exc.pos else 'BOF',
                         at=kind(raw[exc.pos:exc.pos+1]), after=kind(raw[exc.pos+1:exc.pos+2]))
            return report, None
        except (ValueError, RecursionError) as exc:
            entry['error'] = type(exc).__name__
            return report, None
        entry['decoded_type'] = type(value).__name__
    report['final_type'] = type(value).__name__
    if isinstance(value, dict):
        report['dispatcher_fields'] = sorted(set(value) & {'tool_name', 'params', 'calls', 'command'})
        report['other_field_count'] = len(set(value) - {'tool_name', 'params', 'calls', 'command'})
    if isinstance(value, list):
        report['array_length'] = len(value)
    return report, value


def parser_error(value):
    """Classify without echoing errors that may include arbitrary argument values."""
    text = str(value).lower()
    result = {'category': 'other'}
    patterns = [
        ('complete JSON object', 'legacy_generic_json'),
        ('invalid JSON', 'invalid_json'),
        ('duplicate JSON field', 'duplicate_field'),
        ('incomplete', 'incomplete_response'),
        ('not available', 'unavailable_tool'),
        ('unknown tool', 'unavailable_tool'),
        ('not found', 'unavailable_tool'),
        ('required argument missing', 'missing_argument'),
        ('expected an object', 'wrong_shape'),
        ('expected a json object', 'wrong_shape'),
        ('requires tool_name and params', 'wrong_shape'),
        ('missing field', 'missing_field'),
        ('unexpected field', 'unexpected_field'),
        ('must be a JSON object', 'wrong_shape'),
        ('not executed', 'not_executed'),
    ]
    for pattern, category in patterns:
        if pattern.lower() in text:
            result['category'] = category
            break
    match = re.search(r'line (\d+), column (\d+)', text)
    if match:
        result.update(line=int(match[1]), column=int(match[2]))
    # The dispatcher uses fixed paths for encoded calls/entries. Keep only the
    # indices/known field labels and standard decoder reason, never argument text.
    path = re.search(r'(call_tool arguments|calls(?:\[\d+\] \(call \d+\))?(?:\.params)?):', text)
    if path:
        result['parse_path'] = path[1]
    if result['category'] == 'invalid_json':
        for reason in ('invalid control character at', 'unterminated string starting at',
                       "expecting ',' delimiter", "expecting ':' delimiter",
                       'expecting property name enclosed in double quotes', 'expecting value',
                       r'invalid \uxxxx escape', r'invalid \escape', 'extra data'):
            if reason in text:
                result['json_reason'] = reason
                break
    if '.params' in text or 'params:' in text:
        result['stage_hint'] = 'params'
    elif 'call_tool argument' in text:
        result['stage_hint'] = 'dispatcher_envelope'
    result['legacy_exact'] = text.strip() == 'error: tool arguments must be a complete json object.'
    return result


def parse_outcome(parser, raw):
    try:
        value = parser(copy.deepcopy(raw))
        return {'ok': True, 'type': type(value).__name__}
    except Exception as exc:
        return {'ok': False, 'exception': type(exc).__name__, **parser_error(exc)}


def collect_pairs(output):
    """Pair each result with its nearest preceding matching call, allowing reused IDs."""
    calls = {}
    for item in output if isinstance(output, list) else []:
        if not isinstance(item, dict):
            continue
        key = item.get('call_id') or item.get('id')
        if not key:
            continue
        if item.get('type') == 'function_call':
            calls[key] = item
        elif item.get('type') == 'function_call_output':
            call = calls.pop(key, None)
            if call:
                yield call, item


def result_text(result):
    return ''.join(part.get('text', '') for part in result.get('output', [])
                   if isinstance(part, dict) and isinstance(part.get('text'), str))


def is_json_failure(call, result):
    if result.get('status') != 'failed' and call.get('status') != 'failed':
        # The old image can mark a failure completed. Only admit an explicit error prefix.
        if not result_text(result).strip().lower().startswith('error:'):
            return False
    return bool(re.search(r'json|arguments.{0,40}(?:parse|malformed|incomplete)', result_text(result), re.I))


def source_report():
    out = {}
    for name in ('tool_search.py', 'tool_calling.py', 'middleware.py', 'tethys_tool_search.py'):
        path = BASE / name
        if not path.is_file():
            out[name] = {'exists': False}
            continue
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        text = raw.decode('utf-8')
        out[name] = {'sha256': digest, 'mtime': int(path.stat().st_mtime),
                     'markers': {key: key in text for key in
                                 ('def _dispatch_read(', 'def _dispatch_repair_structure(',
                                  'def _dispatch_json_hint(', 'def _dispatch_escape_literal_controls(', 'def resolve_tool_call(',
                                  'Tethys tool failure visibility v1',
                                  'Tethys native tool retry reasoning v1')}}
        if name == 'tool_search.py':
            out[name]['version'] = EXPECTED.get(digest, 'other source revision')
    return out


def extract_entries(value):
    if isinstance(value, dict):
        if 'calls' not in value:
            return [value]
        value = value['calls']
        if isinstance(value, str):
            _, value = inspect_json(value)
        if isinstance(value, dict):
            return [value]
    return value if isinstance(value, list) else []


def replay(search, raw, target_hint=None, strict=False):
    """Run only dispatcher staging and argument normalization on dummy tool specs.
    No tool callable is installed or invoked; no network or shell command is used.
    """
    _, value = inspect_json(raw)
    if value is None and hasattr(search, '_dispatch_read') and not strict:
        try:
            value = search._dispatch_read(copy.deepcopy(raw), 'diagnostic', array=True)
        except Exception:
            pass
    names = {target_hint} if isinstance(target_hint, str) else set()
    for entry in extract_entries(value):
        if isinstance(entry, dict):
            name = entry.get('tool_name', entry.get('name', entry.get('tool')))
            if isinstance(name, str):
                names.add(name)
    names -= {'call_tool', 'search_tools'}
    tools = {name: {'spec': {'parameters': {'type': 'object'}}} for name in names}
    tools['call_tool'] = {'tool_id': 'builtin:call_tool', 'spec': {'strict': strict}}
    request = {'id': 'diagnostic', 'function': {'name': 'call_tool', 'arguments': copy.deepcopy(raw)}}
    try:
        calls = search.split_tool_call_batches([request], tools)
        statuses = []
        for call in calls[:10]:
            error = call.get('execution_error')
            stage = 'split'
            if not error:
                error = search.resolve_tool_call(call, tools)
                stage = 'resolve'
            if not error:
                statuses.append({'stage': stage, 'ok': True, 'unwrapped': call['function']['name'] != 'call_tool'})
            else:
                statuses.append({'stage': stage, 'ok': False, **parser_error(error)})
        return {'count': len(calls), 'members': statuses}
    except Exception as exc:
        return {'exception': type(exc).__name__, **parser_error(exc)}


def diagnose_call(call, result, calling, search, strict):
    raw = call.get('arguments')
    provider = call.get('provider_function') or {}
    batch = call.get('provider_batch') or {}
    saved = {'displayed_arguments': raw}
    if 'original_arguments' in call:
        saved['original_arguments'] = call['original_arguments']
    if isinstance(provider, dict) and 'arguments' in provider:
        saved['provider_arguments'] = provider['arguments']
    if isinstance(batch, dict) and isinstance(batch.get('function'), dict) and 'arguments' in batch['function']:
        saved['batch_arguments'] = batch['function']['arguments']
    report = {'call_name': call.get('name'), 'observed_error': parser_error(result_text(result)),
              'call_status': call.get('status'), 'result_status': result.get('status'),
              'arguments': {}}
    for label, raw in saved.items():
        structure, obj = inspect_json(raw)
        item = {'json': structure, 'upstream_parse': parse_outcome(calling.parse_arguments, raw)}
        if hasattr(search, '_dispatch_read'):
            item['tethys_parse'] = parse_outcome(lambda v: search._dispatch_read(v, 'diagnostic', array=True), raw)
        entries = extract_entries(obj)
        params = []
        for entry in entries[:8]:
            if isinstance(entry, dict) and 'params' in entry:
                p = entry['params']
                info, _ = inspect_json(p)
                params.append({'json': info, 'upstream_parse': parse_outcome(calling.parse_arguments, p),
                               'tethys_parse': parse_outcome(lambda v: search._dispatch_read(v, 'params'), p)
                               if hasattr(search, '_dispatch_read') else None})
        if params:
            item['params'] = params
        dispatcher = ((call.get('name') == 'call_tool' and label in ('displayed_arguments', 'original_arguments'))
                      or (label == 'provider_arguments' and provider.get('name') == 'call_tool')
                      or (label == 'batch_arguments' and batch['function'].get('name') == 'call_tool'))
        if dispatcher:
            hint = batch.get('tool_name') if isinstance(batch, dict) else None
            if not hint and call.get('name') != 'call_tool':
                hint = call.get('name')
            item['replay_current_engine'] = replay(search, raw, hint, strict)
            if hasattr(search, '_dispatch_read'):
                alt = 'tethys' if strict else 'strict'
                item['replay_' + alt] = replay(search, raw, hint, not strict)
        report['arguments'][label] = item
    return report


def remaining_json_errors(search, candidate):
    """Classify strict syntax still invalid after the same structural/control repair.

    Only standard decoder messages and field level are returned, never payloads.
    Counts are diagnostic clues, not authorization to guess missing values.
    """
    def inspect_layers(raw, path):
        for _ in range(2):
            if not isinstance(raw, str):
                return raw, None
            value = raw.strip()
            fence = re.fullmatch(r'\x60\x60\x60(?:json)?\s*\n(.*?)\n\x60\x60\x60', value, re.DOTALL)
            if fence:
                value = fence[1].strip()
            try:
                raw = json.loads(value)
            except json.JSONDecodeError:
                repaired = value
                if hasattr(search, '_dispatch_escape_literal_controls'):
                    repaired = search._dispatch_escape_literal_controls(repaired)
                if hasattr(search, '_dispatch_repair_structure'):
                    repaired = search._dispatch_repair_structure(repaired)
                try:
                    raw = json.loads(repaired)
                except json.JSONDecodeError as exc:
                    location = 'EOF' if exc.pos >= len(repaired) else 'interior'
                    return None, f'{path}: {exc.msg} ({location})'
                except (ValueError, RecursionError):
                    return None, f'{path}: decoder limit'
            except (ValueError, RecursionError):
                return None, f'{path}: decoder limit'
        return raw, None

    value, error = inspect_layers(candidate, 'envelope')
    if error:
        return [error]
    errors = set()
    if isinstance(value, dict) and 'calls' in value:
        entries, error = inspect_layers(value['calls'], 'calls')
        if error:
            return [error]
        if isinstance(entries, dict):
            entries = [entries]
    else:
        entries = value if isinstance(value, list) else [value]
    for entry in entries if isinstance(entries, list) else []:
        entry, error = inspect_layers(entry, 'call entry')
        if error:
            errors.add(error)
            continue
        if not isinstance(entry, dict):
            continue
        for key in ('params', 'arguments', 'parameters', 'args'):
            if key in entry:
                _, error = inspect_layers(entry[key], 'params')
                if error:
                    errors.add(error)
    return sorted(errors) or ['other shape, schema, duplicate field, or parser limits']


async def read_records(args):
    from open_webui.internal.db import get_async_db
    from sqlalchemy import text
    async with get_async_db() as db:
        if db.bind.dialect.name == 'postgresql':
            await db.execute(text('SET TRANSACTION READ ONLY'))
        config = await db.execute(text("SELECT key,value FROM config WHERE key IN ('chat.tool_search.engine','chat.tool_search.enable')"))
        settings = {row[0]: decode_db(row[1]) for row in config}
        query = """
            SELECT m.chat_id,m.id,m.updated_at,m.output
            FROM chat_message m JOIN chat c ON c.id=m.chat_id
            JOIN "user" u ON u.id=c.user_id
            WHERE m.role='assistant' AND m.output IS NOT NULL AND u.role='admin'
        """
        params = {'limit': args.limit}
        if args.since is not None:
            query += ' AND m.created_at>=:since'
            params['since'] = args.since
        if args.chat_id:
            query += ' AND m.chat_id=:chat_id'
            params['chat_id'] = args.chat_id
        query += ' ORDER BY m.updated_at DESC, m.id DESC LIMIT :limit'
        rows = (await db.execute(text(query), params)).all()
        await db.rollback()
    return settings, rows


def inside(args):
    from open_webui.utils import tool_calling as calling, tool_search as search
    settings, rows = asyncio.run(read_records(args))
    report = {'source': source_report(), 'actual_imports': {'tool_search': search.__file__, 'tool_calling': calling.__file__},
              'stored_search_settings': settings, 'scanned_assistant_messages': len(rows),
              'json_failures': [], 'counts': {}, 'created_at_since': args.since}
    # The DB engine is a clue, not proof of each historic request's mode.
    strict = settings.get('chat.tool_search.engine') != 'tethys'
    counts = Counter()
    remaining = Counter()
    observed_paths = Counter()
    for row in rows:
        output = decode_db(row[3])
        for call, result in reversed(list(collect_pairs(output))):
            counts['paired_calls'] += 1
            if call.get('status') == 'failed' or result.get('status') == 'failed':
                counts['failed_calls'] += 1
            if not is_json_failure(call, result):
                continue
            counts['json_failures'] += 1
            observed = parser_error(result_text(result))
            if observed.get('parse_path') or observed.get('json_reason'):
                path = re.sub(r'\[\d+\] \(call \d+\)', '[]', observed.get('parse_path', 'unknown'))
                observed_paths[path + ': ' + observed.get('json_reason', observed['category'])] += 1
            if args.summary:
                raw = call.get('arguments')
                provider = call.get('provider_function') or {}
                if call.get('name') == 'call_tool':
                    candidate = raw
                elif isinstance(provider, dict) and provider.get('name') == 'call_tool':
                    candidate = provider.get('arguments')
                else:
                    counts['history_replay_not_dispatcher'] += 1
                    continue
                replayed = replay(search, candidate, None, strict)
                members = replayed.get('members', [])
                if members and len(members) == replayed.get('count') and all(x.get('ok') and x.get('unwrapped') for x in members):
                    counts['history_replay_accepted'] += 1
                else:
                    counts['history_replay_rejected'] += 1
                    remaining.update(remaining_json_errors(search, candidate))
                    for member in members:
                        if not member.get('ok'):
                            counts['rejected_' + member.get('category', 'other')] += 1
                continue
            if len(report['json_failures']) >= args.samples:
                continue
            detail = diagnose_call(call, result, calling, search, strict)
            detail['message_updated_at'] = row[2]
            report['json_failures'].append(detail)
    report['counts'] = dict(counts)
    if args.summary:
        report['remaining_json_syntax'] = dict(remaining.most_common())
        report['observed_json_error_paths'] = dict(observed_paths.most_common())
    # A small deterministic smoke test; neither variant can execute a command.
    command = "printf '%s\\n' \"test\"\n# test"
    examples = {'object_params': {'tool_name':'terminal','params':{'command':command}},
                'encoded_params': {'tool_name':'terminal','params':json.dumps({'command':command})}}
    report['synthetic_replay'] = {name: replay(search, json.dumps(value), 'terminal', strict)
                                  for name, value in examples.items()}
    print('=== TETHYS_TOOL_JSON_DIAGNOSTIC_BEGIN ===')
    print(json.dumps(report, ensure_ascii=True, indent=2))
    print('=== TETHYS_TOOL_JSON_DIAGNOSTIC_END ===')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--container', default='open-webui')
    parser.add_argument('--chat-id', help='Optional chat UUID from its browser URL')
    parser.add_argument('--limit', type=int, default=30)
    parser.add_argument('--samples', type=int, default=8)
    parser.add_argument('--since', type=int, help='Only assistant messages created at or after this Unix timestamp (not old continuations)')
    parser.add_argument('--summary', action='store_true', help='Replay all recorded JSON failures and report aggregate parser acceptance only')
    parser.add_argument('--inside', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 1 <= args.limit <= 100 or not 1 <= args.samples <= 25:
        parser.error('limit must be 1..100 and samples 1..25')
    if args.inside:
        inside(args)
        return
    subprocess.run(['docker', 'inspect', '--format', 'container={{.Name}} image={{.Config.Image}} started={{.State.StartedAt}}',
                    args.container], check=True)
    command = ['docker', 'exec', '-i', '-w', '/app/backend', args.container, 'python', '-B', '-', '--inside',
               '--limit', str(args.limit), '--samples', str(args.samples)]
    if args.chat_id:
        command += ['--chat-id', args.chat_id]
    if args.since is not None:
        command += ['--since', str(args.since)]
    if args.summary:
        command += ['--summary']
    subprocess.run(command, input=Path(__file__).read_bytes(), check=True)


if __name__ == '__main__':
    main()
