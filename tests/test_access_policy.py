import os,unittest
from unittest.mock import patch
from community.access_policy import allowed_model, search_tool_ids, public_model_list, normalize_browser_payload
class AccessPolicyTests(unittest.TestCase):
    def test_default_deny(self):
        with patch.dict(os.environ,{},clear=True):
            self.assertFalse(allowed_model("yuki"))
            self.assertEqual(public_model_list([{"id":"yuki"}]),[])
    def test_allowlist(self):
        with patch.dict(os.environ,{"TETHYS_COMMUNITY_MODEL_ID":"yuki","TETHYS_COMMUNITY_SEARCH_TOOL_IDS":'["server:mcp:public-search"]'},clear=True):
            self.assertTrue(allowed_model("yuki"))
            self.assertEqual(normalize_browser_payload({"model":"yuki"})["features"],{"memory":False})
            self.assertEqual(normalize_browser_payload({"model":"yuki","features":{"memory":True}})["features"],{"memory":True})
            self.assertFalse(allowed_model("base"))
            self.assertEqual(normalize_browser_payload({"model":"yuki"})["tool_ids"],["server:mcp:public-search"])
            self.assertEqual(normalize_browser_payload({"model":"yuki","params":{"temperature":3,"model_controls":{"yuki":{"thinking":"fast"}}}})["params"],
                             {"model_controls":{"yuki":{"thinking":"fast"}},"function_calling":"native"})
            for body in ({"model":"base"},{"model":"yuki","tool_ids":["server:mcp:private-memory"]},
                         {"model":"yuki","tools":[]},{"model":"yuki","machine_id":"private"},
                         {"model":"yuki","params":{"model_controls":{"base":{}}}}):
                with self.assertRaises(ValueError):normalize_browser_payload(body)
            original=[{"id":"base"},{"id":"yuki","info":{"meta":{"toolIds":["private"],"knowledge":[1]},"params":{"system":"private","model_controls":{}}}}]
            result=public_model_list(original)
            self.assertEqual([x["id"] for x in result],["yuki"])
            self.assertEqual(result[0]["info"]["meta"]["toolIds"],["server:mcp:public-search"])
            self.assertNotIn("system",result[0]["info"]["params"])
            self.assertIn("system",original[1]["info"]["params"])
    def test_invalid_connector_configuration(self):
        with patch.dict(os.environ,{"TETHYS_COMMUNITY_SEARCH_TOOL_IDS":'["server:mcp:public","local-tool"]'}):
            self.assertEqual(search_tool_ids(),[])
