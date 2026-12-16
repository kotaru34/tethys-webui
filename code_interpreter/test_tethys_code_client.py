"""Run: python -m unittest discover -s code_interpreter -p 'test_*.py'."""
import json
import unittest

from aiohttp import web
from tethys_code_client import (
    MAX_CODE_BYTES, Settings, decode_reply, execute, request_payload, session_scope,
)


class ContractTests(unittest.TestCase):
    def test_scope_is_stable_and_separates_users_and_chats(self):
        scope = session_scope("alice", "chat1")
        self.assertEqual(scope, session_scope("alice", "chat1"))
        self.assertNotEqual(scope, session_scope("bob", "chat1"))
        self.assertNotEqual(scope, session_scope("alice", "chat2"))
        self.assertNotEqual(session_scope("a:b", "c"), session_scope("a", "b:c"))
        for bad in (None, "", " ", 42):
            with self.assertRaises(ValueError):
                session_scope(bad, "chat")

    def test_config(self):
        Settings("https://sandbox.example", "token")
        Settings("http://127.0.0.1:8080", "token")
        for url in ("http://sandbox.example", "file:///tmp/x",
                    "https://user:pass@example.com", "https://example.com/a",
                    "https://example.com/?token=x"):
            with self.assertRaises(ValueError):
                Settings(url, "token")
        self.assertNotIn("sensitive-token", repr(Settings("https://example.com", "sensitive-token")))

    def test_bounds_and_reply(self):
        with self.assertRaises(ValueError):
            request_payload("x" * (MAX_CODE_BYTES + 1), "a", "b", 10)
        data = {"version": 1, "request_id": "id", "status": "error",
                "stdout": "", "stderr": "NameError", "result": ""}
        self.assertEqual(decode_reply(json.dumps(data).encode(), "id")["status"], "error")
        with self.assertRaises(ValueError):
            decode_reply(json.dumps(data).encode(), "wrong")
        for bad in ("unknown", None, ["success"]):
            with self.assertRaises((ValueError, TypeError)):
                decode_reply(json.dumps(dict(data, status=bad)).encode(), "id")


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.mode = "success"
        app = web.Application()
        app.router.add_post("/v1/execute", self.handler)
        app.router.add_get("/redirect-target", self.redirect_target)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.settings = Settings("http://127.0.0.1:" + str(self.runner.addresses[0][1]), "test-token", 5)

    async def asyncTearDown(self):
        await self.runner.cleanup()

    async def redirect_target(self, request):
        self.calls.append("redirect")
        return web.Response()

    async def handler(self, request):
        payload = await request.json()
        self.calls.append((request.headers.get("Authorization"), payload))
        if self.mode == "redirect":
            raise web.HTTPSeeOther("/redirect-target")
        if self.mode == "bad":
            return web.json_response({"status": "success"})
        return web.json_response({"version": 1, "request_id": payload["request_id"],
            "status": self.mode, "stdout": "hello" if self.mode == "success" else "",
            "stderr": "NameError" if self.mode == "error" else "", "result": ""})

    async def run_code(self):
        return await execute(self.settings, code="print('hello')", user_id="alice", chat_id="chat")

    async def test_server_reply_and_auth(self):
        result = await self.run_code()
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["stdout"], "hello")
        auth, payload = self.calls[0]
        self.assertEqual(auth, "Bearer test-token")
        self.assertEqual(payload["session_id"], session_scope("alice", "chat"))
        self.assertNotIn("user_id", payload)
        self.assertEqual(payload["owner_scope"], session_scope("alice", "tethys-code-owner-v1"))

    async def test_error_not_success(self):
        self.mode = "error"
        self.assertEqual((await self.run_code())["status"], "error")

    async def test_no_redirect_or_retry(self):
        self.mode = "redirect"
        self.assertEqual((await self.run_code())["status"], "unavailable")
        self.assertEqual(len(self.calls), 1)

    async def test_malformed_reply(self):
        self.mode = "bad"
        self.assertEqual((await self.run_code())["status"], "unavailable")

    async def test_missing_scope_fails_before_network(self):
        result = await execute(self.settings, code="print(1)", user_id="", chat_id="chat")
        self.assertEqual(result["status"], "error")
        self.assertEqual(self.calls, [])
