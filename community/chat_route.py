"""Projection of explicit saved-chat HTTP response models (not streaming completions)."""
import json
from typing import get_args
from fastapi.routing import APIRoute
from starlette.responses import Response
from .tethys_community_projection import project_chat_payload

def is_chat_model(model):
    return getattr(model,"__name__",None) in ("ChatResponse","ChatAccessResponse") or any(
        is_chat_model(arg) for arg in get_args(model)
    )

class CommunityChatRoute(APIRoute):
    def get_route_handler(self):
        handler=super().get_route_handler()
        if not is_chat_model(self.response_model):
            return handler
        async def route(request):
            response=await handler(request)
            viewer=getattr(request.state,"user",None)
            if getattr(viewer,"role",None)=="admin":
                return response
            if not 200<=response.status_code<300:
                return response
            if not isinstance(response,Response) or not hasattr(response,"body"):
                raise RuntimeError("Unexpected saved-chat response transport")
            if not response.headers.get("content-type","").startswith("application/json"):
                raise RuntimeError("Unexpected saved-chat response type")
            payload=project_chat_payload(json.loads(response.body))
            response.body=json.dumps(payload,ensure_ascii=False,separators=(",",":"),allow_nan=False).encode()
            response.headers["content-length"]=str(len(response.body))
            return response
        return route
