"""Real knowledge/skill records and provider-visible manifest isolation."""
import json,sys
from pathlib import Path
from saved_chat_acceptance import BASE,call,login
from browser_transport import complete_browser
MODEL="tethys-ci-model"
def main():
    ids=json.loads(sys.argv[1]);ids["second"]=sys.argv[2]
    admin=login("admin@example.test");user=login("user@example.test")
    # Explicit read access to a skill tests our stricter role policy, not only upstream ACL.
    grants=[{"principal_type":"user","principal_id":ids[k],"permission":"read"} for k in ("user","second")]
    skill=call("/api/v1/skills/create",admin,{"id":"tethys-inherited-fixture","name":"TETHYS_SKILL_SENTINEL",
          "description":"Synthetic fixture skill","content":"---\nname: tethys-inherited-fixture\ndescription: Synthetic fixture skill\n---\nTETHYS_SKILL_SENTINEL",
          "access_grants":grants})
    knowledge=call("/api/v1/knowledge/create",admin,{"name":"TETHYS_KNOWLEDGE_SENTINEL",
          "description":"Synthetic private fixture","access_grants":[]})
    controls=json.loads((Path(__file__).resolve().parents[1]/"model_controls.example.json").read_text())
    model={"id":MODEL,"name":"Fixture Yuki","base_model_id":None,
           "meta":{"capabilities":{"builtin_tools":True,"memory":True},"skillIds":[skill["id"]],
                   "knowledge":[{"id":knowledge["id"],"name":knowledge["name"],"type":"collection"}]},
           "params":{**controls,"function_calling":"native"},"access_grants":grants}
    call("/api/v1/models/model/update",admin,model)
    call("/api/models",admin)
    complete_browser(BASE,call,admin,MODEL,prompt="TETHYS_INHERITED_SCOPE_FIXTURE",
                     answer="Admin inherited resources observed.",admin=True)
    for email in ("user@example.test","second@example.test"):
        token=login(email)
        result=complete_browser(BASE,call,token,MODEL,prompt="TETHYS_INHERITED_SCOPE_FIXTURE",
                                answer="Community inherited resources isolated.")
        for marker in ("TETHYS_KNOWLEDGE_SENTINEL","TETHYS_SKILL_SENTINEL"):
            assert marker not in result["wire"] and marker not in json.dumps(result["saved"]),marker
    print("PASS model knowledge and skill manifests isolated for two community accounts")
if __name__=="__main__":main()
