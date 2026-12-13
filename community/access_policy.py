"""Fail-closed community defaults. Native ACLs remain required.

Only administrator-configured public search connectors are admitted. The
environment contains IDs, never credentials. No client can extend these sets.
"""
import json
import os
import re
from copy import deepcopy

BUILTINS=frozenset({
    "get_current_timestamp","search_memories","list_memory_paths","read_memory_path",
    "list_memories","update_memory","search_chats","view_chat","list_chat_files",
    "query_chat_files","grep_chat_files","view_file","display_file",
})
def model_id():
    return os.environ.get("TETHYS_COMMUNITY_MODEL_ID","").strip()
def search_tool_ids():
    try:
        values=json.loads(os.environ.get("TETHYS_COMMUNITY_SEARCH_TOOL_IDS","[]"))
    except ValueError:
        return []
    if not isinstance(values,list) or any(
        not isinstance(v,str) or not re.fullmatch(r"server:mcp:[A-Za-z0-9_-]+",v) for v in values
    ):
        return []
    return list(dict.fromkeys(values))

def allowed_model(value):
    return bool(model_id()) and value==model_id()

def public_model_list(models):
    result=[]
    for model in models:
        if not allowed_model(model.get("id")):
            continue
        model=deepcopy(model)
        info=model.get("info")
        if isinstance(info,dict):
            meta=info.get("meta")
            if isinstance(meta,dict):
                meta["toolIds"]=search_tool_ids()
                for key in ("filterIds","skillIds","knowledge"):
                    meta.pop(key,None)
            params=info.get("params")
            if isinstance(params,dict):
                info["params"]={k:params[k] for k in ("model_controls","stream_response") if k in params}
        result.append(model)
    return result

def normalize_browser_payload(body):
    """Apply after authenticating the request, before dispatch."""
    if not allowed_model(body.get("model")):
        raise ValueError("Model unavailable")
    if body.get("tools") is not None or any(body.get(k) for k in ("filter_ids","skill_ids","tool_servers","machine_id","terminal_id","automation_id","metadata")):
        raise ValueError("Unsupported chat options")
    requested=body.get("tool_ids") or []
    allowed=search_tool_ids()
    if not isinstance(requested,list) or any(not isinstance(i,str) or i not in allowed for i in requested):
        raise ValueError("Tool unavailable")
    params=body.get("params") or {}
    if not isinstance(params,dict):
        raise ValueError("Invalid chat parameters")
    controls=params.get("model_controls") or {}
    if not isinstance(controls,dict) or any(k!=model_id() for k in controls):
        raise ValueError("Invalid model controls")
    # OWUI's own model-control validator resolves option names into trusted params.
    body["params"]={"model_controls":controls,"function_calling":"native"}
    features=body.get("features") or {}
    if not isinstance(features,dict):
        raise ValueError("Invalid chat features")
    body["features"]={"memory":features.get("memory",True) is True}
    body["tool_ids"]=allowed
    body["stream"]=True
    body.pop("background_tasks",None)
    return body
