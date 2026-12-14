"""Real global Filter fixture, using only disposable accounts and provider."""
from saved_chat_acceptance import BASE,call,login
from browser_transport import complete_browser

def main():
    admin=login("admin@example.test");user=login("user@example.test")
    fid="tethys_global_filter_fixture"
    source='''class Filter:
    def inlet(self, body: dict) -> dict:
        body["messages"].insert(0, {"role":"system","content":"TETHYS_GLOBAL_FILTER_SENTINEL"})
        return body
'''
    created=call("/api/v1/functions/create",admin,{"id":fid,"name":"Fixture global filter","content":source,"meta":{}})
    if not created["is_active"]:
        assert call("/api/v1/functions/id/"+fid+"/toggle",admin,{})["is_active"]
    if not created["is_global"]:
        assert call("/api/v1/functions/id/"+fid+"/toggle/global",admin,{})["is_global"]
    complete_browser(BASE,call,admin,"tethys-ci-model",prompt="TETHYS_FILTER_SCOPE_FIXTURE",answer="Admin filter observed.",admin=True)
    result=complete_browser(BASE,call,user,"tethys-ci-model",prompt="TETHYS_FILTER_SCOPE_FIXTURE",answer="Community filter isolated.")
    assert "TETHYS_GLOBAL_FILTER_SENTINEL" not in result["wire"]
    print("PASS global filter execution denied for community; admin behavior preserved")
if __name__=="__main__":main()
