#!/usr/bin/env python3
"""Apply Tethys missing-closer recovery and native schema routing to an existing OWUI container.
No image recreation, database migration or changes to permissions/settings.
The running container must match the pinned original source anchors.
"""
import argparse
import ast
import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

ROOT = "/app/backend/open_webui/utils"
DISPATCH = ROOT + "/tool_search.py"
DISCOVERY = ROOT + "/tethys_tool_search.py"
PATCHES = {DISPATCH: [('def _dispatch_trailing_commas(text):\n    """Remove only commas immediately before closing containers, outside strings."""\n    parts, quoted, escaped, start = [], False, False, 0\n    for i, char in enumerate(text):\n        if quoted:\n            if escaped:\n                escaped = False\n            elif char == chr(92):\n                escaped = True\n            elif char == \'"\':\n                quoted = False\n        elif char == \'"\':\n            quoted = True\n        elif char == \',\':\n            j = i + 1\n            while j < len(text) and text[j].isspace():\n                j += 1\n            k = i - 1\n            while k >= 0 and text[k].isspace():\n                k -= 1\n            if j < len(text) and text[j] in \'}]\' and k >= 0 and text[k] not in \'{[,:\':\n                parts.append(text[start:i])\n                start = i + 1\n    return \'\'.join([*parts, text[start:]])\n\n\n', 'def _dispatch_repair_structure(text):\n    """Repair only punctuation outside strings, without inventing any value.\n\n    An explicit closing delimiter anchors a missing closer for an inner\n    container. Do not repair unfinished strings or guess closing tokens at EOF.\n    The caller must parse and validate the entire repaired document again.\n    """\n    parts, stack, quoted, escaped, start = [], [], False, False, 0\n    close = {\'{\': \'}\', \'[\': \']\'}\n    for i, char in enumerate(text):\n        if quoted:\n            if escaped:\n                escaped = False\n            elif char == chr(92):\n                escaped = True\n            elif char == \'"\':\n                quoted = False\n            continue\n        if char == \'"\':\n            quoted = True\n        elif char in close:\n            stack.append(close[char])\n        elif char in \'}]\':\n            if not stack or char not in stack:\n                return text\n            if stack[-1] != char:\n                parts.append(text[start:i])\n                while stack[-1] != char:\n                    parts.append(stack.pop())\n                start = i\n            stack.pop()\n        elif char == \',\':\n            j = i + 1\n            while j < len(text) and text[j].isspace():\n                j += 1\n            k = i - 1\n            while k >= 0 and text[k].isspace():\n                k -= 1\n            if j < len(text) and text[j] in \'}]\' and k >= 0 and text[k] not in \'{[,:\':\n                parts.append(text[start:i])\n                start = i + 1\n    # A missing outer closing token or an open quote has no reliable anchor.\n    if quoted or stack:\n        return text\n    return \'\'.join([*parts, text[start:]])\n\n\n', 1), ('def _dispatch_json_hint(error, text):\n    hint = \'\'\n    if \'escape\' in error.msg.lower():\n        hint = \' JSON backslashes inside strings must be doubled; do not change the command itself.\'\n    elif error.msg == \'Unterminated string starting at\':\n        hint = \' Close the string and escape any embedded double quotes.\'\n    elif error.pos >= len(text):\n        hint = \' Input ended before the JSON was complete; check closing quotes, braces and brackets.\'\n    elif error.msg == \'Expecting property name enclosed in double quotes\':\n        hint = \' Field names need double quotes; check the surrounding comma and braces.\'\n    elif error.msg == "Expecting \',\' delimiter":\n        hint = \' Check for a missing comma or an unescaped double quote inside the preceding string.\'\n    elif error.msg == \'Extra data\':\n        hint = \' Send one JSON object. Put multiple calls in its calls array.\'\n    return f\'invalid JSON at line {error.lineno}, column {error.colno}: {error.msg}.\' + hint\n\n\n', 'def _dispatch_json_hint(error, text):\n    hint = \'\'\n    if \'escape\' in error.msg.lower():\n        hint = \' JSON backslashes inside strings must be doubled; do not change the command itself.\'\n    elif error.msg == \'Unterminated string starting at\':\n        hint = \' Close the string and escape any embedded double quotes.\'\n    elif error.pos >= len(text):\n        hint = \' Input ended before the JSON was complete; check closing quotes, braces and brackets.\'\n    elif error.msg == \'Expecting property name enclosed in double quotes\':\n        hint = \' Field names need double quotes; check the surrounding comma and braces.\'\n    elif error.msg == "Expecting \',\' delimiter":\n        if text[error.pos:error.pos + 1] in (\']\', \'}\'):\n            hint = \' Unexpected closing delimiter; check for a missing closing brace or bracket immediately before it.\'\n        else:\n            hint = \' Check for a missing comma or an unescaped double quote inside the preceding string.\'\n    elif error.msg == \'Extra data\':\n        hint = \' Send one JSON object. Put multiple calls in its calls array.\'\n    return f\'invalid JSON at line {error.lineno}, column {error.colno}: {error.msg}.\' + hint\n\n\n', 1), ('repaired = _dispatch_trailing_commas(text)', 'repaired = _dispatch_repair_structure(text)', 1), ("if name == SCHEMA_TOOL_NAME and tools.get(name, {}).get('tool_id') == f'builtin:{SCHEMA_TOOL_NAME}':", "if not tethys and name == SCHEMA_TOOL_NAME and tools.get(name, {}).get('tool_id') == f'builtin:{SCHEMA_TOOL_NAME}':", 1)], DISCOVERY: [('def decode_result(content):\n    if isinstance(content, list):\n        if not all(isinstance(part, dict) and part.get("type") in ("text", "input_text") for part in content):\n            return {}\n        content = "".join(str(part.get("text", "")) for part in content)\n    try:\n        value = json.loads(content)\n    except (ValueError, TypeError):\n        return {}\n    return value if isinstance(value, dict) and value.get("protocol") == PROTOCOL else {}\n\n\ndef known_context(messages, candidates, catalog):\n    """Only complete, currently matching definitions in actual tool results count.\n\n    A summary or truncated result is not proof of schema availability. No global\n    state, no chat-wide set, and no mutation of earlier messages.\n    """\n    calls = set()\n    known = {}\n    catalog_seen = False\n    for message in messages or []:\n        if not isinstance(message, dict):\n            continue\n        if message.get("role") == "assistant":\n            for call in message.get("tool_calls") or []:\n                if isinstance(call, dict) and isinstance(call.get("function"), dict) and call["function"].get("name") == SCHEMA_TOOL_NAME and isinstance(call.get("id"), str):\n                    calls.add(call["id"])\n        elif message.get("role") == "tool" and isinstance(message.get("tool_call_id"), str) and message["tool_call_id"] in calls:\n            result = decode_result(message.get("content"))\n            if result.get("catalog") == catalog:\n                catalog_seen = True\n            for spec in result.get("tools") or [] if isinstance(result.get("tools"), list) else []:\n                if not isinstance(spec, dict):\n                    continue\n                name = spec.get("name")\n                if isinstance(name, str) and name in candidates and schema_key(spec) == schema_key(candidates[name]):\n                    known[name] = schema_key(spec)\n    return known, catalog_seen\n\n\n', 'def _decode_object(content):\n    if isinstance(content, list):\n        if not all(isinstance(part, dict) and part.get("type") in ("text", "input_text") for part in content):\n            return {}\n        content = "".join(str(part.get("text", "")) for part in content)\n    try:\n        value = json.loads(content)\n    except (ValueError, TypeError, RecursionError):\n        return {}\n    return value if isinstance(value, dict) else {}\n\n\ndef decode_result(content):\n    value = _decode_object(content)\n    return value if value.get("protocol") == PROTOCOL else {}\n\n\ndef schema_results(content, wrapped):\n    """Read actual schema-tool results, including the native dispatcher batch envelope."""\n    if not wrapped:\n        yield decode_result(content)\n        return\n    entries = _decode_object(content).get("results")\n    if not isinstance(entries, list):\n        return\n    for entry in entries:\n        if (isinstance(entry, dict) and entry.get("tool_name") == SCHEMA_TOOL_NAME\n                and entry.get("status") == "completed"):\n            yield decode_result(entry.get("output"))\n\n\ndef known_context(messages, candidates, catalog):\n    """Only complete, currently matching definitions in actual tool results count.\n\n    A summary or truncated result is not proof of schema availability. No global\n    state, no chat-wide set, and no mutation of earlier messages.\n    """\n    calls = {}\n    known = {}\n    catalog_seen = False\n    for message in messages or []:\n        if not isinstance(message, dict):\n            continue\n        if message.get("role") == "assistant":\n            for call in message.get("tool_calls") or []:\n                if not isinstance(call, dict) or not isinstance(call.get("function"), dict) or not isinstance(call.get("id"), str):\n                    continue\n                name = call["function"].get("name")\n                if name in (SCHEMA_TOOL_NAME, "call_tool"):\n                    calls[call["id"]] = name == "call_tool"\n        elif message.get("role") == "tool" and isinstance(message.get("tool_call_id"), str) and message["tool_call_id"] in calls:\n            for result in schema_results(message.get("content"), calls[message["tool_call_id"]]):\n                if result.get("catalog") == catalog:\n                    catalog_seen = True\n                for spec in result.get("tools") or [] if isinstance(result.get("tools"), list) else []:\n                    if not isinstance(spec, dict):\n                        continue\n                    name = spec.get("name")\n                    if isinstance(name, str) and name in candidates and schema_key(spec) == schema_key(candidates[name]):\n                        known[name] = schema_key(spec)\n    return known, catalog_seen\n\n\n', 1)]}


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def plan(existing):
    result = {}
    for path, patches in PATCHES.items():
        source = existing[path]
        for old, new, count in patches:
            if source.count(new) == 1 and source.replace(new, "", 1).count(old) == 0:
                continue
            if source.count(old) != count or source.count(new) != 0:
                raise RuntimeError(f"Unsupported source at {path}; install PR #5 first. No files changed.")
            source = source.replace(old, new)
        ast.parse(source, filename=path)
        result[path] = source
    return result


# Install transaction: verify all source hashes before writing either file.
WRITE = r"""
import ast, hashlib, json, os, pathlib, sys, tempfile
changes=json.load(sys.stdin)
original={}
for name, entry in changes.items():
    p=pathlib.Path(name)
    old=p.read_bytes()
    if hashlib.sha256(old).hexdigest() != entry["expected"]:
        raise RuntimeError("Source changed during preflight: "+name)
    ast.parse(entry["text"], filename=name)
    original[name]=old
def put(name, data):
    p=pathlib.Path(name)
    st=p.stat()
    fd,temp=tempfile.mkstemp(dir=p.parent)
    try:
        with os.fdopen(fd,"wb") as f:
            os.fchmod(f.fileno(), st.st_mode & 0o777)
            os.fchown(f.fileno(), st.st_uid, st.st_gid)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp,p)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
written=[]
try:
    for name,entry in changes.items():
        put(name,entry["text"].encode())
        written.append(name)
except Exception:
    for name in reversed(written):
        put(name,original[name])
    raise
"""


def docker(*args, **kwargs):
    return subprocess.run(["docker", *args], check=True, **kwargs)


def read_sources(container):
    result = {}
    for path in (DISPATCH, DISCOVERY):
        data = docker("exec", "-u", "0", container, "cat", path, stdout=subprocess.PIPE).stdout
        result[path] = data.decode("utf-8")
    return result


def write_sources(container, old, new):
    changes = {p: {"expected": digest(old[p]), "text": new[p]} for p in new if old[p] != new[p]}
    if changes:
        docker("exec", "-u", "0", "-i", container, "python", "-c", WRITE,
               input=json.dumps(changes).encode())


def healthy(container):
    check = "import urllib.request; assert urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=3).status==200"
    return subprocess.run(["docker", "exec", container, "python", "-c", check],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10).returncode == 0


def wait_health(container, seconds=120):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if healthy(container):
                return
        except subprocess.TimeoutExpired:
            pass
        time.sleep(2)
    raise RuntimeError("OWUI health endpoint did not recover.")


def backup_sources(old):
    root = Path.home() / ".local/state/tethys-call-tool-brackets"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix=datetime.datetime.now().strftime("%Y%m%d-%H%M%S-"), dir=root))
    for path, content in old.items():
        file = backup / Path(path).name
        file.write_text(content, encoding="utf-8")
        file.chmod(0o600)
    return backup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--container", default="open-webui")
    parser.add_argument("--check", action="store_true", help="Read-only source compatibility check.")
    args = parser.parse_args()
    old = read_sources(args.container)
    new = plan(old)
    if args.check:
        print("PASS compatible source; " + ("already patched" if old == new else "patch applicable"))
        return
    if old == new:
        print("Already patched; no files changed.")
        return
    if not healthy(args.container):
        raise RuntimeError("Existing OWUI is not healthy; refusing to restart.")
    backup = backup_sources(old)
    print("Source backup:", backup, flush=True)
    write_sources(args.container, old, new)
    try:
        if read_sources(args.container) != new:
            raise RuntimeError("Installed source verification failed.")
        docker("restart", args.container)
        wait_health(args.container)
        if read_sources(args.container) != new:
            raise RuntimeError("Installed source changed after restart.")
    except Exception:
        print("Health/restart failed; restoring original sources.", flush=True)
        try:
            write_sources(args.container, new, old)
            docker("restart", args.container)
            wait_health(args.container)
        except Exception as rollback_error:
            raise RuntimeError(f"Automatic rollback could not complete. Original files: {backup}") from rollback_error
        raise
    print("PASS Tethys call_tool bracket recovery and schema routing installed; OWUI healthy.")
    print("This live-container hotfix is lost if the container is recreated from an older image.")


if __name__ == "__main__":
    main()
