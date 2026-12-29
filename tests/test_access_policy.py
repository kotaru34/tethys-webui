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
    def test_native_title_task_only(self):
        with patch.dict(os.environ,{"TETHYS_COMMUNITY_MODEL_ID":"yuki"},clear=True):
            for flag in (True,False):
                payload=normalize_browser_payload({"model":"yuki","background_tasks":{
                    "title_generation":flag,"tags_generation":True,"follow_up_generation":True,
                    "unknown_task":{"model":"private"}}})
                self.assertEqual(payload["background_tasks"],{"title_generation":flag})
            for tasks in (None,[],True,"title_generation",{},{"tags_generation":True},
                          {"title_generation":1},{"title_generation":"true"},{"title_generation":{}},
                          {"title_generation":None}):
                payload=normalize_browser_payload({"model":"yuki","background_tasks":tasks})
                self.assertNotIn("background_tasks",payload)
            self.assertNotIn("background_tasks",normalize_browser_payload({"model":"yuki"}))

    def test_guidance_not_exposed_in_community_model_list(self):
        original=[{"id":"yuki","info":{"params":{"model_controls":{"mode":{"composer":"both",
            "options":{"a":{"label":"A","params":{},"composer_icon":"code","developer_hint":"private guidance"}}}}}}}]
        with patch.dict(os.environ,{"TETHYS_COMMUNITY_MODEL_ID":"yuki"},clear=True):
            option=public_model_list(original)[0]["info"]["params"]["model_controls"]["mode"]["options"]["a"]
        self.assertNotIn("developer_hint",option)
        self.assertEqual(option["composer_icon"],"code")
        self.assertEqual(original[0]["info"]["params"]["model_controls"]["mode"]["options"]["a"]["developer_hint"],"private guidance")

    def test_invalid_connector_configuration(self):
        with patch.dict(os.environ,{"TETHYS_COMMUNITY_SEARCH_TOOL_IDS":'["server:mcp:public","local-tool"]'}):
            self.assertEqual(search_tool_ids(),[])

    def test_native_pin_and_profile(self):
        import hashlib
        from community.access_policy import native_search_id,native_source_allowed,native_args_allowed,public_native_spec
        content="fixture"
        with patch.dict(os.environ,{"TETHYS_COMMUNITY_SEARCH_NATIVE_ID":"search",
             "TETHYS_COMMUNITY_SEARCH_NATIVE_SHA256":hashlib.sha256(content.encode()).hexdigest()},clear=True):
            self.assertEqual(native_search_id(),"search")
            self.assertEqual(search_tool_ids(),["search"])
            self.assertTrue(native_source_allowed("search",content))
            self.assertFalse(native_source_allowed("search",content+"changed"))
            self.assertTrue(native_args_allowed("search_web",(),{"profile":"standard"}))
            for profile in ("standard","private","tor"):
                self.assertTrue(native_args_allowed("search_web",(),{"profile":profile}))
            self.assertTrue(native_args_allowed("search_web",(),{"profile":"tor","category":"onion"}))
            for args in ({"profile":"invalid"},{"profile":None},{"category":"onion"},{"profile":"private","category":"onion"},{"__user__":{}},{"operation":"shell"}):
                self.assertFalse(native_args_allowed("search_web",(),args))
            self.assertFalse(native_args_allowed("unsafe",(),{}))
            source={"parameters":{"properties":{"profile":{"enum":["standard","private","tor"]},"category":{"enum":["wiki","onion"]}}}}
            result=public_native_spec(source)
            self.assertEqual(result["parameters"]["properties"]["profile"]["enum"],["standard","private","tor"])
            self.assertEqual(result["parameters"]["properties"]["category"]["enum"],["wiki","onion"])
            self.assertIsNot(result,source)
            self.assertEqual(source["parameters"]["properties"]["profile"]["enum"],["standard","private","tor"])
