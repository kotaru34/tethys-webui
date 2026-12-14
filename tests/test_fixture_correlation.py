"""Regression: hidden tool outputs must not satisfy a fixture's tool call."""
import unittest
from unittest.mock import patch
from tool_roundtrip_provider import handle_tool_fixture,CALL_ID,PROMPT,ANSWER

def run(messages,tool_name):
    chunks=[]
    spec={"name":tool_name}
    if tool_name=="search_web":
        spec["parameters"]={"properties":{"profile":{"enum":["standard","private","tor"]},
                                          "category":{"enum":["standard","onion"]}}}
    with patch("tool_roundtrip_provider.time.sleep"):
        assert handle_tool_fixture({"messages":messages,"tools":[{"function":spec}]},
                                   lambda **kw:chunks.append(kw))
    return [c["choices"][0]["delta"] for c in chunks]

def hidden(marker="current_timestamp"):
    return {"role":"tool","tool_call_id":"hidden-memory","content":marker}

def output(call_id,content):
    return {"role":"tool","tool_call_id":call_id,"content":content}

class FixtureCorrelation(unittest.TestCase):
    def check_call(self,prompt,name,call_id,marker,answer):
        msg=[{"role":"user","content":prompt},hidden(marker)]
        first=run(msg,name)
        calls=[c for d in first for c in d.get("tool_calls",[])]
        self.assertEqual([c["id"] for c in calls],[call_id])
        assistant={"role":"assistant","tool_calls":calls}
        wrong=run(msg+[assistant,output(call_id,"wrong response")],name)
        self.assertNotIn(answer,[d.get("content") for d in wrong])
        right=run(msg+[assistant,output(call_id,marker)],name)
        self.assertIn(answer,[d.get("content") for d in right])
    def test_native_time(self):
        self.check_call(PROMPT,"get_current_timestamp",CALL_ID,"current_timestamp",ANSWER)
    def test_mcp(self):
        self.check_call("TETHYS_MCP_FIXTURE","public-fixture_lookup","mcp-fixture-call",
                        "TETHYS_PUBLIC_MCP_RESULT","MCP fixture completed.")
    def test_native_search(self):
        self.check_call("TETHYS_NATIVE_SEARCH_FIXTURE:standard:allowed","search_web","native-search-fixture-call",
                        "TETHYS_NATIVE_EXECUTED_standard","Native search fixture accepted.")
if __name__=="__main__":unittest.main()
