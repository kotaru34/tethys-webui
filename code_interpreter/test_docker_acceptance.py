"""Real Docker acceptance, run only against a disposable dedicated daemon."""
import asyncio
import os
import unittest

from aiohttp import web, ClientSession
from broker import Broker, MAX_REQUEST
from tethys_code_client import Settings, execute
from tethys_code_protocol import pack, unpack


@unittest.skipUnless(os.environ.get("TETHYS_DOCKER_ACCEPTANCE") == "1", "requires disposable Docker daemon")
class SandboxAcceptance(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.broker = Broker()
        app = web.Application(client_max_size=MAX_REQUEST)
        app.router.add_post("/v1/execute", self.broker.handle)
        app.cleanup_ctx.append(self.broker.lifecycle)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.settings = Settings("http://127.0.0.1:" + str(self.runner.addresses[0][1]), self.broker.token, 20)

    async def asyncTearDown(self):
        await self.runner.cleanup()

    async def run_code(self, code, user="alice", chat="one", settings=None, **kwargs):
        return await execute(settings or self.settings, code=code, user_id=user, chat_id=chat, **kwargs)

    async def test_real_sandbox(self):
        a = await self.run_code("x = 42; print('hello'); open('marker','w').write('alice')")
        self.assertEqual(a["status"], "success", a)
        self.assertIn("hello", a["stdout"])
        a = await self.run_code("x + 1")
        self.assertEqual(a["result"], "43", a)
        for user, chat in (("bob", "one"), ("alice", "two")):
            other = await self.run_code("import os; print('x' in globals(), os.path.exists('marker'))", user, chat)
            self.assertEqual(other["stdout"].strip(), "False False", other)
        error = await self.run_code("raise ValueError('test error')")
        self.assertEqual(error["status"], "error", error)
        self.assertIn("ValueError", error["stderr"])
        a = await self.run_code("x")
        self.assertEqual(a["result"], "42", a)
        probe = await self.run_code("""import os, socket
print(os.getuid(), os.path.exists('/var/run/docker.sock'), os.path.exists('/run/secrets'))
print('CapEff:' + open('/proc/self/status').read().split('CapEff:')[1].splitlines()[0].strip())
s = socket.socket()
s.settimeout(1)
try:
    s.connect(('1.1.1.1', 443))
    print('network open')
except OSError:
    print('network blocked')
try:
    open('/opt/tethys/worker.py', 'w')
    print('root writable')
except OSError:
    print('root read-only')
import numpy, pandas, matplotlib
print(numpy.arange(4).sum())
""")
        self.assertEqual(probe["status"], "success", probe)
        self.assertIn("65532 False False", probe["stdout"])
        self.assertIn("CapEff:0000000000000000", probe["stdout"])
        self.assertIn("network blocked", probe["stdout"])
        self.assertIn("root read-only", probe["stdout"])
        self.assertIn("\n6", probe["stdout"])
        output = await self.run_code("print('x' * 300000)")
        self.assertIn("[output truncated]", output["stdout"])
        short = Settings(self.settings.url, self.settings.token, 2)
        timed = await self.run_code("while True: pass", settings=short)
        self.assertEqual(timed["status"], "timeout", timed)
        again = await self.run_code("'x' in globals()")
        self.assertEqual(again["result"], "False", again)
        async with ClientSession() as session:
            async with session.post(self.settings.url + "/v1/execute", json={}) as r:
                self.assertEqual(r.status, 401)

    async def test_files_and_quota(self):
        result = await self.run_code(
            "from pathlib import Path; Path('report.csv').write_bytes(Path('input-test.csv').read_bytes() + b'\\n42')",
            files=[pack("input-test.csv", b"value")], exports=["report.csv"])
        self.assertEqual(result["status"], "success", result)
        self.assertEqual(unpack(result["artifacts"]), [("report.csv", b"value\n42")])
        result = await self.run_code("import os; os.symlink('/etc/passwd','bad.txt')", exports=["bad.txt"])
        self.assertEqual(result["status"], "error", result)
        self.assertFalse(result.get("artifacts"))
        result = await self.run_code("from pathlib import Path; print(Path('input-test.csv').exists())", user="bob")
        self.assertEqual(result["stdout"].strip(), "False")
        for chat in ("two", "three"):
            self.assertEqual((await self.run_code("print(1)", chat=chat))["status"], "success")
        self.assertEqual((await self.run_code("print(1)", chat="four"))["status"], "busy")
