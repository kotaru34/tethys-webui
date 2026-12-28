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
        self.assertEqual(a['hits'], [{'item_index': 1, 'type': 'open_webui:context_compaction'},
                                     {'item_index': 2, 'type': 'reasoning'}])
        self.assertNotIn(Q, json.dumps(result, ensure_ascii=False))
        self.assertNotIn('secret tool result', json.dumps(result))

    def test_prompt_signature(self):
        self.assertTrue(d['signature'](Q.upper()))
        self.assertTrue(d['signature']({'text': Q}))
        self.assertFalse(d['signature']('call_tool is available'))
        self.assertFalse(d['signature']({'image_url': Q}))

    def test_summary_source(self):
        row = ('a', None, 'assistant', 3, 3, None, None, Q)
        self.assertEqual(d['analyze'](row)['hits'], ['context_summary'])

    def test_router_patch(self):
        s = '''async def generate_chat_completion(request, form_data, user):
    payload = {**form_data}
    payload = JSONCodec.dumps(payload)
    return payload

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
