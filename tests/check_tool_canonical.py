"""Check canonical reasoning and executed tool result in the disposable DB."""
import asyncio,json,sys
from open_webui.models.chats import Chats
async def main():
    message=await Chats.get_message_by_id_and_message_id(sys.argv[1],sys.argv[2])
    raw=json.dumps(message)
    for marker in ("TETHYS_FIXTURE_PRIVATE_REASON","TETHYS_FIXTURE_PRIVATE_CALL_ID","current_timestamp","Tethys fixture tool round-trip complete."):
        assert marker in raw,marker
    assert message.get("done") is True
    print("PASS canonical native tool round-trip preserved")
asyncio.run(main())
