import importlib.util
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location('diagnose_tool_json', Path(__file__).resolve().parents[1] / 'ops/diagnose-tool-json.py')
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)


class DiagnosticTests(unittest.TestCase):
    def test_nested_valid_json_no_data_leak(self):
        secret = 'unique_secret_example'
        command = f"printf '%s' \"{secret}\"\n# test"
        args = json.dumps({'tool_name':'terminal','params':json.dumps({'command':command})})
        info, obj = d.inspect_json(args)
        self.assertEqual(info['final_type'], 'dict')
        inner, value = d.inspect_json(obj['params'])
        self.assertEqual(value['command'], command)
        self.assertNotIn(secret, json.dumps([info, inner]))

    def test_invalid_inner_has_precise_position(self):
        args = json.dumps({'tool_name':'terminal','params':'{"command":"line1\nline2"}'})
        outer, obj = d.inspect_json(args)
        self.assertEqual(outer['final_type'], 'dict')
        info, value = d.inspect_json(obj['params'])
        self.assertIsNone(value)
        self.assertEqual(info['layers'][0]['at'], 'control_U+000A')
        self.assertIn('Invalid control character', info['layers'][0]['error'])

    def test_incomplete_json(self):
        info, value = d.inspect_json('{"command":"secret')
        self.assertIsNone(value)
        self.assertIn('Unterminated string', info['layers'][0]['error'])
        self.assertNotIn('secret', json.dumps(info))

    def test_repeated_ids(self):
        c = {'type':'function_call','call_id':'a','name':'call_tool'}
        r = {'type':'function_call_output','call_id':'a','status':'failed','output':[{'text':'Error: Tool arguments must be a complete JSON object.'}]}
        pairs = list(d.collect_pairs([c,r,{**c,'name':'terminal'},r]))
        self.assertEqual([x[0]['name'] for x in pairs], ['call_tool','terminal'])
        self.assertTrue(d.is_json_failure(*pairs[0]))
        self.assertTrue(d.parser_error(d.result_text(r))['legacy_exact'])

    def test_replay_never_calls_target(self):
        class Fake:
            def split_tool_call_batches(self, calls, tools):
                assert 'callable' not in tools['terminal']
                return calls
            def resolve_tool_call(self, call, tools):
                call['function']['name'] = 'terminal'
        result = d.replay(Fake(), json.dumps({'tool_name':'terminal','params':{'command':'exit 7'}}))
        self.assertTrue(result['members'][0]['unwrapped'])

    def test_remaining_errors_after_control_repair(self):
        import runpy
        patch = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'patch_tool_json_controls.py'))
        scope = {}
        exec(patch['HELPER'], scope)
        search = SimpleNamespace(_dispatch_escape_literal_controls=scope['_dispatch_escape_literal_controls'])
        raw = json.dumps({'tool_name':'terminal','params':'{"command":"hello\n"bad"stuff"}'})
        result = d.remaining_json_errors(search, raw)
        self.assertIn("params: Expecting ',' delimiter (interior)", result)
        self.assertNotIn('hello', json.dumps(result))
        raw = json.dumps({'tool_name':'terminal','params':'{"command":'})
        self.assertIn('params: Expecting value (EOF)', d.remaining_json_errors(search, raw))

    def test_encoded_calls_and_entries_diagnosed(self):
        search = SimpleNamespace()
        bad = '{"tool_name":"terminal","params":'
        self.assertIn('call entry: Expecting value (EOF)',
                      d.remaining_json_errors(search, json.dumps({'calls':[bad]})))
        self.assertIn('calls: Expecting value (EOF)',
                      d.remaining_json_errors(search, json.dumps({'calls':'['})))
        saved = 'Error: calls[0] (call 1): invalid JSON at line 1, column 50: Expecting property name enclosed in double quotes. No calls in this batch were executed.'
        info = d.parser_error(saved)
        self.assertEqual(info['parse_path'], 'calls[0] (call 1)')
        self.assertEqual(info['json_reason'], 'expecting property name enclosed in double quotes')

    def test_parser_error_redacted(self):
        value = d.parser_error('Error: calls[0].params: invalid JSON at line 2, column 6: secret')
        self.assertEqual(value['line'], 2)
        self.assertEqual(value['column'], 6)
        self.assertNotIn('secret', json.dumps(value))

if __name__ == '__main__':
    unittest.main()
