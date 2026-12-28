import asyncio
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
member = SimpleNamespace(role='user')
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
        self.assertEqual(count(3, failure), 3)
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


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def invoke(self, request, *, metadata=None, compatible=True, user=admin, supports=None):
        supports = supports if supports is not None else AsyncMock(return_value=True)
        return await apply(request, payload, metadata or {}, user, 'http://host.docker.internal:8080/v1',
                           {'Authorization': 'example', 'X-Other': 'not forwarded'},
                           compatible=compatible, supports=supports)

    async def test_one_request_only(self):
        request = object()
        supports = AsyncMock(return_value=True)
        with scope(request, True):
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

    async def test_unsupported_and_auxiliary(self):
        request = object()
        supports = AsyncMock(return_value=True)
        with scope(request, True):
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
            with scope(first, True):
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
            with scope(first, True):
                raise RuntimeError('simulated failure')
        self.assertIs(await self.invoke(first), payload)


class PatchTests(unittest.TestCase):
    def test_exact_anchors_and_idempotence(self):
        m = '                tool_call_iterations = 0\n' + patch.OLD_CALL
        r = patch.OLD_ROUTER
        self.assertEqual(patch.patch_middleware(patch.patch_middleware(m)), patch.patch_middleware(m))
        self.assertEqual(patch.patch_router(patch.patch_router(r)), patch.patch_router(r))
        with self.assertRaises(ValueError):
            patch.patch_middleware(m.replace(patch.OLD_CALL, ''))
        with self.assertRaises(ValueError):
            patch.patch_router('missing gate')

if __name__ == '__main__':
    unittest.main()
