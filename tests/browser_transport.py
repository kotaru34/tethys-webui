"""Disposable fixture: exercise the normal authenticated socket chat route."""
import json,threading,uuid,time
import socketio

def connect_authenticated(client,base,call,token):
    """Wait for the same authenticated user-join ACK as the native UI."""
    identity=call("/api/v1/auths/",token)["id"]
    client.connect(base,auth={"token":token},transports=["websocket"],socketio_path="ws/socket.io",wait_timeout=20)
    try:
        ack=client.call("user-join",{"auth":{"token":token}},timeout=20)
        assert isinstance(ack,dict) and ack.get("id")==identity,"Socket authentication not acknowledged"
    except BaseException:
        client.disconnect()
        raise

def complete_browser(base,call,token,model,*,prompt="synthetic fixture only",answer="fixture answer",admin=False,extra=None,chat_id=None,parent_id=None,user_id=None):
    client=socketio.Client(reconnection=False,request_timeout=15)
    received=[]
    done=threading.Event()
    mid=str(uuid.uuid4())
    uid=user_id or str(uuid.uuid4())
    @client.on("events")
    def event(packet):
        if not isinstance(packet,dict) or packet.get("message_id")!=mid:return
        received.append(packet)
        item=packet.get("data") or {}
        if item.get("type")=="chat:message:error" or (item.get("type")=="chat:completion" and (item.get("data") or {}).get("done") is True):
            done.set()
    connect_authenticated(client,base,call,token)
    try:
        body={"model":model,"stream":True,"session_id":client.get_sid("/"),"parent_id":parent_id,"id":mid,
              "messages":[{"role":"user","content":prompt}],
              "user_message":{"role":"user","id":uid,"content":prompt,"parentId":parent_id,
                              "childrenIds":[mid],"timestamp":int(time.time())}}
        if chat_id:
            body['chat_id']=chat_id
        body.update(extra or {})
        if not admin:
            for change in ({"model":"not-the-community-model"},{"tool_ids":["server:mcp:private-fixture"]},{"tools":[]}):
                call("/api/chat/completions",token,{**body,**change},expected=403)
            assert [x["id"] for x in call("/api/models",token)["data"]]==[model]
        res=call("/api/chat/completions",token,body)
        assert res.get("run_ids"),res
        assert done.wait(60),"No final browser chat event"
        wire=json.dumps(received)
        assert answer in wire,wire[-3500:]
        if not admin:
            assert not any((p.get("data") or {}).get("type")=="response:completion" for p in received),wire[:500]
        saved=call("/api/v1/chats/"+res["chat_id"],token)
        assert answer in json.dumps(saved)
        # Wait until final accounting/cleanup, not just the completion event.
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            if not call("/api/v1/chats/"+res["chat_id"]+"/runs",token).get("run_ids"):
                break
            time.sleep(.2)
        else:raise AssertionError("Browser chat run did not finish")
        return {"chat_id":res["chat_id"],"message_id":mid,"user_id":uid,"wire":wire,"saved":saved}
    finally:client.disconnect()
