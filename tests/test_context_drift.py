import ast
import json
from pathlib import Path
import runpy
import unittest

ROOT = Path(__file__).resolve().parents[1]
d = runpy.run_path(str(ROOT/'ops/diagnose-context-drift.py'))
p = runpy.run_path(str(ROOT/'ops/hotfix-context-trace.py'))
Q = 'Приведи пример, где явный вызов через call_tool, а прямой вызов был бы невозможен или менее точен.'


class ContextDrift(unittest.TestCase):
    def test_role_and_item_origin_and_ancestry(self):
        rows = [
            ('u', None, 'user', 1, 1, 'Continue', None, None),
            ('sibling', 'u', 'user', 2, 2, Q, None, None),
            ('a', 'u', 'assistant', 3, 3, 'unrelated final', [
                {'type': 'function_call_output', 'output': [{'text': 'secret tool result'}]},
                {'type': 'open_webui:context_compaction', 'summary': Q},
                {'type': 'reasoning', 'content': [{'text': Q}]},
            ], None),
        ]
        result = d['explain'](rows)
        a = result['signature_hits'][1]
        self.assertEqual(a['ancestor_signature_hits'], [])
        self.assertEqual(a['ancestor_user_turns'], 1)
        self.assertEqual(a['hits'], [{'item_index': 1, 'type': 'open_webui:context_compaction', 'signatures': ['phantom_ru_tool_example']},
                                     {'item_index': 2, 'type': 'reasoning', 'signatures': ['phantom_ru_tool_example']}])
        self.assertNotIn(Q, json.dumps(result, ensure_ascii=False))
        self.assertNotIn('secret tool result', json.dumps(result))

    def test_prompt_signature(self):
        self.assertTrue(d['signature'](Q.upper()))
        self.assertTrue(d['signature']({'text': Q}))
        self.assertFalse(d['signature']('call_tool is available'))
        self.assertEqual(d['signatures']('For which tasks is call_tool actually more accurate than a direct call, and for which is the opposite? Give one concrete example.'), ['phantom_en_tool_accuracy'])
        self.assertEqual(d['signatures']('продолжим? с чем именно был связан твой предыдущий провал — с формулировкой ответа или с тем, как ты выбирал инструмент?'), ['phantom_ru_previous_failure'])
        self.assertFalse(d['signature']({'image_url': Q}))

    def test_composite_ids_and_incident_time(self):
        rows = [
            ('chat-u', None, 'user', 1, 1, 'Continue', None, None),
            ('chat-a', 'u', 'assistant', 2, 2, '', [
                {'type': 'reasoning', 'content': Q, 'started_at': 10.5, 'ended_at': 30.5}
            ], None),
        ]
        result = d['explain'](rows, 'chat')['signature_hits'][0]
        self.assertEqual(result['ancestor_user_turns'], 1)
        self.assertEqual(result['ancestor_chain_status'], 'root')
        self.assertEqual(result['last_ancestor_user'], d['digest']('u'))
        self.assertEqual(result['hits'][0]['started_at'], 10.5)
        self.assertEqual(result['hits'][0]['ended_at'], 30.5)

    def test_ninfer_correlation_does_not_dump_sensitive_fields(self):
        import tempfile
        report = {'chats': [{'signature_hits': [{'hits': [{'started_at': 1000, 'ended_at': 1020}]}]}]}
        with tempfile.TemporaryDirectory() as t:
            log = Path(t)/'request.jsonl'
            event = {'event':'request_done','timestamp_unix_ms':1021000,
                     'request': {'http_request_id':'opaque-id', 'request_id': 3,'message_count':10},
                     'result':{'prefix_cache_hit_tokens':100, 'generated_token_ids':[123,456],
                               'computed_prefill_tokens':20,'secret':'do not leak'}}
            log.write_text(json.dumps(event)+'\n'+json.dumps({**event, 'timestamp_unix_ms':100})+'\n')
            res = d['ninfer_window'](report,[log])
            self.assertEqual(len(res['events']), 1)
            self.assertEqual(res['events'][0]['prefix_cache_hit_tokens'], 100)
            self.assertNotIn('generated_token_ids', json.dumps(res))
            self.assertNotIn('opaque-id', json.dumps(res))
            self.assertNotIn('do not leak', json.dumps(res))

    def test_summary_source(self):
        row = ('a', None, 'assistant', 3, 3, None, None, Q)
        self.assertEqual(d['analyze'](row)['hits'], ['context_summary'])

    def test_router_patch(self):
        s = '''async def generate_chat_completion(request, form_data, user):
    payload = {**form_data}
    payload = JSONCodec.dumps(payload)
    try:
        # Check if response is SSE
        return payload
    except Exception:
        raise

async def other():
    payload = JSONCodec.dumps(payload)
'''
        n = p['patch'](s)
        ast.parse(n)
        self.assertEqual(n, p['patch'](n))
        self.assertIn('if _tethys_trace_active:', n)
        self.assertIn("provider_wire", n)
        with self.assertRaises(ValueError):
            p['patch'](s.replace('payload = {**form_data}', 'payload = form_data'))

    def test_probe_runtime_and_scope(self):
        import logging
        import tempfile
        from types import SimpleNamespace
        from unittest.mock import patch
        trace = p['TRACE']
        code = 'def run(form_data, user, log):\n' + trace + '\n    return _tethys_context_probe, _tethys_trace_active\n'
        env = {}
        exec(code, env)
        data = {'metadata': {'chat_id': 'selected', 'message_id': 'a'}, 'messages': [
            {'role': 'user', 'content': 'private user text'},
            {'role': 'tool', 'content': Q}], 'prompt_cache_key': 'private cache key'}
        log = logging.getLogger('test-context-trace')
        with patch.object(Path, 'read_text', return_value=json.dumps({'chat_id': 'selected', 'expires_at': 10**12})):
            with self.assertLogs(log, level='WARNING') as logs:
                probe, enabled = env['run'](data, SimpleNamespace(role='admin'), log)
                self.assertTrue(enabled)
                probe(data, 'provider_wire', json.dumps(data))
            for line in logs.output:
                self.assertNotIn('private user text', line)
                self.assertNotIn('private cache key', line)
                self.assertNotIn(Q, line)
                self.assertIn('"role": "tool"', line)
            self.assertFalse(env['run'](data, SimpleNamespace(role='user'), log)[1])
            self.assertFalse(env['run']({**data, 'metadata': {'chat_id': 'other'}}, SimpleNamespace(role='admin'), log)[1])


if __name__ == '__main__':
    unittest.main()
