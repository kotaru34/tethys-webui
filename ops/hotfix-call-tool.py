#!/usr/bin/env python3
"""Apply the CI-verified Tethys dispatcher fix to an existing OWUI container.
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
FIX_REVISION = "95f5c5df7347a9994ff277b3b65e8c7a0598df06"
OLD_DISCOVERY_HASH = '82ce899736624ad84125f140dcd90bf26434bc7519af494fccc45eb63ddfb732'
NEW_DISCOVERY = '"""Tethys exact-name deferred-tool discovery. No ranking or model calls."""\nimport hashlib\nimport json\n\nSCHEMA_TOOL_NAME = "get_tool_schemas"\nPROTOCOL = "tethys-tool-schema-v1"\nCALL_FORMAT = (\n    \'Call deferred tools with call_tool and ordinary JSON objects, illustrative example: \'\n    \'{"calls":[{"tool_name":"example_tool","params":{"query":"example"}}]}. \'\n    \'Use an exact tool name from the catalog and its loaded schema. \'\n    \'For no arguments use "params":{}. Never encode params as a string. \'\n    \'Batch independent calls in the calls array. Wait for dependent results.\'\n)\nDEFAULT_PROMPT = (\n    "Use tools only when needed to satisfy the user\'s request. "\n    "Directly available tools can be called normally. "\n    "Select deferred tools by their exact names from the catalog below. "\n    "Load only the schemas you need with get_tool_schemas(names=[\\"exact_name\\", ...]). "\n    "If the catalog is not included, get_tool_schemas(names=[]) retrieves it. "\n    "Reuse schemas already present in the conversation. "\n    "Do not invent tool names, repeatedly request unchanged schemas, or search for capabilities absent from the catalog. "\n    "If no available tool satisfies the request, use the information already available or explain the limitation. "\n    + CALL_FORMAT\n)\n\n\ndef encode(value):\n    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)\n\n\ndef schema_key(spec):\n    return hashlib.sha256(encode(spec).encode("utf-8")).hexdigest()\n\n\ndef build_catalog(candidates, include_descriptions=True, max_chars=100):\n    lines = []\n    for name in sorted(candidates):\n        description = ""\n        if include_descriptions and max_chars > 0:\n            description = " ".join(str(candidates[name].get("description") or "").split())\n            description = description.replace("<", "").replace(">", "")\n            if len(description) > max_chars:\n                description = description[:max_chars - 1].rstrip() + "…"\n        lines.append("- " + name + (": " + description if description else ""))\n    return "Deferred tools:\\n" + "\\n".join(lines) + "\\n"\n\n\ndef make_instruction(prompt, catalog, list_tools):\n    # The wire contract remains explicit even when an existing custom prompt uses the old format.\n    instruction = (\n        prompt.strip() + "\\nCurrent call_tool format (overrides older format instructions): " + CALL_FORMAT\n        if prompt and prompt.strip() else DEFAULT_PROMPT\n    )\n    return "<available_tools>\\n" + instruction + (\n        "\\n" + catalog if list_tools else "\\n"\n    ) + "</available_tools>"\n\n\ndef candidates_for(metadata):\n    tools = metadata.get("tools") or {}\n    return {\n        name: tools[name]["spec"]\n        for name in metadata.get("deferred_tools", [])\n        if name in tools and isinstance(tools[name].get("spec"), dict)\n    }\n\n\ndef decode_result(content):\n    if isinstance(content, list):\n        if not all(isinstance(part, dict) and part.get("type") in ("text", "input_text") for part in content):\n            return {}\n        content = "".join(str(part.get("text", "")) for part in content)\n    try:\n        value = json.loads(content)\n    except (ValueError, TypeError):\n        return {}\n    return value if isinstance(value, dict) and value.get("protocol") == PROTOCOL else {}\n\n\ndef known_context(messages, candidates, catalog):\n    """Only complete, currently matching definitions in actual tool results count.\n\n    A summary or truncated result is not proof of schema availability. No global\n    state, no chat-wide set, and no mutation of earlier messages.\n    """\n    calls = set()\n    known = {}\n    catalog_seen = False\n    for message in messages or []:\n        if not isinstance(message, dict):\n            continue\n        if message.get("role") == "assistant":\n            for call in message.get("tool_calls") or []:\n                if isinstance(call, dict) and isinstance(call.get("function"), dict) and call["function"].get("name") == SCHEMA_TOOL_NAME and isinstance(call.get("id"), str):\n                    calls.add(call["id"])\n        elif message.get("role") == "tool" and isinstance(message.get("tool_call_id"), str) and message["tool_call_id"] in calls:\n            result = decode_result(message.get("content"))\n            if result.get("catalog") == catalog:\n                catalog_seen = True\n            for spec in result.get("tools") or [] if isinstance(result.get("tools"), list) else []:\n                if not isinstance(spec, dict):\n                    continue\n                name = spec.get("name")\n                if isinstance(name, str) and name in candidates and schema_key(spec) == schema_key(candidates[name]):\n                    known[name] = schema_key(spec)\n    return known, catalog_seen\n\n\ndef refresh_context(metadata, messages):\n    policy = metadata.get("tethys_tool_search")\n    if policy is None:\n        return\n    known, seen = known_context(messages, candidates_for(metadata), policy["catalog"])\n    policy["known"] = known\n    policy["catalog_seen"] = seen\n\n\ndef schema_result(names, candidates, policy, output_max_chars=None):\n    """Exact lookup only, with complete schema results bounded by the existing output limit."""\n    if not isinstance(names, list) or not all(isinstance(name, str) and 0 < len(name) <= 512 for name in names):\n        return "Error: names must be an array of exact tool names, or [] for the catalog."\n    names = list(dict.fromkeys(names))\n    if len(names) > policy["max_batch"]:\n        return "Error: request at most %d exact tool names per call." % policy["max_batch"]\n\n    def fits(value):\n        return not output_max_chars or len(encode(value)) <= output_max_chars\n\n    result = {"protocol": PROTOCOL, "tools": []}\n    if not names:\n        if policy["list_tools"] or policy.get("catalog_seen"):\n            result["message"] = "The catalog is already in your context. Select exact names; do not request it again."\n        else:\n            result["catalog"] = policy["catalog"]\n            if not fits(result):\n                return "Error: the catalog exceeds the configured tool output limit; enable the prompt catalog or adjust that limit."\n        return encode(result)\n\n    requested = []\n    for name in names:\n        if name not in candidates:\n            result.setdefault("unknown", []).append(name)\n        elif policy.get("known", {}).get(name) == schema_key(candidates[name]):\n            result.setdefault("already_loaded", []).append(name)\n        else:\n            requested.append(name)\n\n    # Keep whole JSON schemas. If a batch exceeds OWUI\'s existing limit, tell\n    # the model which exact names need separate requests; never cut a schema.\n    for index, name in enumerate(requested):\n        trial = {**result, "tools": [*result["tools"], candidates[name]]}\n        pending = [*result.get("not_loaded_due_to_limit", []), *requested[index + 1:]]\n        if pending:\n            trial["not_loaded_due_to_limit"] = pending\n        else:\n            trial.pop("not_loaded_due_to_limit", None)\n        if fits(trial):\n            result["tools"].append(candidates[name])\n        else:\n            result.setdefault("not_loaded_due_to_limit", []).append(name)\n    if not result["tools"]:\n        if result.get("not_loaded_due_to_limit"):\n            result["message"] = "Requested definitions exceed the tool output limit. Request fewer names, or ask the administrator to adjust the limit."\n        elif result.get("unknown"):\n            result["message"] = "Unknown exact names. Use the catalog; do not guess names or repeat this lookup."\n        else:\n            result["message"] = "These schemas are already in your context. Reuse them without loading again."\n    if not fits(result):\n        return "Error: schema result exceeds the configured tool output limit. Request fewer exact names."\n    return encode(result)\n\n\nasync def get_tool_schemas(names: list[str], __metadata__: dict = None) -> str:\n    """Load complete definitions for selected deferred tools by exact name, never by keywords.\n\n    :param names: Exact names from the deferred tool catalog. Pass [] to retrieve the catalog only if it is not already shown.\n    """\n    from open_webui.models.config import Config\n\n    metadata = __metadata__ or {}\n    policy = metadata.get("tethys_tool_search")\n    if policy is None:\n        return "Error: Tethys tool discovery is not active."\n    return schema_result(names, candidates_for(metadata), policy, await Config.get("tools.output_max_chars"))\n\n\ndef next_no_progress(count, calls, results):\n    """Count only consecutive discovery-only rounds that produce no new schema/catalog."""\n    if not calls or any(call.get("name") != SCHEMA_TOOL_NAME for call in calls):\n        return 0\n    for result in results:\n        value = decode_result(result.get("content"))\n        if value.get("tools") or value.get("catalog"):\n            return 0\n    return count + 1\n'
PATCHES = [["    tools_dict[CALL_TOOL_NAME] = {\n        'tool_id': f'builtin:{CALL_TOOL_NAME}',\n        'hidden': True,\n", "    tools_dict[CALL_TOOL_NAME] = {\n        'tool_id': f'builtin:{CALL_TOOL_NAME}',\n        # Show unresolved/failed dispatch calls to administrators, not Community users.\n        'hidden': not (tethys and (extra_params or {}).get('__user__', {}).get('role') == 'admin'),\n", 1], ['                \'tool name and a JSON object string of arguments matching its definition. Use "{}" for no \'\n                \'arguments. Calls keep individual approvals and results; execution is not atomic.\'\n', '                + (\'tool name and params as a JSON object matching its definition (never a string). Use {} for no \'\n                   \'arguments. \' if tethys else \'tool name and a JSON object string of arguments matching its definition. \'\n                   \'Use "{}" for no arguments. \')\n                + \'Calls keep individual approvals and results; execution is not atomic.\'\n', 1], ["            'strict': True,\n            'parameters': {\n                'type': 'object',\n                'properties': {\n                    'calls': {\n", "            # A dynamic argument object cannot enumerate every deferred tool's keys in strict mode.\n            'strict': not tethys,\n            'parameters': {\n                'type': 'object',\n                'properties': {\n                    'calls': {\n", 1], ["                                'params': {'type': 'string', 'description': 'JSON-encoded object of arguments.'},\n", "                                'params': (\n                                    {'type': 'object', 'additionalProperties': True,\n                                     'description': 'Arguments as an ordinary JSON object. Use {} if none.'}\n                                    if tethys else\n                                    {'type': 'string', 'description': 'JSON-encoded object of arguments.'}\n                                ),\n", 1], ["        params = parse_arguments(arguments['params'])\n        if not isinstance(params, dict):\n            raise ValueError('params must decode to a JSON object.')\n", "        try:\n            # parse_arguments already accepts dictionaries; keep valid legacy strings for replay.\n            params = parse_arguments(arguments['params'])\n        except (TypeError, ValueError) as error:\n            if tools[CALL_TOOL_NAME].get('spec', {}).get('strict') is False:\n                raise ValueError('Invalid params: pass an ordinary JSON object, not a quoted JSON string. '\n                                 'The target tool was not executed.') from error\n            raise\n        if not isinstance(params, dict):\n            raise ValueError('params must decode to a JSON object.')\n", 1]]


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def plan(existing):
    if digest(existing[DISCOVERY]) not in (OLD_DISCOVERY_HASH, digest(NEW_DISCOVERY)):
        raise RuntimeError("Unsupported discovery source; not touching the container.")
    dispatcher = existing[DISPATCH]
    for old, new, count in PATCHES:
        if dispatcher.count(old) == count and dispatcher.count(new) == 0:
            dispatcher = dispatcher.replace(old, new)
        elif dispatcher.count(new) != 1 or dispatcher.count(old) != 0:
            raise RuntimeError("Unsupported dispatcher source; not touching the container.")
    result = {DISPATCH: dispatcher, DISCOVERY: NEW_DISCOVERY}
    for path, content in result.items():
        ast.parse(content, filename=path)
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
    root = Path.home() / ".local/state/tethys-call-tool-hotfix"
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
    print("PASS Tethys call_tool object params installed; OWUI healthy.")
    print("This live-container hotfix is lost if the container is recreated from an older image.")


if __name__ == "__main__":
    main()
