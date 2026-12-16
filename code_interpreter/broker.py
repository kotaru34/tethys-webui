"""Dedicated Linux sandbox broker. Never run on the production Docker daemon."""
import asyncio
import contextlib
import hmac
import json
import os
import re
import ssl
import time
import uuid
from dataclasses import dataclass

from aiohttp import web
from tethys_code_protocol import MAX_WIRE_BYTES, names, unpack

MAX_REQUEST = MAX_WIRE_BYTES
MAX_REPLY = MAX_WIRE_BYTES
MAX_CODE = 256 * 1024
LABEL = "org.tethys.sandbox=code-v1"
SCOPE = re.compile(r"[0-9a-f]{64}")
REQUEST_ID = re.compile(r"[0-9a-f]{32}")


def bounded_env(name, default, low, high):
    value = int(os.environ.get(name, str(default)))
    if not low <= value <= high:
        raise ValueError(f"Invalid {name}")
    return value


def reply(request_id, status, stderr="", stdout="", result="", artifacts=None):
    return web.json_response(dict(version=1, request_id=request_id, status=status,
                                  stdout=stdout, stderr=stderr, result=result, artifacts=artifacts or []))


@dataclass
class Session:
    name: str
    proc: asyncio.subprocess.Process
    owner: str
    last_used: float
    busy: bool = True
    paused: bool = False


async def docker(*args, capture=False, timeout=15):
    p = await asyncio.create_subprocess_exec(
        "docker", *args, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE if capture else asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(p.communicate(), timeout)
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            p.kill()
        await p.wait()
        raise
    if p.returncode:
        raise RuntimeError("Docker operation failed")
    return out or b""


class Broker:
    def __init__(self):
        self.image = os.environ["TETHYS_SANDBOX_IMAGE"]
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", self.image):
            raise ValueError("Sandbox image must be an immutable local image ID")
        self.token = os.environ["TETHYS_CODE_INTERPRETER_TOKEN"]
        if len(self.token) < 32 or not self.token.isascii():
            raise ValueError("Broker requires a strong service token")
        self.max_sessions = bounded_env("TETHYS_SANDBOX_MAX_SESSIONS", 8, 1, 64)
        self.max_active = bounded_env("TETHYS_SANDBOX_MAX_ACTIVE", 2, 1, 16)
        self.max_per_owner = bounded_env("TETHYS_SANDBOX_MAX_PER_OWNER", 3, 1, 16)
        self.max_active_per_owner = bounded_env("TETHYS_SANDBOX_MAX_ACTIVE_PER_OWNER", 1, 1, 16)
        self.ttl = bounded_env("TETHYS_SANDBOX_IDLE_SECONDS", 1800, 60, 86400)
        self.sessions = {}
        self.lock = asyncio.Lock()
        self.active = 0

    async def start(self):
        await docker("image", "inspect", self.image)
        if (await docker("info", "--format", "{{.CgroupVersion}}", capture=True)).strip() != b"2":
            raise RuntimeError("Sandbox broker requires cgroup v2")
        # One broker per dedicated daemon; remove abandoned containers after restart.
        names = (await docker("ps", "-aq", "--filter", "label=" + LABEL, capture=True)).decode().split()
        for name in names:
            with contextlib.suppress(Exception):
                await docker("unpause", name)
            await docker("rm", "-f", name)

    async def spawn(self, owner):
        name = "tethys-code-" + uuid.uuid4().hex
        args = [
            "docker", "run", "--rm", "-i", "--pull=never", "--name", name,
            "--label", LABEL, "--network=none", "--read-only", "--cap-drop=ALL",
            "--log-driver=none", "--ipc=private", "--shm-size=32m",
            "--security-opt=no-new-privileges", "--user=65532:65532",
            "--memory=768m", "--memory-swap=768m", "--cpus=1", "--pids-limit=64",
            "--ulimit", "nofile=256:256", "--ulimit", "core=0:0",
            "--tmpfs", "/workspace:rw,nosuid,nodev,noexec,size=256m,mode=1777",
            "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=128m,mode=1777",
            "--env", "HOME=/workspace", "--env", "MPLCONFIGDIR=/tmp/matplotlib",
            "--env", "OPENBLAS_NUM_THREADS=1", "--env", "OMP_NUM_THREADS=1",
            "--workdir", "/workspace", self.image,
        ]
        p = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=MAX_REPLY + 1)
        return Session(name, p, owner, time.monotonic())

    async def destroy(self, session):
        # Kill the actual container, not just the attached Docker CLI.
        with contextlib.suppress(Exception):
            await docker("unpause", session.name)
        try:
            await docker("rm", "-f", session.name)
        except Exception:
            pass
        if session.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                session.proc.kill()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(session.proc.wait(), 5)
        # A failed removal must not silently release a live container.
        try:
            remaining = await docker("ps", "-aq", "--filter", "name=^/" + session.name + "$", capture=True)
            if remaining.strip():
                raise RuntimeError("Sandbox cleanup failed")
        except Exception:
            # Stop allocating new sandboxes until an operator restarts the broker.
            self.max_sessions = 0

    async def sweep(self):
        while True:
            await asyncio.sleep(15)
            async with self.lock:
                for key, s in list(self.sessions.items()):
                    if not s.busy and (s.proc.returncode is not None or time.monotonic()-s.last_used > self.ttl):
                        await self.destroy(s)
                        self.sessions.pop(key, None)

    async def handle(self, request):
        auth = request.headers.get("Authorization", "")
        if not hmac.compare_digest(auth.encode("utf-8"), ("Bearer " + self.token).encode("utf-8")):
            raise web.HTTPUnauthorized()
        try:
            p = await request.json()
            if not isinstance(p, dict) or type(p.get("version")) is not int or p["version"] != 1:
                raise ValueError()
            rid, scope, owner, code, timeout = (p[k] for k in ("request_id", "session_id", "owner_scope", "code", "timeout_seconds"))
            if not isinstance(rid, str) or not REQUEST_ID.fullmatch(rid):
                raise ValueError()
            if not isinstance(owner, str) or not SCOPE.fullmatch(owner):
                raise ValueError()
            if not isinstance(scope, str) or not SCOPE.fullmatch(scope):
                raise ValueError()
            if not isinstance(code, str) or not code.strip() or len(code.encode("utf-8")) > MAX_CODE:
                raise ValueError()
            if type(timeout) is not int or not 1 <= timeout <= 600:
                raise ValueError()
            files, exports = p.get("files", []), p.get("exports", [])
            unpack(files)
            names(exports)
        except (ValueError, KeyError, TypeError, UnicodeError):
            raise web.HTTPBadRequest()
        async with self.lock:
            if self.max_sessions == 0:
                return reply(rid, "unavailable", "Sandbox cleanup fault; operator intervention required")
            s = self.sessions.get(scope)
            if s and s.owner != owner:
                return reply(rid, "error", "Sandbox scope mismatch")
            owner_sessions = [v for v in self.sessions.values() if v.owner == owner]
            if (self.active >= self.max_active or (s and s.busy)
                    or sum(v.busy for v in owner_sessions) >= self.max_active_per_owner):
                return reply(rid, "busy", "Sandbox execution capacity busy")
            if s and s.proc.returncode is not None:
                await self.destroy(s)
                self.sessions.pop(scope, None)
                s = None
            if s is None:
                if len(self.sessions) >= self.max_sessions or len(owner_sessions) >= self.max_per_owner:
                    return reply(rid, "busy", "Sandbox session capacity busy")
                try:
                    s = await self.spawn(owner)
                except Exception:
                    return reply(rid, "unavailable", "Sandbox failed to start")
                self.sessions[scope] = s
            s.busy = True
            self.active += 1
        keep = False
        try:
            async with asyncio.timeout(timeout):
                if s.paused:
                    await docker("unpause", s.name)
                    s.paused = False
                wire = json.dumps({"request_id": rid, "code": code, "files": files, "exports": exports}, ensure_ascii=True).encode("ascii") + b"\n"
                s.proc.stdin.write(wire)
                await s.proc.stdin.drain()
                raw = await s.proc.stdout.readline()
                if not raw or len(raw) > MAX_REPLY:
                    raise ValueError()
                result = json.loads(raw)
                if (not isinstance(result, dict) or result.get("version") != 1
                        or result.get("request_id") != rid or result.get("status") not in ("success", "error")
                        or any(not isinstance(result.get(k), str) for k in ("stdout", "stderr", "result"))):
                    raise ValueError()
                artifacts = result.get("artifacts", [])
                decoded = unpack(artifacts)
                if [name for name, _ in decoded] != (exports if result["status"] == "success" else []):
                    raise ValueError("Unexpected artifacts")
                await docker("pause", s.name)
                s.paused = True
                keep = True
                return reply(rid, result["status"], result["stderr"], result["stdout"], result["result"], artifacts)
        except TimeoutError:
            return reply(rid, "timeout", "Execution timed out; session reset")
        except (ValueError, OSError, TypeError, UnicodeError, RuntimeError):
            return reply(rid, "error", "Sandbox stopped or protocol invalid; session reset")
        finally:
            async with self.lock:
                self.active -= 1
                if keep:
                    s.busy = False
                    s.last_used = time.monotonic()
                else:
                    await self.destroy(s)
                    self.sessions.pop(scope, None)

    async def lifecycle(self, app):
        await self.start()
        task = asyncio.create_task(self.sweep())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            async with self.lock:
                for s in list(self.sessions.values()):
                    await self.destroy(s)
                self.sessions.clear()


def main():
    broker = Broker()
    app = web.Application(client_max_size=MAX_REQUEST)
    app.router.add_post("/v1/execute", broker.handle)
    app.cleanup_ctx.append(broker.lifecycle)
    host = os.environ.get("TETHYS_SANDBOX_BIND", "127.0.0.1")
    cert, key = os.environ.get("TETHYS_SANDBOX_TLS_CERT"), os.environ.get("TETHYS_SANDBOX_TLS_KEY")
    tls = None
    if cert and key:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(cert, key)
    elif host not in ("127.0.0.1", "::1", "localhost"):
        raise ValueError("Non-loopback broker requires TLS")
    web.run_app(app, host=host, port=bounded_env("TETHYS_SANDBOX_PORT", 8765, 1, 65535),
                ssl_context=tls, access_log=None, handler_cancellation=False)


if __name__ == "__main__":
    main()
