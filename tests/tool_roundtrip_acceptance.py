"""Live synthetic provider, native time tool and role-specific wire acceptance."""
import json
from saved_chat_acceptance import BASE,call,login
from browser_transport import complete_browser
from tool_roundtrip_provider import PROMPT,MARKER,CALL_ID,ANSWER

def main():
    admin=login("admin@example.test")
    user=login("user@example.test")
    ordinary=complete_browser(BASE,call,user,"tethys-ci-model",prompt=PROMPT,answer=ANSWER)
    privileged=complete_browser(BASE,call,admin,"tethys-ci-model",prompt=PROMPT,answer=ANSWER,admin=True)
    for marker in (MARKER,CALL_ID,"current_timestamp"):
        assert marker not in ordinary["wire"],marker
        assert marker not in json.dumps(ordinary["saved"]),marker
        assert marker in json.dumps(privileged["saved"]),marker
    assert MARKER in privileged["wire"],"Admin reasoning missing"
    call("/api/v1/chats/"+privileged["chat_id"],user,expected=401)
    for path in ("/api/v1/models/list","/api/v1/models/export","/api/v1/tools/list","/api/v1/tools/export",
                 "/api/v1/tools/id/server:mcp:private-fixture/specs","/api/v1/chats/stats/export"):
        call(path,user,expected=401)
    assert call("/api/v1/functions/",user)==[]
    print(json.dumps({k:ordinary[k] for k in ("chat_id","message_id")}))
if __name__=="__main__":main()
