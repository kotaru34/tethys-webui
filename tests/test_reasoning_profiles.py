import copy
import json
import unittest
from pathlib import Path
from community.reasoning_profiles import apply_profiles, PROFILES, TASK_HINTS, PREFIX
from patch_reasoning import transform

CONTROLS=json.loads((Path(__file__).resolve().parents[1]/"model_controls.example.json").read_text())["model_controls"]

class ReasoningProfilesTests(unittest.TestCase):
    def test_all_24_combinations_and_no_history_mutation(self):
        for mode,(enabled,budget,total) in PROFILES.items():
            for task in TASK_HINTS:
                with self.subTest(mode=mode,task=task):
                    body={"tethys_reasoning_profile":mode,"tethys_task_profile":task,
                          "messages":[{"role":"system","content":"base"},{"role":"user","content":"question"}],
                          "max_completion_tokens":100, "thinking_budget":999, "temperature":0.5,
                          "chat_template_kwargs":{"enable_thinking":not enabled,"reasoning_effort":"high","preserve_thinking":True}}
                    original=copy.deepcopy(body)
                    out=apply_profiles(body,CONTROLS)
                    self.assertEqual(body,original)
                    self.assertEqual(out["enable_thinking"],enabled)
                    self.assertEqual(out["reasoning_effort"],"medium" if enabled else "none")
                    self.assertEqual(out.get("thinking_budget"),budget)
                    self.assertEqual(out["max_tokens"],total)
                    self.assertEqual(out["temperature"],0.5)
                    self.assertEqual(out["chat_template_kwargs"],{"preserve_thinking":True})
                    for key in ("tethys_reasoning_profile","tethys_task_profile","max_completion_tokens"):
                        self.assertNotIn(key,out)
                    self.assertEqual(out["messages"][:2],body["messages"])
                    self.assertEqual(len(out["messages"]),2+int(enabled or task!="standard"))
                    if enabled or task!="standard":
                        self.assertEqual(out["messages"][-1]["role"],"developer")
                        self.assertIn(PREFIX,out["messages"][-1]["content"])

    def test_tool_pair_and_repeat_dispatch(self):
        messages=[{"role":"system","content":"base"},{"role":"user","content":"old"},
                  {"role":"assistant","content":"old answer"},{"role":"user","content":"new"},
                  {"role":"assistant","tool_calls":[{"id":"call"}]},
                  {"role":"tool","tool_call_id":"call","content":"result"}]
        body={"messages":messages,"tethys_reasoning_profile":"low","tethys_task_profile":"code"}
        first=apply_profiles(body,CONTROLS)
        second=apply_profiles(body,CONTROLS)
        self.assertEqual(first,second)
        self.assertEqual(first["messages"][:4],messages[:4])
        self.assertEqual(first["messages"][4]["role"],"developer")
        self.assertEqual(first["messages"][5:],messages[4:])
        self.assertEqual(len(messages),6)

    def test_no_selection_is_noop(self):
        body={"messages":[]}
        self.assertIs(apply_profiles(body,{}),body)

    def test_bad_mode_or_unconfigured_model_or_unsupported_provider(self):
        for value in ("bad",[],None):
            with self.assertRaises(ValueError):
                apply_profiles({"tethys_reasoning_profile":value},CONTROLS)
        with self.assertRaises(ValueError):
            apply_profiles({"tethys_reasoning_profile":"low"},{})
        with self.assertRaises(ValueError):
            apply_profiles({"tethys_reasoning_profile":"low"},CONTROLS,supported=False)
        with self.assertRaises(ValueError):
            apply_profiles({"tethys_reasoning_profile":"low","messages":[]},CONTROLS)

    def test_old_option_keys_are_preserved(self):
        self.assertEqual(list(CONTROLS["thinking"]["options"]),["instant","fast","medium","xhigh"])
        self.assertEqual(CONTROLS["thinking"]["default"],"medium")

    def test_router_patch_rejects_unpinned_source(self):
        with self.assertRaises(ValueError):
            transform(b"not upstream")
