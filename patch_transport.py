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
def replace(s,a,b):
    if s.count(a)!=1: raise ValueError("unexpected source anchor: "+a[:100])
    return s.replace(a,b,1)
def blob(raw):
    return hashlib.sha1(f"blob {len(raw)}\0".encode()+raw).hexdigest()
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
    return replace(s,"    for func in builtin_functions:\n        callable =",
        "    if user.get('role') != 'admin':\n"
        "        from open_webui.utils.tethys_community_access import BUILTINS\n"
        "        builtin_functions = [func for func in builtin_functions if func.__name__ in BUILTINS]\n"
        "        tools_dict = {name: value for name, value in tools_dict.items() if name in BUILTINS}\n"
        "    for func in builtin_functions:\n        callable =")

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
