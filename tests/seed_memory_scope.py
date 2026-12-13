"""Seed disposable SQL rows, intentionally without vector embeddings."""
import asyncio,json,sys
from open_webui.models.memories import Memories
async def main():
    users=json.loads(sys.argv[1])
    users["second"]=sys.argv[2]
    result={}
    for label,uid in users.items():
        row=await Memories.insert_new_memory(uid,"TETHYS_SCOPE "+label,memory_type="user",path="fixture")
        result[label]=row.id
    print(json.dumps(result))
asyncio.run(main())
