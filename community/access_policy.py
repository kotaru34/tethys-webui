"""Fail-closed community defaults. Native ACLs remain required.

Only administrator-configured public search connectors are admitted. The
environment contains IDs, never credentials. No client can extend these sets.
"""
import json
import hashlib
import os
import re
from copy import deepcopy

BUILTINS=frozenset({
    "get_current_timestamp","search_memories","list_memory_paths","read_memory_path",
    "list_memories","update_memory","search_chats","view_chat","list_chat_files",
    "query_chat_files","grep_chat_files","view_file","display_file",
})
def community_code_enabled():
    return (os.environ.get('TETHYS_CODE_INTERPRETER_ENABLED') == '1'
            and os.environ.get('TETHYS_COMMUNITY_CODE_INTERPRETER_ENABLED') == '1')

def builtin_allowed(name):
    return name in BUILTINS or (name == 'execute_code' and community_code_enabled())

def model_id():
    return os.environ.get("TETHYS_COMMUNITY_MODEL_ID","").strip()
NATIVE_SEARCH_FUNCTIONS=frozenset({"search_web","lookup","search_images","search_videos","read_webpage","read_pdf","reverse_image"})

def native_search_id():
    value=os.environ.get("TETHYS_COMMUNITY_SEARCH_NATIVE_ID","").strip()
    digest=os.environ.get("TETHYS_COMMUNITY_SEARCH_NATIVE_SHA256","").strip()
    if re.fullmatch(r"[A-Za-z0-9_-]+",value) and re.fullmatch(r"[a-f0-9]{64}",digest):
        return value
    return None

def native_source_allowed(tool_id,content):
    return bool(native_search_id() and tool_id==native_search_id() and isinstance(content,str)
                and hashlib.sha256(content.encode()).hexdigest()==os.environ.get("TETHYS_COMMUNITY_SEARCH_NATIVE_SHA256"))

def native_args_allowed(name,args,kwargs):
    if name not in NATIVE_SEARCH_FUNCTIONS or args or any(k.startswith("__") for k in kwargs):
        return False
    profile=kwargs.get("profile","standard")
    if profile not in ("standard","private","tor"):
        return False
    if kwargs.get("category")=="onion" and profile!="tor":
        return False
    if "operation" in kwargs and kwargs["operation"] not in ("search","quick_lookup","fetch","pdf","reverse_image"):
        return False
    return True

def public_native_spec(spec):
    spec=deepcopy(spec)
    props=spec.get("parameters",{}).get("properties",{})
    if "profile" in props:
        props["profile"]={**props["profile"],"enum":["standard","private","tor"],"default":"standard",
                           "description":"Search profile: standard, private or tor. Onion requires tor."}
    return spec

def search_tool_ids():
    try:
        values=json.loads(os.environ.get("TETHYS_COMMUNITY_SEARCH_TOOL_IDS","[]"))
    except ValueError:
        return []
    if not isinstance(values,list) or any(
        not isinstance(v,str) or not re.fullmatch(r"server:mcp:[A-Za-z0-9_-]+",v) for v in values
    ):
        return []
    return list(dict.fromkeys(values+([native_search_id()] if native_search_id() else [])))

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
                for control in (info["params"].get("model_controls") or {}).values():
                    for option in (control.get("options") or {}).values():
                        option.pop("developer_hint",None)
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
    body["features"]={"memory":features.get("memory") is True}
    if community_code_enabled():
        body["features"]["code_interpreter"]=features.get("code_interpreter") is True
    body["tool_ids"]=allowed
    body["stream"]=True
    body.pop("background_tasks",None)
    return body
