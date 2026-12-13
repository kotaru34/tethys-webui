"""Run in the disposable OWUI container, against its fixture DB only."""
import asyncio,sys,json
from open_webui.models.chats import Chats
async def main():
    message=await Chats.get_message_by_id_and_message_id(sys.argv[1],sys.argv[2])
    raw=json.dumps(message)
    assert "HIDDEN_REASON_MARKER" in raw
    assert "HIDDEN_ARGS_MARKER" in raw
    assert "attempted rewrite" not in raw
    print("PASS canonical history survives projected client write")
asyncio.run(main())
