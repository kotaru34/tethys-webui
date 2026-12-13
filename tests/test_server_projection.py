import json
import unittest
from copy import deepcopy
from community.server_projection import (
    project_message, project_chat_payload, project_completion_snapshot,
    preserve_canonical_assistants, public_text, project_sources
)

class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.raw = {"id":"a","role":"assistant","content":"SECRET legacy", "done":True,
            "output":[{"type":"reasoning","content":[{"text":"SECRET thought"}]},
                {"type":"function_call","name":"search_web","arguments":"SECRET args"},
                {"type":"function_call_output","output":[{"text":"SECRET result"}]},
                {"type":"message","role":"assistant","content":[{"type":"output_text","text":"answer"}]}],
            "usage":{"secret":"SECRET stats"}, "contextSummary":"SECRET summary",
            "statusHistory":[{"description":"SECRET status"}],
            "sources":[{"source":{"url":"https://example.test/a","name":"SECRET source"},
                        "document":["SECRET document"],"metadata":[{"source":"https://example.test/a","secret":"SECRET metadata"}],
                        "citation_ids":[3]}]}
    def test_project_and_no_mutation(self):
        before=deepcopy(self.raw)
        result=project_message(self.raw)
        self.assertEqual(self.raw,before)
        self.assertEqual(result["content"],"answer")
        self.assertEqual(len(result["output"]),len(self.raw["output"]))
        self.assertEqual(result["output"][1]["activity"],"searching")
        self.assertNotIn("SECRET",json.dumps(result))
        self.assertEqual(result["sources"][0]["citation_ids"],[3])
    def test_nested_chat_and_snapshot(self):
        raw={"chat":{"history":{"messages":{"a":self.raw}},"messages":[self.raw]},"context_usage":"SECRET"}
        self.assertNotIn("SECRET",json.dumps(project_chat_payload(raw)))
        e={"type":"chat:completion","data":{**self.raw,"sequence":5,"error":{"content":"SECRET error"}}}
        projected=project_completion_snapshot(e)
        self.assertEqual(projected["data"]["sequence"],5)
        self.assertNotIn("SECRET",json.dumps(projected))
        self.assertIsNone(project_completion_snapshot({"type":"response:completion","data":{"delta":"SECRET"}}))
    def test_legacy_and_links(self):
        self.assertEqual(public_text('a<details>hidden<think>more</think></details>b'),'ab')
        self.assertEqual(public_text('a<think>secret'),'a')
        self.assertEqual(public_text('a<details type="reasoning"'),'a')
        self.assertEqual(project_sources([{"source":{"id":"http://127.0.0.1:8000/x"},"document":["SECRET"]}]),[])
        self.assertEqual(project_sources([{"source":{"id":"https://a:b@example.test/x"},"document":["SECRET"]}]),[])
    def test_projected_client_cannot_replace_server_message(self):
        stored={"a":self.raw}
        incoming={"a":project_message(self.raw),"u":{"role":"user","content":"new"}}
        result=preserve_canonical_assistants(stored,incoming)
        self.assertEqual(result["a"],self.raw)
        self.assertEqual(result["u"],incoming["u"])
        self.assertNotEqual(result["a"],incoming["a"])
class WireTests(unittest.TestCase):
    def test_wire_allowlist(self):
        from community.server_projection import project_wire_event
        raw={"type":"chat:completion","data":{"output":[
            {"type":"reasoning","content":[{"text":"SECRET reasoning"}]},
            {"type":"function_call","name":"search_web","arguments":"SECRET args"},
            {"type":"message","role":"assistant","content":[{"type":"output_text","text":"answer"}]}],
            "usage":{"SECRET":42},"context_breakdown":"SECRET context","sequence":5}}
        before=deepcopy(raw)
        projected=project_wire_event(raw)
        self.assertEqual(raw,before)
        self.assertNotIn("SECRET",json.dumps(projected))
        self.assertEqual(projected["data"]["sequence"],5)
        self.assertEqual(projected["data"]["output"][1]["activity"],"searching")
        self.assertEqual(project_wire_event(projected),projected)
        for kind in ("response:completion","execute","embeds","files","input","confirmation","notification"):
            self.assertIsNone(project_wire_event({"type":kind,"data":{"delta":"SECRET"}}))
        self.assertIsNone(project_wire_event({"type":"chat:completion","data":{"choices":[{"delta":{"content":"SECRET"}}]}}))
        self.assertNotIn("SECRET",json.dumps(project_wire_event({"type":"status","data":{"description":"SECRET","done":True}})))
    def test_throttle(self):
        from community.server_projection import SnapshotThrottle
        t=SnapshotThrottle(.15)
        self.assertTrue(t.due(0))
        self.assertFalse(t.due(.1))
        self.assertTrue(t.due(.16))
        self.assertTrue(t.due(.17,True))
        self.assertFalse(t.due(.18))
if __name__=="__main__":unittest.main()
