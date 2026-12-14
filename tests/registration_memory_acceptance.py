"""Native signup gate and SQL memory-scope acceptance (disposable instance).
Vector embeddings and actual memory latency are separate acceptance gates.
"""
import json,sys,uuid,time
import socketio
from saved_chat_acceptance import BASE,call,login
from browser_transport import complete_browser

USER2="second@example.test"
PASSWORD="Fixture-Only-Password42!"

def setup():
    admin=login("admin@example.test")
    call("/api/v1/configs/import",admin,{"config":{
        "ui.enable_signup":True,"ui.default_user_role":"pending","memories.enable":True
    }})
    permissions=call("/api/v1/users/default/permissions",admin)
    permissions["features"]["memories"]=True
    permissions["settings"]["interface"]=True
    call("/api/v1/users/default/permissions",admin,permissions)
    pending=call("/api/v1/auths/signup",body={"name":"Second fixture","email":USER2,"password":PASSWORD})
    assert pending["role"]=="pending",pending
    token=pending["token"]
    for path in ("/api/models","/api/v1/chats/","/api/v1/memories/"):
        call(path,token,expected=401)
    call("/api/chat/completions",token,{"model":"tethys-ci-model","messages":[]},expected=401)
    call("/api/v1/users/"+pending["id"]+"/update",token,{"role":"user"},expected=401)
    call("/api/v1/users/"+pending["id"]+"/update",admin,{"role":"user"})
    token=login(USER2)
    assert call("/api/models",token)["data"]==[],"Approved user without model grant sees Yuki"
    # Prove native model ACL, rather than only the menu or our socket prerequisite.
    client=socketio.Client(reconnection=False,request_timeout=15)
    client.connect(BASE,auth={"token":token},transports=["websocket"],socketio_path="ws/socket.io",wait_timeout=20)
    try:
        uid,mid=str(uuid.uuid4()),str(uuid.uuid4())
        body={"model":"tethys-ci-model","stream":True,"session_id":client.get_sid("/"),"parent_id":None,"id":mid,
              "messages":[{"role":"user","content":"ACL fixture"}],
              "user_message":{"role":"user","id":uid,"content":"ACL fixture","parentId":None,
                              "childrenIds":[mid],"timestamp":int(time.time())}}
        call("/api/chat/completions",token,body,expected=400)
    finally:client.disconnect()
    first=call("/api/v1/auths/",login("user@example.test"))["id"]
    call("/api/v1/models/model/access/update",admin,{"id":"tethys-ci-model","access_grants":[
        {"principal_type":"user","principal_id":i,"permission":"read"} for i in (first,pending["id"])]})
    assert [m["id"] for m in call("/api/models",token)["data"]]==["tethys-ci-model"]
    complete_browser(BASE,call,token,"tethys-ci-model")
    call("/api/v1/users/user/settings/update",admin,{"ui":{"memory":False}})
    call("/api/v1/users/user/settings/update",token,{"ui":{"memory":True}})
    assert call("/api/v1/users/user/settings",admin)["ui"]["memory"] is False
    assert call("/api/v1/users/user/settings",token)["ui"]["memory"] is True
    print(pending["id"])

def check(ids):
    for email,label in (("admin@example.test","admin"),("user@example.test","user"),(USER2,"second")):
        token=login(email)
        own=ids[label]
        for path,body in (("/api/v1/memories/",None),("/api/v1/memories/search",{"query":"TETHYS_SCOPE"})):
            result=call(path,token,body)
            assert own in [item["id"] for item in result],(label,path)
            assert all(other not in [item["id"] for item in result] for k,other in ids.items() if k!=label),(label,path)
        for k,other in ids.items():
            if k==label:continue
            assert call("/api/v1/memories/search",token,{"memory_id":other})==[]
            call("/api/v1/memories/"+other+"/update",token,{"content":"cross-account attempt"},expected=404)
    print("PASS pending registration, manual approval, memory settings and per-user SQL memory isolation")

if __name__=="__main__":
    if sys.argv[1]=="setup":setup()
    else:check(json.loads(sys.argv[2]))
