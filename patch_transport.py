"""Explicit second-stage composition: after exact upstream + pinned analytics overlays.
Saved-chat REST projection and transaction-local write guard only.
Not a complete transport security boundary; never patch a live installation.
"""
import argparse, ast, hashlib, shutil
from pathlib import Path
ROOT=Path(__file__).parent
ROUTER=Path("backend/open_webui/routers/chats.py")
MODEL=Path("backend/open_webui/models/chats.py")
UTIL=Path("backend/open_webui/utils")
SOCKET=Path("backend/open_webui/socket/main.py")
MIDDLEWARE=UTIL/"middleware.py"
MAIN=Path("backend/open_webui/main.py")
TOOLS=UTIL/"tools.py"
ROUTER_DIR=Path("backend/open_webui/routers")
def replace(s,a,b):
    if s.count(a)!=1: raise ValueError("unexpected source anchor: "+a[:100])
    return s.replace(a,b,1)
def blob(raw):
    return hashlib.sha1(f"blob {len(raw)}\0".encode()+raw).hexdigest()
def admin_routes(s, routes):
    """Attach HTTP-only admin dependencies to exact pinned route decorators."""
    edits=[]
    for node in ast.walk(ast.parse(s)):
        if not isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):continue
        for d in node.decorator_list:
            if not isinstance(d,ast.Call) or not isinstance(d.func,ast.Attribute) or not isinstance(d.func.value,ast.Name) or d.func.value.id!="router":continue
            if not d.args or not isinstance(d.args[0],ast.Constant) or not isinstance(d.args[0].value,str):continue
            key=(d.func.attr,d.args[0].value)
            if key not in routes:continue
            if any(k.arg=="dependencies" for k in d.keywords):raise ValueError("unexpected existing route dependency")
            edits.append((d.end_lineno,d.end_col_offset,key))
    if {key for _,_,key in edits}!=set(routes):raise ValueError("missing admin route anchors")
    lines=s.splitlines(keepends=True)
    for line,col,key in sorted(edits,reverse=True):
        row=lines[line-1]
        if row[col-1]!=")":raise ValueError("route delimiter")
        before=row[:col-1]
        # Most declarations are on one line; multiline declarations already
        # use trailing commas. Insert the keyword before the closing paren.
        if before.strip():
            sep="" if before.rstrip().endswith(",") else ", "
            lines[line-1]=before+sep+"dependencies=[Depends(get_admin_user)]"+row[col-1:]
        else:
            lines[line-1]=before+"    dependencies=[Depends(get_admin_user)],\n"+row
    return "".join(lines)

def patch_router(s):
    s=replace(s,"router = APIRouter()",
        "from open_webui.utils.tethys_community_route import CommunityChatRoute\n"
        "from open_webui.utils.tethys_community_projection import project_chat_payload\n"
        "import json as community_json\n\nrouter = APIRouter(route_class=CommunityChatRoute)")
    s=replace(s,"async def generate_chat_export_ndjson(user_id: str):",
        "async def generate_chat_export_ndjson(user_id: str, *, community=False):")
    s=replace(s,"                yield (await chat_response(chat, tags=tags)).model_dump_json() + '\\n'",
        "                response = await chat_response(chat, tags=tags)\n"
        "                if community:\n"
        "                    yield community_json.dumps(project_chat_payload(response.model_dump(mode='json')), ensure_ascii=False) + '\\n'\n"
        "                else:\n"
        "                    yield response.model_dump_json() + '\\n'")
    s=replace(s,"generate_chat_export_ndjson(user.id),","generate_chat_export_ndjson(user.id, community=user.role != 'admin'),")
    s=replace(s,"chat = await Chats.update_chat_by_id(id, form_data.chat, db=db, touch=touch)",
        "chat = await Chats.update_chat_by_id(id, form_data.chat, db=db, touch=touch, preserve_assistants=user.role != 'admin')")
    # Do not let the normal assistant edit endpoint bypass the history guard.
    s=replace(s,"    updates = {}\n    if form_data.content is not None:",
        "    if user.role != 'admin' and message and message.get('role') == 'assistant' and form_data.content is not None:\n"
        "        raise HTTPException(403, 'Assistant messages are read-only')\n"
        "    updates = {}\n    if form_data.content is not None:")
    s=admin_routes(s, {
        ("get","/stats/export"),("get","/stats/export/{chat_id}"),("get","/{id}/search/snippet"),
        ("post","/import"),("get","/share/{share_id}"),("get","/shared"),
        ("post","/{id}/share"),("post","/{id}/clone/shared"),("post","/{id}/fork"),
        ("post","/shared/{id}/access/update"),("get","/shared/{id}/access"),
        ("post","/{id}/messages/{message_id}/event"),("post","/{id}/compact"),
    })
    return s
def patch_model(s):
    # This file is already modified by the analytics overlay. Scope exact anchors
    # to the one method; never overwrite analytics methods with upstream source.
    nodes=[n for n in ast.walk(ast.parse(s)) if isinstance(n,ast.AsyncFunctionDef) and n.name=="update_chat_by_id"]
    if len(nodes)!=1:raise ValueError("unexpected update_chat_by_id")
    n=nodes[0];lines=s.splitlines(keepends=True)
    part="".join(lines[n.lineno-1:n.end_lineno])
    part=replace(part,"        touch: bool = True,\n","        touch: bool = True,\n        preserve_assistants: bool = False,\n")
    part=replace(part,"                    updated['history'] = self.merge_history(stored.get('history'), chat['history'])",
        "                    if preserve_assistants:\n"
        "                        from open_webui.utils.tethys_community_projection import preserve_canonical_assistants\n"
        "                        incoming = chat['history']\n"
        "                        chat = {**chat, 'history': {**incoming, 'messages': preserve_canonical_assistants(\n"
        "                            stored['history']['messages'], incoming.get('messages') or {})}}\n"
        "                    updated['history'] = self.merge_history(stored.get('history'), chat['history'])")
    return "".join(lines[:n.lineno-1])+part+"".join(lines[n.end_lineno:])
def patch_socket(s):
    # Only the ordinary-chat emitter in this version. The channel emitter is a
    # separate surface and still a rollout blocker.
    start=s.index("async def get_event_emitter(request_info, update_db=True):")
    end=s.index("\n\nasync def get_user_chat_session_id",start)
    part=s[start:end]
    part=replace(part,"    async def __event_emitter__(event_data):",
        "    from open_webui.utils.tethys_community_projection import project_wire_event\n"
        "    principal = await Users.get_user_by_id(request_info['user_id']) if request_info.get('user_id') else None\n"
        "    admin_view = bool(principal and principal.role == 'admin')\n\n"
        "    async def __event_emitter__(event_data):")
    part=replace(part,"        if event_data.get('type') != 'chat:messages':",
        "        visible_event = event_data if admin_view else project_wire_event(event_data)\n"
        "        if visible_event is not None and event_data.get('type') != 'chat:messages':")
    part=replace(part,"                    'data': event_data,\n                },\n                room=room,",
        "                    'data': visible_event,\n                },\n                room=room,")
    part=replace(part,"            if shared_event:\n                await sio.emit(",
        "            # A shared room can contain both roles. Never broadcast raw\n"
        "            # admin technical events into it. Admin own room stays raw.\n"
        "            shared_event = project_wire_event(shared_event) if shared_event else None\n"
        "            if shared_event:\n                await sio.emit(")
    return s[:start]+part+s[end:]

def patch_middleware(s):
    # Community requests must not inherit privileged model resources or global
    # filters. These are execution-time restrictions, not model-menu redaction.
    s=replace(s,"async def process_chat_payload(request, form_data, user, metadata, model):\n",
        "async def process_chat_payload(request, form_data, user, metadata, model):\n"
        "    if user.role != 'admin' and (model.get('owned_by') == 'router' or model.get('pipe') or 'pipeline' in model):\n"
        "        raise HTTPException(403, 'Community model must use a reviewed direct provider')\n")
    a="await get_filter_functions(request, model, metadata.get('filter_ids', [])) if ENABLE_FUNCTIONS else []"
    if s.count(a)!=3:raise ValueError("unexpected filter resolution sites")
    s=s.replace(a,a.replace("if ENABLE_FUNCTIONS else","if ENABLE_FUNCTIONS and user.role == 'admin' else"))
    s=replace(s,"    if ENABLE_FUNCTIONS:\n        filter_functions = await get_filter_functions(request, model, metadata.get('filter_ids', []))",
        "    if ENABLE_FUNCTIONS and user.role == 'admin':\n        filter_functions = await get_filter_functions(request, model, metadata.get('filter_ids', []))")
    s=replace(s,"        form_data = await process_pipeline_inlet_filter(request, form_data, user, models)",
        "        if user.role == 'admin':\n            form_data = await process_pipeline_inlet_filter(request, form_data, user, models)")
    s=replace(s,"    is_unsaved_chat = not is_saved_chat_id(chat_id)\n    try:\n        filter_functions = (",
        "    if user.role != 'admin':\n        return\n    is_unsaved_chat = not is_saved_chat_id(chat_id)\n    try:\n        filter_functions = (")
    s=replace(s,"    if model_knowledge and metadata.get('params', {}).get('function_calling') == 'legacy':",
        "    if user.role == 'admin' and model_knowledge and metadata.get('params', {}).get('function_calling') == 'legacy':")
    s=replace(s,"    can_author_skills = (\n        use_builtin_tools",
        "    can_author_skills = (\n        user.role == 'admin' and use_builtin_tools")
    s=replace(s,"    model_builtin_tools = model.get('info', {}).get('meta', {}).get('builtinTools') or {}\n    skill_tools_enabled",
        "    model_builtin_tools = model.get('info', {}).get('meta', {}).get('builtinTools') or {}\n"
        "    if user.role != 'admin':\n"
        "        skill_ids = []\n        activated_skill_ids = set()\n        mentioned_skill_ids = set()\n"
        "        chat_context['skill_versions'] = {}\n"
        "        model_builtin_tools = {**model_builtin_tools, 'skills': False}\n"
        "    skill_tools_enabled")
    s=replace(s,"            stream_sequence = 0\n            stream_size = 0",
        "            from open_webui.utils.tethys_community_projection import SnapshotThrottle, project_output\n"
        "            community_stream = getattr(user, 'role', None) != 'admin'\n"
        "            community_throttle = SnapshotThrottle()\n\n"
        "            async def emit_client_delta(event_data, *, force=False):\n"
        "                if not community_stream:\n"
        "                    await event_emitter({'type': 'response:completion', 'data': event_data})\n"
        "                elif community_throttle.due(time.monotonic(), force):\n"
        "                    await event_emitter({'type': 'chat:completion', 'data': {\n"
        "                        'output': project_output(full_output()), 'sequence': event_data['sequence']}})\n\n"
        "            stream_sequence = 0\n            stream_size = 0")
    s=replace(s,"                            await event_emitter({'type': 'response:completion', 'data': event_data})",
        "                            await emit_client_delta(event_data)")
    s=replace(s,"                            await event_emitter(\n                                {\n                                    'type': 'response:completion',\n                                    'data': event_data,\n                                }\n                            )",
        "                            await emit_client_delta(event_data, force=True)")
    s=replace(s,"                    for event_data in events_to_emit:\n                        await event_emitter(\n                            {\n                                'type': 'response:completion',\n                                'data': event_data,\n                            }\n                        )",
        "                    if community_stream and events_to_emit:\n"
        "                        await emit_client_delta(events_to_emit[-1], force=True)\n"
        "                    else:\n"
        "                        for event_data in events_to_emit:\n"
        "                            await emit_client_delta(event_data)")
    s=replace(s,"        tool_ids = metadata.get('tool_ids', None)\n        log.debug('tool_ids=%r', tool_ids)",
        "        tool_ids = metadata.get('tool_ids', None)\n"
        "        if user.role != 'admin':\n"
        "            from open_webui.utils.tethys_community_access import search_tool_ids\n"
        "            tool_ids = search_tool_ids()\n"
        "            metadata['tool_ids'] = tool_ids\n"
        "        log.debug('tool_ids=%r', tool_ids)")
    s=replace(s,"    machine_id = machine_id or legacy_machine_id\n    if not ENABLE_TOOL_SERVERS:",
        "    machine_id = machine_id or legacy_machine_id\n"
        "    if user.role != 'admin':\n"
        "        machine_id = None\n"
        "    if not ENABLE_TOOL_SERVERS:")
    return s

def patch_main(s):
    # This file contains the pinned analytics overlay. Only touch exact route
    # registration anchors. Dependencies run on HTTP dispatch, not Python calls.
    s=replace(s,"app.include_router(ollama.router, prefix='/ollama', tags=['ollama'])",
        "app.include_router(ollama.router, prefix='/ollama', tags=['ollama'], dependencies=[Depends(get_admin_user)])")
    s=replace(s,"app.include_router(openai.router, prefix='/openai', tags=['openai'])",
        "app.include_router(openai.router, prefix='/openai', tags=['openai'], dependencies=[Depends(get_admin_user)])")
    s=replace(s,"@app.post('/api/chat/completions')",
        "from open_webui.utils.tethys_community_http import require_browser_chat\n\n"
        "@app.post('/api/chat/completions', dependencies=[Depends(require_browser_chat)])")
    for route in ("/api/v1/chat/completions","/api/embeddings","/api/v1/embeddings",
                  "/api/message","/api/v1/messages","/api/message/count_tokens",
                  "/api/v1/messages/count_tokens","/api/chat/completed",
                  "/api/chat/actions/{action_id}","/api/v1/chats/{id}/messages/{message_id}/resolve",
                  "/api/v1/chats/{chat_id:path}/runs/resume"):
        s=replace(s,f"@app.post('{route}')",f"@app.post('{route}', dependencies=[Depends(get_admin_user)])")
    s=replace(s,"    model_id = form_data.get('model', None)\n    set_audit_model(model_id)",
        "    if user.role != 'admin' and getattr(request.state, 'internal', False) is not True:\n"
        "        from open_webui.utils.tethys_community_access import normalize_browser_payload\n"
        "        try:\n"
        "            form_data = normalize_browser_payload(form_data)\n"
        "        except ValueError as exc:\n"
        "            raise HTTPException(403, str(exc)) from None\n"
        "    model_id = form_data.get('model', None)\n    set_audit_model(model_id)")
    s=replace(s,"    machine_id = machine_id or terminal_id\n    if machine_id:\n        from open_webui.utils.agents.discovery",
        "    machine_id = machine_id or terminal_id\n"
        "    if user.role != 'admin':\n"
        "        from open_webui.utils.tethys_community_access import public_model_list\n"
        "        models = public_model_list(models)\n"
        "        machine_id = None\n"
        "    if machine_id:\n        from open_webui.utils.agents.discovery")
    return s

def patch_tools(s):
    # Model attachments may be readable through the model owner's privileges;
    # never inherit those attachments into community requests. User/folder
    # attachments still follow the native ACL checks.
    s=replace(s,"        ('model', model_meta.get('knowledge') or []),",
        "        ('model', (model_meta.get('knowledge') or []) if user.role == 'admin' else []),")
    s=replace(s,"    for func in builtin_functions:\n        callable =",
        "    if user.get('role') != 'admin':\n"
        "        from open_webui.utils.tethys_community_access import BUILTINS, builtin_allowed\n"
        "        builtin_functions = [func for func in builtin_functions if builtin_allowed(func.__name__)]\n"
        "        tools_dict = {name: value for name, value in tools_dict.items() if name in BUILTINS}\n"
        "    for func in builtin_functions:\n        callable =")
    s=replace(s,"    for tool_id in tool_ids:\n        tool = tool_models.get(tool_id)",
        "    from open_webui.utils.tethys_community_access import search_tool_ids, native_source_allowed, NATIVE_SEARCH_FUNCTIONS, public_native_spec\n"
        "    if user.role != 'admin':\n"
        "        tool_ids = [tid for tid in tool_ids if tid in search_tool_ids()]\n"
        "    for tool_id in tool_ids:\n"
        "        tool = tool_models.get(tool_id)")
    s=replace(s,"            tools_cache = get_tools_cache(request)\n            tool_contents_cache = get_tool_contents_cache(request)",
        "            if user.role != 'admin' and not native_source_allowed(tool_id, tool.content):\n"
        "                continue\n"
        "            tools_cache = get_tools_cache(request)\n            tool_contents_cache = get_tool_contents_cache(request)")
    s=replace(s,"            for spec in tool.specs:\n                # TODO: Fix hack for OpenAI API",
        "            for spec in tool.specs:\n"
        "                if user.role != 'admin':\n"
        "                    if spec.get('name') not in NATIVE_SEARCH_FUNCTIONS:\n"
        "                        continue\n"
        "                    spec = public_native_spec(spec)\n"
        "                # TODO: Fix hack for OpenAI API")
    s=replace(s,"        return await function(*args, **kwargs)\n\n    guarded.__tool_id__ = tool_id",
        "        from open_webui.utils.tethys_community_access import native_search_id, native_source_allowed, native_args_allowed\n"
        "        if tool_id == native_search_id():\n"
        "            bound_user = (getattr(function, '__extra_params__', None) or {}).get('__user__') or {}\n"
        "            if bound_user.get('role') != 'admin':\n"
        "                current = await Tools.get_tool_by_id(tool_id)\n"
        "                if not current or not native_source_allowed(tool_id, current.content) or not native_args_allowed(function.__name__, args, kwargs):\n"
        "                    return '{\"status\":\"unavailable\",\"error\":\"profile_not_allowed\"}'\n"
        "        return await function(*args, **kwargs)\n\n    guarded.__tool_id__ = tool_id")
    return s

def patch_discovery(s, name):
    if name=="tools":
        s=replace(s,"    if query:\n        q = query.casefold()",
            "    if user.role != 'admin':\n"
            "        from open_webui.utils.tethys_community_access import search_tool_ids\n"
            "        tools = [tool for tool in tools if tool.id in search_tool_ids()]\n"
            "    if query:\n        q = query.casefold()")
    elif name=="functions":
        s=replace(s,"    if not ENABLE_FUNCTIONS:\n        return []\n\n    return await Functions.get_functions(db=db)",
            "    if user.role != 'admin' or not ENABLE_FUNCTIONS:\n        return []\n\n    return await Functions.get_functions(db=db)")
    # Workspace curation and low-level tool execution are admin-only.
    exceptions={"tools":{("get","/")},"functions":{("get","/")},
                "models":{("get","/model/profile/image")}}[name]
    routes=set()
    for node in ast.walk(ast.parse(s)):
        if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
            for d in node.decorator_list:
                if isinstance(d,ast.Call) and isinstance(d.func,ast.Attribute) and isinstance(d.func.value,ast.Name) and d.func.value.id=="router" and d.args and isinstance(d.args[0],ast.Constant) and isinstance(d.args[0].value,str):
                    key=(d.func.attr,d.args[0].value)
                    if key not in exceptions:routes.add(key)
    return admin_routes(s,routes)

def patch(checkout):
    raw=(checkout/ROUTER).read_bytes()
    if blob(raw)!="c9a51addec183efbe2e862f75f71d7791a4389cd":
        raise ValueError("unsupported upstream chats router")
    router=patch_router(raw.decode())
    model=patch_model((checkout/MODEL).read_text())
    socket_raw=(checkout/SOCKET).read_bytes()
    middleware_raw=(checkout/MIDDLEWARE).read_bytes()
    if blob(socket_raw)!="ac04f97d6d91eefe133a7a776fe1b62104f60e79":
        raise ValueError("unsupported socket main.py")
    if blob(middleware_raw)!="a4f5a8f1f8b05320e5dd4f1ece3ed4d367e94f61":
        raise ValueError("unsupported middleware.py")
    edits=((ROUTER,router),(MODEL,model),(SOCKET,patch_socket(socket_raw.decode())),
           (MIDDLEWARE,patch_middleware(middleware_raw.decode())),(MAIN,patch_main((checkout/MAIN).read_text())),(TOOLS,patch_tools((checkout/TOOLS).read_text())))
    for name,expected in (("tools","656d914b8692bb641515b13b39bd2c983801b300"),("models","3a4eff2cefccd99feed91743054aefe8af109639"),("functions","56f6c6ad10af5ac67c1e06631eab1acd29e01124")):
        path=ROUTER_DIR/(name+".py")
        raw=(checkout/path).read_bytes()
        if blob(raw)!=expected:raise ValueError("unsupported discovery router "+name)
        edits+=((path,patch_discovery(raw.decode(),name)),)
    for name,value in edits:
        compile(value,str(name),"exec")
    for name,value in edits:
        (checkout/name).write_text(value)
    shutil.copyfile(ROOT/"community/server_projection.py",checkout/UTIL/"tethys_community_projection.py")
    shutil.copyfile(ROOT/"community/chat_route.py",checkout/UTIL/"tethys_community_route.py")
    shutil.copyfile(ROOT/"community/http_policy.py",checkout/UTIL/"tethys_community_http.py")
    shutil.copyfile(ROOT/"community/access_policy.py",checkout/UTIL/"tethys_community_access.py")
if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("checkout",type=Path)
    patch(p.parse_args().checkout)
