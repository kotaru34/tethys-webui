import asyncio
import ast
import contextlib
import io
import json
import tempfile
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import patch_tool_retry_reasoning as patch

ns = {}
exec(patch.HELPERS, ns)
count = ns['tethys_retry_round']
fast = ns['tethys_fast_retry']
scope = ns['tethys_retry_scope']
apply = ns['tethys_maybe_retry_payload']
admin = SimpleNamespace(role='admin')
member = SimpleNamespace(role='user', id='member-id')
ns['tethys_load_retry_config'] = lambda: ns['tethys_validate_retry_config']({})
payload = {'reasoning_effort': 'medium', 'thinking_budget': 40960,
           'enable_thinking': True, 'max_tokens': 81920,
           'chat_template_kwargs': {'enable_thinking': True, 'preserve_thinking': True},
           'messages': [{'role': 'tool', 'content': 'Error: invalid JSON'}]}


def result(status, text='Error: invalid JSON'):
    return {'type': 'function_call_output', 'status': status,
            'output': [{'type': 'input_text', 'text': text}]}


class RoundTests(unittest.TestCase):
    def test_rounds_restore_and_bound(self):
        failure = [result('failed')]
        success = [result('completed')]
        self.assertEqual(count(0, failure), 1)
        self.assertTrue(fast(1, failure, False, admin))
        self.assertTrue(fast(count(1, failure), failure, False, admin))
        self.assertFalse(fast(count(2, failure), failure, False, admin))
        self.assertEqual(count(3, failure), 4)
        self.assertEqual(count(3, success), 0)
        self.assertTrue(fast(count(0, failure), failure, False, admin))

    def test_mixed_round_and_false_positive(self):
        self.assertTrue(fast(count(0, [result('completed'), result('failed')]),
                             [result('completed'), result('failed')], False, admin))
        self.assertEqual(count(0, [result('completed'), {'type':'message','status':'failed'}]), 0)

    def test_no_retry_for_stop_or_denial_or_non_admin(self):
        fail = [result('failed')]
        self.assertFalse(fast(1, fail, True, admin))
        self.assertFalse(fast(1, fail, False, member))
        for text in ['Error: tool call was not approved.', 'Permission denied',
                     'retry_disposition=stop_unchanged', 'Access denied']:
            self.assertFalse(fast(1, [result('failed', text)], False, admin))


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.old = ns['tethys_load_retry_config']
        self.config = ns['tethys_validate_retry_config']({})
        ns['tethys_load_retry_config'] = lambda: self.config

    def tearDown(self):
        ns['tethys_load_retry_config'] = self.old

    def test_scopes_and_selected_users(self):
        failure = [result('failed')]
        self.assertIsNone(fast(1, failure, False, member))
        self.config.update(scope='all')
        self.assertEqual(fast(1, failure, False, member), ('fast', None))
        self.assertIsNone(fast(1, failure, False, SimpleNamespace(role='pending')))
        self.config.update(scope='selected', user_ids=['member-id'])
        self.assertEqual(fast(1, failure, False, member), ('fast', None))
        self.assertIsNone(fast(1, failure, False, SimpleNamespace(role='user', id='other')))
        self.assertEqual(fast(1, failure, False, admin), ('fast', None))
        self.config.update(scope='off')
        self.assertIsNone(fast(1, failure, False, admin))

    def test_threshold_and_forced_presets(self):
        failure = [result('failed')]
        for threshold in (1, 3, 10, 100):
            self.config.update(force_after=threshold, force_mode='high')
            if threshold > 1:
                self.assertEqual(fast(threshold-1, failure, False, admin), ('fast', None))
            self.assertEqual(fast(threshold, failure, False, admin), ('force', 40960))
        self.config.update(force_after=2, force_mode='custom', force_budget=1234)
        self.assertEqual(fast(2, failure, False, admin), ('force', 1234))
        self.assertEqual(fast(3, failure, False, admin), ('force', 1234))
        self.assertIsNone(fast(0, [result('completed')], False, admin))
        self.assertIsNone(fast(2, failure, True, admin))

    def test_strict_validation(self):
        validate = ns['tethys_validate_retry_config']
        for invalid in ({'scope':'bad'}, {'force_after':0}, {'force_after':True}, {'force_after':101},
                        {'force_budget':0}, {'force_mode':'invalid'}, {'user_ids':'x'}, {'unknown':1}):
            with self.assertRaises((ValueError, TypeError)):
                validate(invalid)

    def test_configuration_writer_atomic_updates_and_reset(self):
        tree = ast.parse((Path(__file__).resolve().parents[1] / 'ops/hotfix-tool-retry-reasoning.py').read_text())
        expression = next(node.value for node in tree.body if isinstance(node, ast.Assign)
                          and any(isinstance(t, ast.Name) and t.id == 'CONFIG_COMMAND' for t in node.targets))
        body = ast.literal_eval(expression.right)
        isolated = {}
        exec(patch.CONFIG_SOURCE, isolated)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            isolated['tethys_retry_config_path'] = lambda: path
            def command(action, changes):
                original = sys.argv
                try:
                    sys.argv = ['config', action, json.dumps(changes)]
                    with contextlib.redirect_stdout(io.StringIO()):
                        exec(body, isolated)
                finally:
                    sys.argv = original
            command('configure', {'scope':'all', 'force_after':4})
            command('configure', {'force_mode':'high'})
            actual = json.loads(path.read_text())
            self.assertEqual((actual['scope'], actual['force_after'], actual['force_mode']), ('all', 4, 'high'))
            original = path.read_bytes()
            with self.assertRaises(ValueError):
                command('configure', {'force_after':0})
            self.assertEqual(path.read_bytes(), original)
            command('show', {})
            self.assertEqual(path.read_bytes(), original)
            command('reset', {})
            self.assertEqual(json.loads(path.read_text())['scope'], 'admins')

    def test_live_config_read_and_fail_closed(self):
        isolated = {}
        exec(patch.CONFIG_SOURCE, isolated)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            isolated['tethys_retry_config_path'] = lambda: path
            load = isolated['tethys_load_retry_config']
            self.assertEqual(load()['scope'], 'admins')
            path.write_text(json.dumps({'scope':'all', 'force_after':5, 'force_mode':'medium'}))
            self.assertEqual(load()['force_after'], 5)
            self.assertEqual(load()['scope'], 'all')
            path.write_text('{invalid')
            self.assertEqual(load()['scope'], 'off')



class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def invoke(self, request, *, metadata=None, compatible=True, user=admin, supports=None):
        supports = supports if supports is not None else AsyncMock(return_value=True)
        return await apply(request, payload, metadata or {}, user, 'http://host.docker.internal:8080/v1',
                           {'Authorization': 'example', 'X-Other': 'not forwarded'},
                           compatible=compatible, supports=supports)

    async def test_one_request_only(self):
        request = object()
        supports = AsyncMock(return_value=True)
        with scope(request, ('fast', None)):
            changed = await self.invoke(request, supports=supports)
        self.assertEqual(changed['reasoning_effort'], 'none')
        self.assertIs(changed['enable_thinking'], False)
        self.assertNotIn('thinking_budget', changed)
        self.assertEqual(changed['max_tokens'], payload['max_tokens'])
        self.assertIs(changed['messages'], payload['messages'])
        self.assertIs(changed['chat_template_kwargs']['enable_thinking'], False)
        self.assertIs(payload['chat_template_kwargs']['enable_thinking'], True)
        self.assertEqual(payload['thinking_budget'], 40960)
        supports.assert_awaited_once_with('http://host.docker.internal:8080/v1', {'Authorization': 'example'})
        self.assertIs(await self.invoke(request), payload)

    async def test_forced_provider_payload_and_cap(self):
        request = object()
        with scope(request, ('force', 40960)):
            changed = await self.invoke(request)
            self.assertEqual(changed['reasoning_effort'], 'medium')
            self.assertIs(changed['enable_thinking'], True)
            self.assertEqual(changed['thinking_budget'], 40960)
        limited = ns['tethys_retry_payload']({'reasoning_effort':'none', 'enable_thinking':False,
                                            'max_tokens':4096}, ('force', 40960))
        self.assertEqual(limited['thinking_budget'], 3072)
        self.assertEqual(limited['max_tokens'], 4096)
        self.assertIs(limited['enable_thinking'], True)
        original = ns['tethys_load_retry_config']
        try:
            ns['tethys_load_retry_config'] = lambda: ns['tethys_validate_retry_config']({'scope':'all'})
            with scope(request, ('force', 800)):
                self.assertEqual((await self.invoke(request, user=member))['thinking_budget'], 800)
        finally:
            ns['tethys_load_retry_config'] = original

    async def test_unsupported_and_auxiliary(self):
        request = object()
        supports = AsyncMock(return_value=True)
        with scope(request, ('fast', None)):
            self.assertIs(await self.invoke(request, compatible=False, supports=supports), payload)
            self.assertIs(await self.invoke(request, metadata={'task':'title'}, supports=supports), payload)
            self.assertIs(await self.invoke(request, user=member, supports=supports), payload)
            self.assertIs(await self.invoke(object(), supports=supports), payload)
            supports.assert_not_awaited()
            self.assertIs(await self.invoke(request, supports=AsyncMock(return_value=False)), payload)

    async def test_concurrent_requests_and_exception(self):
        first, second = object(), object()
        started = asyncio.Event()
        release = asyncio.Event()
        async def recovery():
            with scope(first, ('fast', None)):
                started.set()
                await release.wait()
                self.assertEqual((await self.invoke(first))['reasoning_effort'], 'none')
        task = asyncio.create_task(recovery())
        await started.wait()
        self.assertIs(await self.invoke(second), payload)
        self.assertIs(await self.invoke(first), payload)
        release.set()
        await task
        with self.assertRaises(RuntimeError):
            with scope(first, ('fast', None)):
                raise RuntimeError('simulated failure')
        self.assertIs(await self.invoke(first), payload)


class PatchTests(unittest.TestCase):
    def test_exact_anchors_and_idempotence(self):
        m = '                tool_call_iterations = 0\n' + patch.OLD_CALL
        r = patch.OLD_ROUTER
        self.assertEqual(patch.patch_middleware(patch.patch_middleware(m)), patch.patch_middleware(m))
        self.assertEqual(patch.patch_router(patch.patch_router(r)), patch.patch_router(r))
        v1 = patch.NEW_ROUTER + patch.V1_HELPERS
        self.assertEqual(patch.patch_router(v1), patch.patch_router(r))
        with self.assertRaises(ValueError):
            patch.patch_middleware(m.replace(patch.OLD_CALL, ''))
        with self.assertRaises(ValueError):
            patch.patch_router('missing gate')

if __name__ == '__main__':
    unittest.main()
