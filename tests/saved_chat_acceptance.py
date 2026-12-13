"""Use the disposable analytics HTTP fixture; no production users or database."""
import json,sys,urllib.request,urllib.error,uuid
BASE="http://127.0.0.1:18080"
def call(path,token=None,body=None,expected=200,raw=False):
    headers={"Content-Type":"application/json"}
    if token: headers["Authorization"]="Bearer "+token
    req=urllib.request.Request(BASE+path,headers=headers,data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req,timeout=60) as r:
            assert r.status==expected,(path,r.status)
            data=r.read()
            return data if raw else json.loads(data)
    except urllib.error.HTTPError as e:
        assert e.code==expected,(path,e.code,e.read()[:500])
        return None
def login(email):
    return call("/api/v1/auths/signin",body={"email":email,"password":"Fixture-Only-Password42!"})["token"]
def fixture():
    mid=str(uuid.uuid4())
    message={"id":mid,"role":"assistant","parentId":None,"childrenIds":[],"done":True,"content":"PUBLIC ANSWER",
        "output":[{"type":"reasoning","id":"r","content":[{"type":"reasoning_text","text":"HIDDEN_REASON_MARKER"}]},
                  {"type":"function_call","id":"f","name":"search_web","arguments":"HIDDEN_ARGS_MARKER"},
                  {"type":"message","role":"assistant","id":"m","content":[{"type":"output_text","text":"PUBLIC ANSWER"}]}]}
    return mid,{"title":"Community fixture","models":["tethys-ci-model"],"history":{"messages":{mid:message},"currentId":mid}}
def check(payload):
    data=payload if isinstance(payload,bytes) else json.dumps(payload).encode()
    assert b"PUBLIC ANSWER" in data,data[:500]
    assert b"HIDDEN_REASON_MARKER" not in data,data[:500]
    assert b"HIDDEN_ARGS_MARKER" not in data,data[:500]
def main():
    admin=login("admin@example.test");user=login("user@example.test")
    mid,chat=fixture()
    created=call("/api/v1/chats/new",user,{"chat":chat})
    check(created)
    route="/api/v1/chats/"+created["id"]
    saved=call(route,user);check(saved)
    check(call("/api/v1/chats/all",user,raw=True))
    projected=saved["chat"]
    projected["title"]="Changed title"
    check(call(route,user,{"chat":projected}))
    check(call(route,user))
    call(route+"/messages/"+mid,user,{"content":"attempted rewrite"},expected=403)
    archived=call(route+"/archive",user,{})
    assert archived["archived"] is True
    assert "HIDDEN_" not in json.dumps(archived)
    listing=call("/api/v1/chats/all/archived",user)
    assert any(item["id"]==created["id"] for item in listing)
    assert "HIDDEN_" not in json.dumps(listing)
    check(call(route,user))
    _,admin_chat=fixture()
    own=call("/api/v1/chats/new",admin,{"chat":admin_chat})
    assert "HIDDEN_REASON_MARKER" in json.dumps(own)
    assert "HIDDEN_ARGS_MARKER" in json.dumps(call("/api/v1/chats/"+own["id"],admin))
    # Emit synthetic account/chat identifiers for privileged verification of the canonical row.
    print(json.dumps({"chat_id":created["id"],"message_id":mid}))
if __name__=="__main__":main()
