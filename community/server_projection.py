"""Pure server-side projection primitives. Integration is intentionally gated.

The caller must supply a trusted server-authenticated role. These functions
operate on copies, not on inference history, and are not an authentication
or authorization mechanism. Unknown wire event types must not be forwarded
by a community transport adapter. Never use on provider input.
"""
from copy import deepcopy
import re
from urllib.parse import urlsplit
from ipaddress import ip_address

_TAGS = ("details", "think", "analysis", "reasoning", "tool_calls")
_TAG = re.compile(r"<(/?)(details|think|analysis|reasoning|tool_calls)\b[^>]*>", re.I)
_SEARCH = {"search_web", "web_search", "tethys_search", "quick_lookup", "search_web_private"}
_READ = {"fetch_url", "fetch_url_private", "web_fetch"}
_MEMORY = {"memory_search", "search_memory", "memory_get", "add_memory", "update_memory", "search_memories"}

def public_text(value):
    text = value if isinstance(value, str) else ""
    parts, stack, cursor = [], [], 0
    for m in _TAG.finditer(text):
        if not stack:
            parts.append(text[cursor:m.start()])
        tag = m[2].lower()
        if m[1]:
            if stack and stack[-1] == tag:
                stack.pop()
        else:
            stack.append(tag)
        cursor = m.end()
    if not stack:
        parts.append(text[cursor:])
    result = "".join(parts)
    last = result.rfind("<")
    if last >= 0:
        m = re.fullmatch(r"</?([a-z_]*)(?:\s+[^>]*)?", result[last:], re.I)
        if m and any(tag.startswith(m[1].lower()) for tag in _TAGS):
            result = result[:last]
    return result

def _pick(value, fields):
    return {key: deepcopy(value[key]) for key in fields if key in value}

def _str(value):
    return value if isinstance(value, str) else ""

def activity(item):
    kind, name = item.get("type"), item.get("name")
    if kind == "reasoning":
        return "thinking"
    if kind == "web_search_call" or (isinstance(name, str) and name in _SEARCH):
        return "searching"
    if isinstance(name, str) and name in _READ:
        return "reading"
    if isinstance(name, str) and name in _MEMORY:
        return "memory"
    if kind == "tethys:progress" and item.get("activity") in ("thinking", "searching", "reading", "memory", "working"):
        return item["activity"]
    return "working"

def project_output(output):
    """Preserve list slots for structured output indices, never copy raw tool fields."""
    if not isinstance(output, list):
        return []
    result = []
    for item in output:
        if not isinstance(item, dict):
            result.append({"type": "tethys:progress", "activity": "working"})
            continue
        if item.get("type") == "message" and item.get("role") in (None, "assistant"):
            parts = item.get("content")
            result.append({
                "type": "message", "role": "assistant", **_pick(item, ("id", "status")),
                "content": [
                    {"type": p["type"], "text": public_text(p["text"])}
                    for p in (parts if isinstance(parts, list) else [])
                    if isinstance(p, dict) and p.get("type") in ("output_text", "text")
                    and isinstance(p.get("text"), str)
                ]
            })
        elif item.get("type") == "image_generation_call" and isinstance(item.get("result"), str):
            result.append(_pick(item, ("type", "id", "result", "output_format")))
        else:
            result.append({"type": "tethys:progress", "activity": activity(item)})
    return result

def output_text(output):
    return "\n".join(
        "".join(p["text"] for p in item.get("content", []))
        for item in output if item.get("type") == "message"
    )

def public_url(value):
    if not isinstance(value, str) or len(value) > 8192:
        return None
    try:
        u = urlsplit(value)
        host = u.hostname
        if u.scheme not in ("http", "https") or not host or u.username or u.password:
            return None
        if host.lower().rstrip(".") == "localhost" or "." not in host and ":" not in host:
            return None
        try:
            if not ip_address(host).is_global:
                return None
        except ValueError:
            if host.lower().rstrip(".").endswith((".local", ".internal", ".localhost", ".lan")):
                return None
        return value
    except ValueError:
        return None

def project_sources(sources):
    """Link-only citations. Preserve numbering, not fetched documents/metadata."""
    result = []
    for source in sources if isinstance(sources, list) else []:
        if not isinstance(source, dict):
            continue
        header = source.get("source") if isinstance(source.get("source"), dict) else {}
        documents = source.get("document") if isinstance(source.get("document"), list) else []
        meta = source.get("metadata") if isinstance(source.get("metadata"), list) else []
        numbers = source.get("citation_ids") if isinstance(source.get("citation_ids"), list) else []
        for i, _ in enumerate(documents):
            row = meta[i] if i < len(meta) and isinstance(meta[i], dict) else {}
            url = next((v for v in (public_url(row.get("source")), public_url(header.get("url")), public_url(header.get("id"))) if v), None)
            if not url:
                continue
            entry = {"source": {"id": url, "url": url, "name": url}, "document": [""],
                     "metadata": [{"source": url, "name": url}]}
            if i < len(numbers) and type(numbers[i]) is int and numbers[i] > 0:
                entry["citation_ids"] = [numbers[i]]
            result.append(entry)
    return result

def project_message(message):
    if not isinstance(message, dict) or message.get("role") != "assistant":
        return deepcopy(message)
    result = _pick(message, ("id", "parentId", "childrenIds", "user_id", "role", "model",
                            "modelName", "timestamp", "done", "followUps"))
    output = project_output(message.get("output"))
    if output:
        result["output"] = output
        result["content"] = output_text(output)
    else:
        result["content"] = public_text(message.get("content"))
    if "sources" in message:
        result["sources"] = project_sources(message["sources"])
    if "citations" in message:
        result["citations"] = project_sources(message["citations"])
    if message.get("error"):
        result["error"] = {"content": "The response could not be completed."}
    # Attachments need a separate explicit authorization-aware projection.
    return result

def project_chat_payload(value):
    """Known chat response shapes, including list/history and NDJSON records."""
    if isinstance(value, list):
        return [project_chat_payload(item) for item in value]
    if not isinstance(value, dict):
        return deepcopy(value)
    if value.get("role") == "assistant":
        return project_message(value)
    result = deepcopy(value)
    if isinstance(value.get("chat"), dict):
        result["chat"] = project_chat_payload(value["chat"])
    if isinstance(value.get("history"), dict):
        history = deepcopy(value["history"])
        if isinstance(history.get("messages"), dict):
            history["messages"] = {key: project_message(msg) for key,msg in history["messages"].items()}
        result["history"] = history
    if isinstance(value.get("messages"), list):
        result["messages"] = [project_message(msg) for msg in value["messages"]]
    for key in ("context_usage", "contextSummary", "summary", "todos", "response_streams"):
        result.pop(key, None)
    return result

def project_completion_snapshot(event):
    """Only full completion snapshots. Deltas require a stateful trusted reducer."""
    if not isinstance(event, dict) or event.get("type") != "chat:completion":
        return None
    data = event.get("data")
    if not isinstance(data, dict):
        return None
    safe = _pick(data, ("done", "sequence", "finish_reason"))
    if isinstance(data.get("output"), list):
        safe["output"] = project_output(data["output"])
        safe["content"] = output_text(safe["output"])
    elif isinstance(data.get("content"), str):
        safe["content"] = public_text(data["content"])
    if data.get("error"):
        safe["error"] = {"content": "The response could not be completed."}
    if "sources" in data:
        safe["sources"] = project_sources(data["sources"])
    return {"type": "chat:completion", "data": safe}

def preserve_canonical_assistants(stored, incoming):
    """Merge guard for a future transaction-local client history write path.

    Existing assistant messages are server-owned. A client projection must
    never replace canonical reasoning, tool output or completion state.
    Call inside the same lock/transaction that reads stored and writes output.
    """
    result = deepcopy(incoming)
    for mid, original in stored.items():
        if isinstance(original, dict) and original.get("role") == "assistant":
            result[mid] = deepcopy(original)
    return result


def project_wire_event(event):
    """Allowlisted ordinary-chat Socket.IO payloads. Raw provider deltas never
    cross this boundary. Persistence must use the original event, not this copy.

    Snapshot conversion is done upstream where the canonical reducer is available.
    Unsupported interactions, machine events and tool approvals are intentionally
    not forwarded by this development slice.
    """
    if not isinstance(event,dict):
        return None
    kind=event.get("type")
    if kind in ("chat:runs:cancel","chat:access","chat:list"):
        return {"type":kind,"data":{}}
    if not isinstance(event.get("data"),dict):
        return None
    data=event["data"]
    if kind=="chat:completion":
        if not isinstance(data.get("output"),list) and not data.get("done") and not data.get("error"):
            return None
        # The content-only path is accepted only for a complete message, never
        # an incremental fragment where a hidden tag could straddle chunks.
        safe=project_completion_snapshot(event)
        if safe is None:return None
        body=safe["data"]
        if not isinstance(data.get("output"),list) and data.get("done") is not True:
            body.pop("content",None)
        for key in ("done","sequence","finish_reason"):
            if key in body and not (
                (key=="done" and type(body[key]) is bool) or
                (key=="sequence" and type(body[key]) is int) or
                (key=="finish_reason" and body[key] in ("stop","length","tool_calls","content_filter"))
            ):
                body.pop(key,None)
        if type(data.get("has_upcoming_reply")) is bool:body["has_upcoming_reply"]=data["has_upcoming_reply"]
        return safe
    if kind in ("source","citation"):
        entries=project_sources([data])
        if not entries:return None
        first=entries[0]
        # Preserve the source's document positions without retaining fetched text.
        first["document"]=[d for entry in entries for d in entry["document"]]
        first["metadata"]=[m for entry in entries for m in entry["metadata"]]
        numbers=[n for entry in entries for n in entry.get("citation_ids",[])]
        if len(numbers)==len(first["document"]):first["citation_ids"]=numbers
        else:first.pop("citation_ids",None)
        return {"type":kind,"data":first}
    if kind=="chat:message:error":
        return {"type":kind,"data":{"error":{"content":"The response could not be completed."},"done":True}}
    if kind=="status":
        return {"type":kind,"data":{"description":"Working…","done":data.get("done") is True}}
    if kind=="chat:active":
        return {"type":kind,"data":{"active":data.get("active") is True,"pending_approval":False}}
    if kind=="chat:message:follow_ups":
        return {"type":kind,"data":{"follow_ups":[public_text(x) for x in data.get("follow_ups",[]) if isinstance(x,str)] if isinstance(data.get("follow_ups"),list) else []}}
    if kind=="chat:messages":
        # The native handler merges a history map. No raw extra fields are needed.
        messages=data.get("messages")
        if not isinstance(messages,dict):return None
        return {"type":kind,"data":{"messages":{k:project_message(v) for k,v in messages.items()},
                                   "currentId":data.get("currentId")}}
    return None

class SnapshotThrottle:
    """Bound full-snapshot construction frequency, not provider speed."""
    def __init__(self,interval=0.15):
        self.interval=interval
        self.last=None
    def due(self,now,force=False):
        if force or self.last is None or now-self.last>=self.interval:
            self.last=now
            return True
        return False
