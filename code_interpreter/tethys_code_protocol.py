"""Bounded file-transfer contract shared by trusted broker, client and worker."""
import base64
import re

MAX_FILES = 8
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_WIRE_BYTES = 8 * 1024 * 1024
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", re.ASCII)


def names(value):
    if not isinstance(value, list) or len(value) > MAX_FILES:
        raise ValueError("Invalid file list")
    if any(not isinstance(n, str) or not NAME.fullmatch(n) for n in value):
        raise ValueError("Invalid workspace filename")
    if len(set(value)) != len(value):
        raise ValueError("Duplicate workspace filename")
    return value


def unpack(items):
    if not isinstance(items, list) or len(items) > MAX_FILES:
        raise ValueError("Invalid file list")
    if any(not isinstance(item, dict) for item in items):
        raise ValueError("Invalid file entry")
    names([item.get("name") for item in items])
    total = 0
    decoded = []
    for item in items:
        data = item.get("data")
        if not isinstance(data, str) or len(data) > 4 * ((MAX_FILE_BYTES + 2) // 3):
            raise ValueError("Invalid or oversized file")
        raw = base64.b64decode(data, validate=True)
        total += len(raw)
        if total > MAX_FILE_BYTES:
            raise ValueError("File transfer limit exceeded")
        decoded.append((item["name"], raw))
    return decoded


def pack(name, raw):
    names([name])
    if not isinstance(raw, bytes) or len(raw) > MAX_FILE_BYTES:
        raise ValueError("Invalid file content")
    return {"name": name, "data": base64.b64encode(raw).decode("ascii")}
