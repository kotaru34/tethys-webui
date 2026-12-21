#!/usr/bin/env python3
"""Apply precise Tethys dispatcher diagnostics to an existing OWUI container.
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
PATCHES = [['import hashlib\nimport math\n', 'import hashlib\nimport json\nimport math\n', 1], ['                f\'Invoke one or more tools found by {SCHEMA_TOOL_NAME if tethys else SEARCH_TOOL_NAME} in a single batch. Each call uses the exact \'\n                + (\'tool name and params as a JSON object matching its definition (never a string). Use {} for no \'\n                   \'arguments. \' if tethys else \'tool name and a JSON object string of arguments matching its definition. \'\n                   \'Use "{}" for no arguments. \')\n', '                f\'Invoke one or more tools found by {SCHEMA_TOOL_NAME if tethys else SEARCH_TOOL_NAME} in a batch. \'\n                + (\'Each calls element must be ONE object containing BOTH tool_name and params; key order does not matter. \'\n                   \'Use exact tool names and params objects matching their schemas. Use {} for no arguments. \'\n                   \'Never split these two fields into separate elements. \' if tethys else\n                   \'Each call uses the exact tool name and a JSON object string of arguments matching its definition. \'\n                   \'Use "{}" for no arguments. \')\n', 1], ['def split_tool_call_batches(calls: list[dict], tools: dict[str, dict]) -> list[dict]:\n', 'def _dispatch_fields(value, expected, path):\n    """Report shape errors without exposing argument values."""\n    if not isinstance(value, dict):\n        return f\'{path}: expected an object, got {type(value).__name__}.\'\n    missing = sorted(expected - value.keys())\n    extra = sorted(value.keys() - expected)\n    problems = []\n    if missing:\n        problems.append(\'missing field(s): \' + \', \'.join(missing))\n    if extra:\n        # Only field names, never their values. Bound unusually large diagnostics.\n        names = \', \'.join(repr(key[:80]) for key in extra[:8])\n        problems.append(\'unexpected field(s): \' + names + (f\' (+{len(extra) - 8} more)\' if len(extra) > 8 else \'\'))\n    return f\'{path}: \' + \'; \'.join(problems) + \'.\' if problems else None\n\n\ndef _dispatch_parse(raw, path):\n    """Keep upstream parsing semantics; add the failing JSON location on rejection."""\n    try:\n        return parse_arguments(raw)\n    except (TypeError, ValueError) as error:\n        if isinstance(raw, str):\n            text = raw.strip()\n            fence = re.fullmatch(r\'\\x60\\x60\\x60(?:json)?\\s*\\n(.*?)\\n\\x60\\x60\\x60\', text, re.DOTALL)\n            if fence:\n                text = fence[1]\n            try:\n                value = json.loads(text)\n                if isinstance(value, str):\n                    text = value\n                    json.loads(text)\n            except json.JSONDecodeError as diagnostic:\n                end_hint = \' Input ended before the JSON was complete; check closing quotes, braces and brackets.\' if diagnostic.pos >= len(text) else \'\'\n                raise ValueError(f\'{path}: invalid JSON at line {diagnostic.lineno}, column {diagnostic.colno}: \'\n                                 f\'{diagnostic.msg}.{end_hint}\') from error\n            except (ValueError, RecursionError):\n                pass\n        raise ValueError(f\'{path}: {error}\') from error\n\n\ndef split_tool_call_batches(calls: list[dict], tools: dict[str, dict]) -> list[dict]:\n', 1], ["            arguments = parse_arguments(function.get('arguments', ''))\n            if 'calls' not in arguments:\n                # Keep accepting the original single-call payload for saved conversations.\n                expanded.append(call)\n                continue\n            entries = arguments['calls']\n            if set(arguments) != {'calls'} or not isinstance(entries, list) or not entries:\n                raise ValueError('call_tool requires a non-empty calls array.')\n            if any(not isinstance(entry, dict) or set(entry) != {'tool_name', 'params'} for entry in entries):\n                raise ValueError('Each call requires tool_name and params.')\n        except (TypeError, ValueError) as error:\n            expanded.append({**call, 'execution_error': f'Error: {error}'})\n", "            arguments = _dispatch_parse(function.get('arguments', ''), 'call_tool arguments')\n            if 'calls' not in arguments:\n                # Keep accepting the original single-call payload for saved conversations.\n                expanded.append(call)\n                continue\n            fields = _dispatch_fields(arguments, {'calls'}, 'call_tool top level')\n            if fields:\n                raise ValueError(fields + ' The only top-level field for a batch is calls.')\n            entries = arguments['calls']\n            if not isinstance(entries, list):\n                raise ValueError(f'calls: expected an array, got {type(entries).__name__}.')\n            if not entries:\n                raise ValueError('calls: array is empty; provide at least one call.')\n            problems = [\n                problem for index, entry in enumerate(entries)\n                if (problem := _dispatch_fields(entry, {'tool_name', 'params'}, f'calls[{index}] (call {index + 1})'))\n            ]\n            if problems:\n                details = ' '.join(problems[:8])\n                if len(problems) > 8:\n                    details += f' (+{len(problems) - 8} more invalid entries).'\n                raise ValueError(details + ' Each calls element must contain both tool_name and params; key order does not matter.')\n        except (TypeError, ValueError) as error:\n            expanded.append({**call, 'execution_error': f'Error: {error} No calls in this batch were executed.'})\n", 1], ["                    'provider_batch': {**batch, 'tool_name': entry['tool_name']},\n", "                    'provider_batch': {**batch, 'tool_name': entry['tool_name']},\n                    'dispatcher_index': index,\n", 1], ["    try:\n        arguments = parse_arguments(function.get('arguments', ''))\n        if not isinstance(arguments, dict) or set(arguments) != {'tool_name', 'params'}:\n            raise ValueError('call_tool requires tool_name and params.')\n        name = arguments['tool_name']\n        if not isinstance(name, str) or not name.strip():\n            raise ValueError('tool_name must be a non-empty string.')\n", "    index = tool_call.get('dispatcher_index')\n    path = f'calls[{index}] (call {index + 1})' if isinstance(index, int) else 'call_tool'\n    try:\n        arguments = _dispatch_parse(function.get('arguments', ''), path)\n        fields = _dispatch_fields(arguments, {'tool_name', 'params'}, path)\n        if fields:\n            raise ValueError(fields + ' Put both fields in the same object; key order does not matter.')\n        name = arguments['tool_name']\n        if not isinstance(name, str) or not name.strip():\n            raise ValueError(f'{path}.tool_name: expected a non-empty string.')\n", 1], ["        try:\n            # parse_arguments already accepts dictionaries; keep valid legacy strings for replay.\n            params = parse_arguments(arguments['params'])\n        except (TypeError, ValueError) as error:\n            if tools[CALL_TOOL_NAME].get('spec', {}).get('strict') is False:\n                raise ValueError('Invalid params: pass an ordinary JSON object, not a quoted JSON string. '\n                                 'The target tool was not executed.') from error\n            raise\n        if not isinstance(params, dict):\n            raise ValueError('params must decode to a JSON object.')\n    except (TypeError, ValueError) as error:\n        return f'Error: {error}'\n", "        try:\n            # Keep valid legacy strings for replay; do not repair malformed input.\n            params = _dispatch_parse(arguments['params'], f'{path}.params')\n        except (TypeError, ValueError) as error:\n            if tools[CALL_TOOL_NAME].get('spec', {}).get('strict') is False:\n                raise ValueError(f'{error} Pass params as an ordinary JSON object, not a quoted JSON string.') from error\n            raise\n    except (TypeError, ValueError) as error:\n        suffix = ' Other calls in the batch may still execute; check their results before retrying.' if isinstance(index, int) else ''\n        detail = str(error)\n        if not detail.startswith(path):\n            detail = f'{path}: {detail}'\n        return f'Error: {detail} The target tool was not executed.{suffix}'\n", 1]]


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def plan(existing):
    dispatcher = existing[DISPATCH]
    for old, new, count in PATCHES:
        if dispatcher.count(new) == 1 and dispatcher.replace(new, "", 1).count(old) == 0:
            continue
        if dispatcher.count(old) != count or dispatcher.count(new) != 0:
            raise RuntimeError("Unsupported dispatcher source; not touching the container.")
        dispatcher = dispatcher.replace(old, new)
    ast.parse(dispatcher, filename=DISPATCH)
    return {DISPATCH: dispatcher}


# Install transaction: verify all source hashes before writing the file.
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
    for path in (DISPATCH,):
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
    root = Path.home() / ".local/state/tethys-call-tool-diagnostics"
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
    print("PASS Tethys call_tool precise diagnostics installed; OWUI healthy.")
    print("This live-container hotfix is lost if the container is recreated from an older image.")


if __name__ == "__main__":
    main()
