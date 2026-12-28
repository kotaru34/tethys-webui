import ast
import copy
import json
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import patch_tool_failure_visibility as patch

ns = {}
exec(patch.HELPER, ns)
expose = ns['tethys_expose_failed_tools']
admin = SimpleNamespace(role='admin')
member = SimpleNamespace(role='user')


def call(id='a', status='completed', hidden=True):
    return {'type': 'function_call', 'id': id, 'call_id': id, 'name': 'call_tool',
            'arguments': '{"bad":', 'status': status, 'hidden': hidden}


def result(id='a', status='failed'):
    return {'type': 'function_call_output', 'call_id': id, 'status': status,
            'output': [{'type': 'input_text', 'text': 'Error: Tool arguments must be a complete JSON object.'}]}


class VisibilityTest(unittest.TestCase):
    def test_hidden_dispatch_failure(self):
        items = [call(), result()]
        before = copy.deepcopy(items)
        expose(items, admin)
        self.assertEqual(items[0], {**before[0], 'status': 'failed', 'hidden': False})
        self.assertEqual(items[1], before[1])
        # Snapshot reapplies metadata; next projection must unhide again.
        items[0]['hidden'] = True
        expose(items, admin)
        self.assertIs(items[0]['hidden'], False)

    def test_non_admin_and_missing_role_unchanged(self):
        for who in (member, None, SimpleNamespace(role='pending')):
            items = [call(), result()]
            before = copy.deepcopy(items)
            expose(items, who)
            self.assertEqual(items, before)

    def test_batch_isolation_and_success_remains_hidden(self):
        items = [call('a'), call('b'), result('b', 'completed'), result('a'),
                 call('c', 'in_progress'), call('d', 'pending'), call('e', 'failed')]
        expose(items, admin)
        self.assertEqual([x['hidden'] for x in items if x['type'] == 'function_call'],
                         [False, True, True, True, False])
        self.assertEqual(items[1]['status'], 'completed')

    def test_uncorrelated_failure(self):
        items = [call(), result('other'), {'type':'function_call_output','status':'failed'}]
        before = copy.deepcopy(items)
        expose(items, admin)
        self.assertEqual(items, before)

    def test_nonhidden_failure_status_corrected(self):
        items = [call(hidden=False), result()]
        expose(items, admin)
        self.assertEqual(items[0]['status'], 'failed')

    def test_patch_anchors_idempotent(self):
        # A minimal parseable fixture uses exactly the reviewed hooks.
        source = (
            'def f():\n    if True:\n        if True:\n' + patch.OLD_FULL +
            '                return output\n'
            'async def g():\n    if True:\n        if True:\n' + patch.OLD_RESUME +
            'def h(parsed):\n' + patch.OLD_CLASSIFY + '    return bool(error)\n'
        )
        patched = patch.patch(source)
        self.assertEqual(patch.patch(patched), patched)
        with self.assertRaises(ValueError):
            patch.patch(source.replace('def full_output', 'def unknown'))
        with self.assertRaises(ValueError):
            patch.patch(patched.replace('tethys_expose_failed_tools(output, user)', 'pass'))

    def test_terminal_classification(self):
        source = 'def classify(parsed):\n' + patch.NEW_CLASSIFY + '    return bool(error)\n'
        scope = {}
        exec(source, scope)
        classify = scope['classify']
        success = {'ok': True, 'exit_code': 0, 'timed_out': False, 'output': 'ok'}
        self.assertFalse(classify(success))
        for changes in ({'ok': False}, {'exit_code': 1}, {'timed_out': True}):
            self.assertTrue(classify({**success, **changes}))
        self.assertFalse(classify({'exit_code': 1, 'output': 'ordinary data'}))
        self.assertFalse(classify({'ok': True, 'exit_code': True, 'timed_out': False, 'output': 'x'}))


if __name__ == '__main__':
    unittest.main()
