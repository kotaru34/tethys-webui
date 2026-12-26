import json
import unittest
from tool_discovery.tethys import (
    CALL_FORMAT, DEFAULT_PROMPT, SCHEMA_TOOL_NAME, build_catalog, encode,
    known_context, make_instruction, next_no_progress, schema_key, schema_result,
)


def spec(name, desc="description"):
    return {"name": name, "description": desc, "parameters": {"type": "object", "properties": {}}}


class TethysDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.candidates = {"alpha": spec("alpha"), "beta": spec("beta")}
        self.catalog = build_catalog(self.candidates)
        self.policy = {"catalog": self.catalog, "list_tools": True, "max_batch": 5}

    def result(self, names, **changes):
        return json.loads(schema_result(names, self.candidates, {**self.policy, **changes}))

    def test_catalog_sorted_and_bounded(self):
        self.assertEqual(build_catalog({"b": spec("b", "1234567"), "a": spec("a", "foo")}, True, 4),
                         "Deferred tools:\n- a: foo\n- b: 123…\n")
        self.assertEqual(build_catalog(self.candidates, False), "Deferred tools:\n- alpha\n- beta\n")
        self.assertEqual(build_catalog(self.candidates, True, 0), build_catalog(self.candidates, False))

    def test_prompt(self):
        self.assertIn(DEFAULT_PROMPT, make_instruction("", self.catalog, True))
        self.assertIn(self.catalog, make_instruction("custom", self.catalog, True))
        self.assertNotIn(self.catalog, make_instruction("custom", self.catalog, False))
        self.assertIn("custom", make_instruction("custom", self.catalog, False))
        self.assertIn(CALL_FORMAT, make_instruction("old params instructions", self.catalog, False))
        self.assertIn('"params":{"query":"example"}', DEFAULT_PROMPT)
        self.assertNotIn('"params":"{}"', DEFAULT_PROMPT)

    def test_exact_lookup_and_batch(self):
        self.assertEqual(self.result(["alpha", "alpha", "beta"])["tools"],
                         [self.candidates["alpha"], self.candidates["beta"]])
        self.assertEqual(self.result(["alph", "ALPHA"])["tools"], [])
        self.assertEqual(self.result(["alph"])["unknown"], ["alph"])
        self.assertTrue(schema_result(["alpha", "beta"], self.candidates, {**self.policy, "max_batch": 1}).startswith("Error:"))

    def test_catalog_on_demand(self):
        self.assertNotIn("catalog", self.result([]))
        self.assertEqual(self.result([], list_tools=False)["catalog"], self.catalog)
        self.assertNotIn("catalog", self.result([], list_tools=False, catalog_seen=True))

    def test_actual_history_only(self):
        payload = self.result(["alpha"])
        messages = [
            {"role": "assistant", "tool_calls": [{"id": "c1", "function": {"name": SCHEMA_TOOL_NAME}}]},
            {"role": "tool", "tool_call_id": "c1", "content": encode(payload)},
        ]
        before = encode(messages)
        known, seen = known_context(messages, self.candidates, self.catalog)
        self.assertEqual(known, {"alpha": schema_key(self.candidates["alpha"])})
        self.assertFalse(seen)
        self.assertEqual(self.result(["alpha", "beta"], known=known)["tools"], [self.candidates["beta"]])
        self.assertEqual(self.result(["alpha"], known=known)["already_loaded"], ["alpha"])
        self.assertEqual(encode(messages), before)
        self.assertEqual(known_context(messages[1:], self.candidates, self.catalog)[0], {})
        self.assertEqual(known_context([], self.candidates, self.catalog)[0], {})
        changed = {"alpha": spec("alpha", "different schema")}
        self.assertEqual(known_context(messages, changed, self.catalog)[0], {})
        messages[1]["content"] = encode(payload)[:-5]
        self.assertEqual(known_context(messages, self.candidates, self.catalog)[0], {})

    def test_wrapped_schema_history(self):
        def entry(name, status, payload):
            return {"tool_name": name, "status": status, "output": [{"type": "input_text", "text": encode(payload)}]}
        payload = self.result(["alpha"])
        catalog = self.result([], list_tools=False)
        messages = [
            {"role": "assistant", "tool_calls": [{"id": "batch", "function": {"name": "call_tool"}}]},
            {"role": "tool", "tool_call_id": "batch", "content": encode({"results": [
                entry(SCHEMA_TOOL_NAME, "completed", payload),
                entry(SCHEMA_TOOL_NAME, "completed", catalog),
                entry("other_tool", "completed", self.result(["beta"])),
                entry(SCHEMA_TOOL_NAME, "failed", self.result(["beta"])),
            ]})},
        ]
        before = encode(messages)
        self.assertEqual(known_context(messages, self.candidates, self.catalog),
                         ({"alpha": schema_key(self.candidates["alpha"])}, True))
        self.assertEqual(encode(messages), before)
        self.assertEqual(known_context(messages[1:], self.candidates, self.catalog), ({}, False))
        self.assertEqual(known_context(messages, {"alpha": spec("alpha", "changed")}, self.catalog)[0], {})
        messages[1]["content"] = messages[1]["content"][:-1]
        self.assertEqual(known_context(messages, self.candidates, self.catalog), ({}, False))

    def test_output_budget_keeps_complete_json(self):
        candidates = {"alpha": spec("alpha", "a" * 4000), "beta": spec("beta")}
        result = json.loads(schema_result(["alpha", "beta"], candidates, self.policy, 500))
        self.assertEqual(result["tools"], [candidates["beta"]])
        self.assertEqual(result["not_loaded_due_to_limit"], ["alpha"])
        self.assertLessEqual(len(encode(result)), 500)

    def test_no_progress_only_discovery_rounds(self):
        calls = [{"name": SCHEMA_TOOL_NAME}]
        self.assertEqual(next_no_progress(2, calls, [{"content": encode(self.result(["unknown"]))}]), 3)
        self.assertEqual(next_no_progress(2, calls, [{"content": encode(self.result(["alpha"]))}]), 0)
        self.assertEqual(next_no_progress(2, calls, [{"content": encode(self.result([], list_tools=False))}]), 0)
        self.assertEqual(next_no_progress(2, [*calls, {"name": "real_tool"}], []), 0)


    def test_suppressed_search_rounds_only(self):
        failure={"failure_protocol":"tethys-search-failure-v1","retry_disposition":"suppressed","status":"unavailable"}
        row={"content":encode(failure)}
        calls=[{"name":"tethys_search_reverse_image"}]
        self.assertEqual(next_no_progress(1,calls,[row]),2)
        self.assertEqual(next_no_progress(1,calls,[{"content":[{"type":"text","text":encode(failure)}]}]),2)
        self.assertEqual(next_no_progress(1,calls,[{"content":encode(dict(failure,retry_disposition="stop_unchanged"))}]),0)
        self.assertEqual(next_no_progress(1,[*calls,{"name":"other_tool"}],[row,row]),0)
        self.assertEqual(next_no_progress(1,calls,[{"content":encode({"status":"ok"})}]),0)
        self.assertEqual(next_no_progress(1,calls,[]),0)

        wrapped={"results":[{"tool_name":"reverse_image","status":"completed","output":[{"type":"input_text","text":encode(failure)}]}]}
        self.assertEqual(next_no_progress(1,[{"name":"call_tool"}],[{"content":encode(wrapped)}]),2)
        wrapped["results"].append({"tool_name":"other","status":"completed","output":encode(failure)})
        self.assertEqual(next_no_progress(1,[{"name":"call_tool"}],[{"content":encode(wrapped)}]),0)
