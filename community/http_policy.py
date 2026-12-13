"""HTTP-only policy for the staged ordinary-account browser chat.

A verified socket is a transport prerequisite, not proof of a real browser.
Internal provider function calls do not traverse these FastAPI dependencies.
"""
from fastapi import Depends, HTTPException, Request
from open_webui.utils.auth import get_verified_user
from open_webui.socket.main import get_user_id_from_session_pool
from open_webui.models.chats import Chats
from .tethys_community_access import allowed_model

def valid_browser_shape(body):
    if not isinstance(body,dict):
        return False
    sid=body.get("session_id")
    model=body.get("model")
    cid=body.get("chat_id")
    if not isinstance(sid,str) or not sid or not isinstance(model,str) or not model:
        return False
    if cid:
        if not isinstance(cid,str) or ":" in cid:
            return False
    elif "parent_id" not in body or body["parent_id"] is not None:
        return False
    ids=body.get("message_ids")
    if ids is None:
        mid=body.get("id")
    elif isinstance(ids,list) and len(ids)==1 and isinstance(ids[0],dict) and ids[0].get("model_id")==model:
        mid=ids[0].get("message_id")
    else:
        return False
    if not isinstance(mid,str) or not mid:
        return False
    if model.startswith("agent:") or any(body.get(k) for k in ("automation_id","machine_id","terminal_id")):
        return False
    return True

async def require_browser_chat(request:Request,user=Depends(get_verified_user)):
    if user.role=="admin":
        return
    body=await request.json()
    if not valid_browser_shape(body) or not allowed_model(body.get("model")):
        raise HTTPException(403,"Use the standard saved chat.")
    if await get_user_id_from_session_pool(body["session_id"])!=user.id:
        raise HTTPException(403,"An authenticated chat session is required.")
    if body.get("chat_id") and not await Chats.is_chat_owner(body["chat_id"],user.id):
        raise HTTPException(403,"Use your own saved chat.")
