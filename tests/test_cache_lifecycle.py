import asyncio
import importlib.util
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('cache_lifecycle', ROOT/'cache_lifecycle/lifecycle.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class TestLedger(unittest.IsolatedAsyncioTestCase):
    async def test_stable_agent_scope_and_deleted_chat_outbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'cache.sqlite3'
            book = m.Ledger(path)
            a = 'http://10.0.0.1:8080/v1'
            b = 'http://10.0.0.2:8080/v1'
            key = book.bind('chat-one', a)
            self.assertEqual(key, book.bind('chat-one', b))
            other = book.bind('chat-two', a)
            self.assertNotEqual(key, other)
            book.retire(['chat-one'], True)
            self.assertIsNone(book.bind('chat-one', a))
            self.assertEqual(book.active_ids(), ['chat-two'])
            self.assertEqual(other, book.bind('chat-two', a))
            book = m.Ledger(path)
            resolve = AsyncMock(return_value={})
            first = AsyncMock(return_value=False)
            await m.drain_once(book, resolve, first, now=100)
            self.assertEqual(first.await_count, 2)
            self.assertEqual(book.due(100), [])
            second = AsyncMock(return_value=True)
            await m.drain_once(book, resolve, second, now=200)
            self.assertEqual(second.await_count, 2)
            self.assertEqual({call.args[1] for call in second.await_args_list}, {key})
            self.assertEqual(book.due(10000), [])

    async def test_edit_rotates_key_without_invalidating_new_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = m.Ledger(Path(tmp)/'cache.sqlite3')
            url = 'http://127.0.0.1:8080/v1'
            old = book.bind('chat', url)
            book.retire(['chat'], False)
            new = book.bind('chat', url)
            self.assertNotEqual(old, new)
            book.retire(['unknown'], True)
            self.assertIsNone(book.bind('unknown', url))
            transport = AsyncMock(return_value=True)
            await m.drain_once(book, AsyncMock(return_value={}), transport)
            transport.assert_awaited_once_with(url, old, {})
            self.assertEqual(new, book.bind('chat', url))

    async def test_outbound_scope_server_owned(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = m.Ledger(Path(tmp)/'cache.sqlite3')
            url = 'http://127.0.0.1:8080/v1'
            user = types.SimpleNamespace(id='user')
            chats = types.SimpleNamespace(Chats=types.SimpleNamespace(
                get_chat_metadata_by_id=AsyncMock(return_value=types.SimpleNamespace(user_id='user'))))
            with patch.dict('sys.modules', {'open_webui.models.chats': chats}), patch.object(m,'ledger',return_value=book), patch.object(m,'supports',new=AsyncMock(return_value=True)):
                body = {'prompt_cache_key':'owui-cache-forged'}
                await m.inject(body, {'chat_id':'chat'}, user, url, {})
                key = body['prompt_cache_key']
                self.assertNotEqual(key, 'owui-cache-forged')
                second = {}
                await m.inject(second, {'chat_id':'chat'}, user, url, {})
                self.assertEqual(second['prompt_cache_key'], key)
                background = {'prompt_cache_key':'owui-cache-forged'}
                await m.inject(background, {'chat_id':'chat','task':'title'}, user, url, {})
                self.assertNotIn('prompt_cache_key', background)
                chats.Chats.get_chat_metadata_by_id.return_value = types.SimpleNamespace(user_id='different')
                forged = {'prompt_cache_key':'owui-cache-forged'}
                await m.inject(forged, {'chat_id':'chat'}, user, url, {})
                self.assertNotIn('prompt_cache_key', forged)

    def test_explicit_and_local_only(self):
        self.assertTrue(m.eligible_url('http://172.17.0.1:8080/v1'))
        self.assertTrue(m.eligible_url('http://host.docker.internal:8080/v1'))
        self.assertFalse(m.eligible_url('http://host.docker.internal.example.com:8080/v1'))
        self.assertFalse(m.eligible_url('https://api.openai.com/v1'))
        self.assertFalse(m.eligible_url('http://169.254.169.254/v1'))
        with patch.dict(os.environ, {'TETHYS_NINFER_CACHE_URLS':'http://ninfer:8080/v1'}):
            self.assertTrue(m.eligible_url('http://ninfer:8080/v1'))
            self.assertFalse(m.eligible_url('http://ninfer:9999/v1'))
