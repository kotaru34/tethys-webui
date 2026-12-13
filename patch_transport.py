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
def patch(checkout):
    raw=(checkout/ROUTER).read_bytes()
    if blob(raw)!="c9a51addec183efbe2e862f75f71d7791a4389cd":
        raise ValueError("unsupported upstream chats router")
    router=patch_router(raw.decode())
    model=patch_model((checkout/MODEL).read_text())
    for name,value in ((ROUTER,router),(MODEL,model)):
        compile(value,str(name),"exec")
    (checkout/ROUTER).write_text(router)
    (checkout/MODEL).write_text(model)
    shutil.copyfile(ROOT/"community/server_projection.py",checkout/UTIL/"tethys_community_projection.py")
    shutil.copyfile(ROOT/"community/chat_route.py",checkout/UTIL/"tethys_community_route.py")
if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("checkout",type=Path)
    patch(p.parse_args().checkout)
