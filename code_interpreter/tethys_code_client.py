"""Trusted OWUI-to-sandbox transport. No browser callback or local exec.

This is the first development block, not yet wired into OWUI. The service
must independently enforce sandbox isolation, quotas and session ownership.
"""
import hashlib
import json
import os
import uuid
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import aiohttp

if __package__:
    from .tethys_code_protocol import MAX_WIRE_BYTES, names, unpack
else:
    from tethys_code_protocol import MAX_WIRE_BYTES, names, unpack

MAX_CODE_BYTES = 256 * 1024
MAX_REPLY_BYTES = MAX_WIRE_BYTES
STATUSES = frozenset(("success", "error", "timeout", "busy", "unavailable"))


def failure(message, status="error"):
    return {"status": status, "stdout": "", "stderr": message, "result": ""}


def session_scope(user_id, chat_id):
    """Call only with server-authenticated user and authorized chat IDs."""
    for value in (user_id, chat_id):
        if not isinstance(value, str) or not value.strip() or len(value) > 512:
            raise ValueError("Invalid execution scope")
    encoded = json.dumps([user_id, chat_id], ensure_ascii=True,
                         separators=(",", ":")).encode("ascii")
    return hashlib.sha256(b"tethys-code/v1\0" + encoded).hexdigest()


@dataclass(frozen=True)
class Settings:
    url: str
    token: str = field(repr=False)
    timeout: int = 120

    def __post_init__(self):
        parts = urlsplit(self.url)
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment or parts.path not in ("", "/")):
            raise ValueError("Invalid sandbox service origin")
        if parts.scheme == "http" and parts.hostname not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError("Remote sandbox transport requires HTTPS")
        if not self.token or not self.token.isascii() or any(
                ord(c) < 33 or ord(c) > 126 for c in self.token):
            raise ValueError("Invalid sandbox service credential")
        if not isinstance(self.timeout, int) or not 1 <= self.timeout <= 600:
            raise ValueError("Invalid sandbox execution timeout")

    @classmethod
    def from_env(cls):
        return cls(os.environ["TETHYS_CODE_INTERPRETER_URL"],
                   os.environ["TETHYS_CODE_INTERPRETER_TOKEN"],
                   int(os.environ.get("TETHYS_CODE_INTERPRETER_TIMEOUT", "120")))


def request_payload(code, user_id, chat_id, timeout, files=None, exports=None):
    if not isinstance(code, str) or not code.strip() or len(code.encode("utf-8")) > MAX_CODE_BYTES:
        raise ValueError("Invalid or oversized Python source")
    files, exports = files if files is not None else [], exports if exports is not None else []
    unpack(files)
    names(exports)
    return {"version": 1, "request_id": uuid.uuid4().hex,
            "session_id": session_scope(user_id, chat_id),
            "owner_scope": session_scope(user_id, "tethys-code-owner-v1"),
            "code": code, "timeout_seconds": timeout, "files": files, "exports": exports}


def decode_reply(raw, request_id):
    if len(raw) > MAX_REPLY_BYTES:
        raise ValueError("Sandbox response exceeds limit")
    data = json.loads(raw)
    if (not isinstance(data, dict) or data.get("version") != 1
            or data.get("request_id") != request_id
            or data.get("status") not in STATUSES):
        raise ValueError("Invalid sandbox response")
    if any(not isinstance(data.get(k), str) for k in ("stdout", "stderr", "result")):
        raise ValueError("Invalid sandbox output")
    result = {k: data[k] for k in ("status", "stdout", "stderr", "result")}
    if "artifacts" in data:
        unpack(data["artifacts"])
        result["artifacts"] = data["artifacts"]
    return result


async def execute(settings, *, code, user_id, chat_id, files=None, exports=None):
    """One bounded request; no retry or fallback after ambiguous execution."""
    try:
        payload = request_payload(code, user_id, chat_id, settings.timeout, files, exports)
    except (ValueError, UnicodeError):
        return failure("Invalid code or execution scope")
    try:
        timeout = aiohttp.ClientTimeout(total=settings.timeout + 10, connect=5)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
            async with session.post(
                settings.url.rstrip("/") + "/v1/execute",
                json=payload, allow_redirects=False,
                headers={"Authorization": "Bearer " + settings.token,
                         "Accept": "application/json"},
            ) as response:
                if response.status != 200:
                    return failure("Sandbox service unavailable", "unavailable")
                raw = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    raw.extend(chunk)
                    if len(raw) > MAX_REPLY_BYTES:
                        return failure("Sandbox response exceeds limit")
                result = decode_reply(raw, payload["request_id"])
                returned = [a["name"] for a in result.get("artifacts", [])]
                if (result["status"] == "success" and returned != payload["exports"]) or (result["status"] != "success" and returned):
                    raise ValueError("Unexpected sandbox artifacts")
                return result
    except TimeoutError:
        return failure("Sandbox execution deadline exceeded; outcome unknown", "timeout")
    except (aiohttp.ClientError, OSError, ValueError, UnicodeError, TypeError):
        return failure("Sandbox transport or protocol failure", "unavailable")
