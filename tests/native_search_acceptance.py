"""Synthetic native Python tool exercises the pinned-source guard and profile authorization."""
import json,sys,hashlib
from pathlib import Path
from saved_chat_acceptance import BASE,call,login
from browser_transport import complete_browser

def main():
    ids=json.loads(sys.argv[1]);admin=login("admin@example.test");user=login("user@example.test")
    content=Path(__file__).with_name("native_search_fixture.py").read_text()
    tool_id="public_search_fixture"
    call("/api/v1/tools/create",admin,{"id":tool_id,"name":"Native Search Fixture","content":content,"meta":{},
         "access_grants":[{"principal_type":"user","principal_id":ids["user"],"permission":"read"}]})
    stored=call("/api/v1/tools/id/"+tool_id,admin)
    assert hashlib.sha256(stored["content"].encode()).hexdigest()==hashlib.sha256(content.encode()).hexdigest(),"fixture source was rewritten"
    assert tool_id in [t["id"] for t in call("/api/v1/tools/",user)]
    for profile,expected in (("standard","allowed"),("private","allowed"),("tor","allowed"),("tor-onion","allowed"),("private-onion","denied"),("invalid","denied")):
        result=complete_browser(BASE,call,user,"tethys-ci-model",prompt=f"TETHYS_NATIVE_SEARCH_FIXTURE:{profile}:{expected}",answer="Native search fixture accepted.")
        assert "TETHYS_NATIVE_EXECUTED_" not in result["wire"]
        assert "TETHYS_NATIVE_EXECUTED_" not in json.dumps(result["saved"])
    complete_browser(BASE,call,admin,"tethys-ci-model",prompt="TETHYS_NATIVE_SEARCH_FIXTURE:tor:admin",
                     answer="Native search fixture accepted.",admin=True,extra={"tool_ids":[tool_id]})
    print("PASS native search all three profiles, Tor onion, invalid profile and non-Tor onion denial, admin preservation")
if __name__=="__main__":main()
