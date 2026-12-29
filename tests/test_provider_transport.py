"""No network or model calls: synthetic retry and termination regression tests."""
import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from types import SimpleNamespace
import aiohttp
import patch_provider_transport as p

ns = {}
exec(p.HELPER_SOURCE, ns)
invoke = ns['request_inference']
terminate = ns['termination']
URL = 'http://host.docker.internal:8080/v1/chat/completions'


def response(status=200, marked=False):
    return SimpleNamespace(status=status, headers={'X-Tethys-Transport-Retryable': '1'} if marked else {},
                           close=MagicMock())


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def call(self, session, url=URL, eligible=True, data='{}'):
        with patch.object(asyncio, 'sleep', AsyncMock()) as sleep:
            result = await invoke(session, eligible=eligible, method='POST', url=url, data=data,
                                  headers={'Authorization': 'fixture'})
        return result, sleep

    async def test_preheader_disconnect_retries_same_payload(self):
        final = response()
        session = SimpleNamespace(request=AsyncMock(side_effect=[aiohttp.ServerDisconnectedError(), final]))
        actual, sleep = await self.call(session)
        self.assertIs(actual, final)
        self.assertEqual(session.request.await_args_list[0], session.request.await_args_list[1])
        sleep.assert_awaited_once_with(.25)
        session = SimpleNamespace(request=AsyncMock(side_effect=[ConnectionResetError(), final]))
        self.assertIs((await self.call(session))[0], final)

    async def test_only_tagged_proxy_errors_retried(self):
        first, final = response(503, True), response()
        session = SimpleNamespace(request=AsyncMock(side_effect=[first, final]))
        self.assertIs((await self.call(session))[0], final)
        first.close.assert_called_once()
        for code in (400, 429, 500, 502, 503):
            first = response(code)
            session = SimpleNamespace(request=AsyncMock(return_value=first))
            self.assertIs((await self.call(session))[0], first)
            session.request.assert_awaited_once()
            first.close.assert_not_called()

    async def test_no_retry_external_or_noneligible(self):
        for url, eligible in (('https://api.openai.com/v1/chat/completions', True),
                              ('http://host.docker.internal:8081/v1/chat/completions', True),
                              ('http://host.docker.internal:8080/v1/chat/completions?x=1', True),
                              (URL, False)):
            s = SimpleNamespace(request=AsyncMock(side_effect=aiohttp.ServerDisconnectedError()))
            with self.assertRaises(aiohttp.ServerDisconnectedError):
                await self.call(s,url,eligible)
            s.request.assert_awaited_once()

    async def test_bounded_and_cancel_propagates(self):
        s = SimpleNamespace(request=AsyncMock(side_effect=aiohttp.ServerDisconnectedError()))
        with self.assertRaises(aiohttp.ServerDisconnectedError):
            await self.call(s)
        self.assertEqual(s.request.await_count, 3)
        s = SimpleNamespace(request=AsyncMock(side_effect=asyncio.CancelledError()))
        with self.assertRaises(asyncio.CancelledError):
            await self.call(s)
        s.request.assert_awaited_once()

    async def test_no_replay_after_headers_and_no_timeout_retry(self):
        final = response(200)
        s = SimpleNamespace(request=AsyncMock(return_value=final))
        self.assertIs((await self.call(s))[0], final)
        s.request.assert_awaited_once()
        s = SimpleNamespace(request=AsyncMock(side_effect=asyncio.TimeoutError()))
        with self.assertRaises(asyncio.TimeoutError):
            await self.call(s)
        s.request.assert_awaited_once()

    def test_explicit_termination(self):
        self.assertEqual(terminate('stop'), 'completed')
        self.assertEqual(terminate('length'), 'incomplete')
        self.assertEqual(terminate('tool_calls'), 'tool_calls')
        self.assertEqual(terminate(None), 'unknown')
        self.assertEqual(terminate('stop', cancelled=True), 'cancelled')
        self.assertEqual(terminate('tool_calls', error_seen=True), 'error')

    def test_patch_anchors_idempotent(self):
        router = 'async def generate_chat_completion():\n    try:\n' + p.OLD_REQUEST + '\n    except Exception:\n        raise\n'
        r = p.patch_router(router)
        self.assertEqual(p.patch_router(r), r)
        m = p.OLD_STATE + p.OLD_EMIT + p.OLD_FINAL + p.OLD_CANCEL + p.OLD_EXCEPTION
        self.assertEqual(p.patch_middleware(p.patch_middleware(m)), p.patch_middleware(m))
        with self.assertRaises(ValueError):
            p.patch_router('async def generate_chat_completion(): pass')


if __name__ == '__main__':
    unittest.main()
