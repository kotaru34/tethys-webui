"""Tethys exact-name deferred-tool discovery. No ranking or model calls."""
import hashlib
import json

SCHEMA_TOOL_NAME = "get_tool_schemas"
PROTOCOL = "tethys-tool-schema-v1"
CALL_FORMAT = (
    'Call deferred tools with call_tool and ordinary JSON objects, illustrative example: '
    '{"calls":[{"tool_name":"example_tool","params":{"query":"example"}}]}. '
    'Use an exact tool name from the catalog and its loaded schema. '
    'For no arguments use "params":{}. Never encode params as a string. '
    'Batch independent calls in the calls array. Wait for dependent results. When Tethys Search returns retry_disposition=stop_unchanged or suppressed, do not repeat it or change privacy profile; use independent evidence or explain the limitation.'
)
DEFAULT_PROMPT = (
    "Use tools only when needed to satisfy the user's request. "
    "Directly available tools can be called normally. "
    "Select deferred tools by their exact names from the catalog below. "
    "Load only the schemas you need with get_tool_schemas(names=[\"exact_name\", ...]). "
    "If the catalog is not included, get_tool_schemas(names=[]) retrieves it. "
    "Reuse schemas already present in the conversation. "
    "Do not invent tool names, repeatedly request unchanged schemas, or search for capabilities absent from the catalog. "
    "If no available tool satisfies the request, use the information already available or explain the limitation. "
    + CALL_FORMAT
)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def schema_key(spec):
    return hashlib.sha256(encode(spec).encode("utf-8")).hexdigest()


def build_catalog(candidates, include_descriptions=True, max_chars=100):
    lines = []
    for name in sorted(candidates):
        description = ""
        if include_descriptions and max_chars > 0:
            description = " ".join(str(candidates[name].get("description") or "").split())
            description = description.replace("<", "").replace(">", "")
            if len(description) > max_chars:
                description = description[:max_chars - 1].rstrip() + "…"
        lines.append("- " + name + (": " + description if description else ""))
    return "Deferred tools:\n" + "\n".join(lines) + "\n"


def make_instruction(prompt, catalog, list_tools):
    # The wire contract remains explicit even when an existing custom prompt uses the old format.
    instruction = (
        prompt.strip() + "\nCurrent call_tool format (overrides older format instructions): " + CALL_FORMAT
        if prompt and prompt.strip() else DEFAULT_PROMPT
    )
    return "<available_tools>\n" + instruction + (
        "\n" + catalog if list_tools else "\n"
    ) + "</available_tools>"


def candidates_for(metadata):
    tools = metadata.get("tools") or {}
    return {
        name: tools[name]["spec"]
        for name in metadata.get("deferred_tools", [])
        if name in tools and isinstance(tools[name].get("spec"), dict)
    }


def _decode_object(content):
    if isinstance(content, list):
        if not all(isinstance(part, dict) and part.get("type") in ("text", "input_text") for part in content):
            return {}
        content = "".join(str(part.get("text", "")) for part in content)
    try:
        value = json.loads(content)
    except (ValueError, TypeError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def decode_result(content):
    value = _decode_object(content)
    return value if value.get("protocol") == PROTOCOL else {}


def schema_results(content, wrapped):
    """Read actual schema-tool results, including the native dispatcher batch envelope."""
    if not wrapped:
        yield decode_result(content)
        return
    entries = _decode_object(content).get("results")
    if not isinstance(entries, list):
        return
    for entry in entries:
        if (isinstance(entry, dict) and entry.get("tool_name") == SCHEMA_TOOL_NAME
                and entry.get("status") == "completed"):
            yield decode_result(entry.get("output"))


def known_context(messages, candidates, catalog):
    """Only complete, currently matching definitions in actual tool results count.

    A summary or truncated result is not proof of schema availability. No global
    state, no chat-wide set, and no mutation of earlier messages.
    """
    calls = {}
    known = {}
    catalog_seen = False
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                if not isinstance(call, dict) or not isinstance(call.get("function"), dict) or not isinstance(call.get("id"), str):
                    continue
                name = call["function"].get("name")
                if name in (SCHEMA_TOOL_NAME, "call_tool"):
                    calls[call["id"]] = name == "call_tool"
        elif message.get("role") == "tool" and isinstance(message.get("tool_call_id"), str) and message["tool_call_id"] in calls:
            for result in schema_results(message.get("content"), calls[message["tool_call_id"]]):
                if result.get("catalog") == catalog:
                    catalog_seen = True
                for spec in result.get("tools") or [] if isinstance(result.get("tools"), list) else []:
                    if not isinstance(spec, dict):
                        continue
                    name = spec.get("name")
                    if isinstance(name, str) and name in candidates and schema_key(spec) == schema_key(candidates[name]):
                        known[name] = schema_key(spec)
    return known, catalog_seen


def refresh_context(metadata, messages):
    policy = metadata.get("tethys_tool_search")
    if policy is None:
        return
    known, seen = known_context(messages, candidates_for(metadata), policy["catalog"])
    policy["known"] = known
    policy["catalog_seen"] = seen


def schema_result(names, candidates, policy, output_max_chars=None):
    """Exact lookup only, with complete schema results bounded by the existing output limit."""
    if not isinstance(names, list) or not all(isinstance(name, str) and 0 < len(name) <= 512 for name in names):
        return "Error: names must be an array of exact tool names, or [] for the catalog."
    names = list(dict.fromkeys(names))
    if len(names) > policy["max_batch"]:
        return "Error: request at most %d exact tool names per call." % policy["max_batch"]

    def fits(value):
        return not output_max_chars or len(encode(value)) <= output_max_chars

    result = {"protocol": PROTOCOL, "tools": []}
    if not names:
        if policy["list_tools"] or policy.get("catalog_seen"):
            result["message"] = "The catalog is already in your context. Select exact names; do not request it again."
        else:
            result["catalog"] = policy["catalog"]
            if not fits(result):
                return "Error: the catalog exceeds the configured tool output limit; enable the prompt catalog or adjust that limit."
        return encode(result)

    requested = []
    for name in names:
        if name not in candidates:
            result.setdefault("unknown", []).append(name)
        elif policy.get("known", {}).get(name) == schema_key(candidates[name]):
            result.setdefault("already_loaded", []).append(name)
        else:
            requested.append(name)

    # Keep whole JSON schemas. If a batch exceeds OWUI's existing limit, tell
    # the model which exact names need separate requests; never cut a schema.
    for index, name in enumerate(requested):
        trial = {**result, "tools": [*result["tools"], candidates[name]]}
        pending = [*result.get("not_loaded_due_to_limit", []), *requested[index + 1:]]
        if pending:
            trial["not_loaded_due_to_limit"] = pending
        else:
            trial.pop("not_loaded_due_to_limit", None)
        if fits(trial):
            result["tools"].append(candidates[name])
        else:
            result.setdefault("not_loaded_due_to_limit", []).append(name)
    if not result["tools"]:
        if result.get("not_loaded_due_to_limit"):
            result["message"] = "Requested definitions exceed the tool output limit. Request fewer names, or ask the administrator to adjust the limit."
        elif result.get("unknown"):
            result["message"] = "Unknown exact names. Use the catalog; do not guess names or repeat this lookup."
        else:
            result["message"] = "These schemas are already in your context. Reuse them without loading again."
    if not fits(result):
        return "Error: schema result exceeds the configured tool output limit. Request fewer exact names."
    return encode(result)


async def get_tool_schemas(names: list[str], __metadata__: dict = None) -> str:
    """Load complete definitions for selected deferred tools by exact name, never by keywords.

    :param names: Exact names from the deferred tool catalog. Pass [] to retrieve the catalog only if it is not already shown.
    """
    from open_webui.models.config import Config

    metadata = __metadata__ or {}
    policy = metadata.get("tethys_tool_search")
    if policy is None:
        return "Error: Tethys tool discovery is not active."
    return schema_result(names, candidates_for(metadata), policy, await Config.get("tools.output_max_chars"))


def next_no_progress(count, calls, results):
    """Count discovery misses and all-suppressed Search rounds, never mixed useful work."""
    if not calls:
        return 0
    if any(call.get("name") != SCHEMA_TOOL_NAME for call in calls):
        names={"search_web","lookup","search_images","search_videos","read_webpage","read_pdf","reverse_image"}
        def is_search(call):
            name=call.get("name")
            return isinstance(name,str) and (name in names or name in {"tethys_search_"+x for x in names})
        def suppressed(value):
            return (value.get("failure_protocol")=="tethys-search-failure-v1"
                    and value.get("retry_disposition")=="suppressed"
                    and value.get("status")=="unavailable")
        if len(calls)!=len(results):
            return 0
        for call,result in zip(calls,results):
            value=_decode_object(result.get("content"))
            if is_search(call):
                if not suppressed(value):
                    return 0
            elif call.get("name")=="call_tool":
                entries=value.get("results")
                if not isinstance(entries,list) or not entries or not all(
                    isinstance(entry,dict) and entry.get("status")=="completed"
                    and is_search({"name":entry.get("tool_name")})
                    and suppressed(_decode_object(entry.get("output"))) for entry in entries):
                    return 0
            else:
                return 0
        return count+1
    for result in results:
        value = decode_result(result.get("content"))
        if value.get("tools") or value.get("catalog"):
            return 0
    return count + 1

