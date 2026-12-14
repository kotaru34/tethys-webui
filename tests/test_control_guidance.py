import copy
import json
import unittest
from pathlib import Path
from model_controls.guidance import (
    ANCHOR, MARKER, advance, active_event_retained, project_messages,
    resolve_selection, summary_epoch, reported_tokens,
)

CONTROLS = json.loads((Path(__file__).resolve().parents[1] / "model_controls.example.json").read_text())["model_controls"]

def pick(thinking="medium", task="standard", controls=CONTROLS):
    return resolve_selection(controls, {"thinking": thinking, "task_mode": task}, {})

def msg(role, content, anchor=None):
    return {"role": role, "content": content, **({ANCHOR: anchor} if anchor else {})}

class GuidanceTest(unittest.TestCase):
    def test_exact_append_and_switch_no_rewrite(self):
        epoch = summary_epoch(None)
        first = advance(pick("fast","code"), None, None, epoch, 0, False)
        initial = [msg("system","base"),msg("user","one","u1")]
        wire1 = project_messages(initial,{}, "u1", first["event"])
        history = {"u1":first["event"]}
        second_raw = initial + [msg("assistant","answer"),msg("user","two","u2")]
        second = advance(pick("fast","code"), first, None, epoch, 1200, True)
        self.assertIsNone(second["event"])
        wire2 = project_messages(second_raw,history,"u2",second["event"])
        self.assertEqual(wire2[:len(wire1)],wire1)
        third_raw = second_raw + [msg("assistant","answer 2"),msg("user","three","u3")]
        third = advance(pick("xhigh","research"),second,None,epoch,3000,True)
        wire3 = project_messages(third_raw,history,"u3",third["event"])
        self.assertEqual(wire3[:len(wire2)],wire2)
        self.assertEqual(sum(m["role"]=="developer" for m in wire3),2)
        self.assertIn("supersedes",third["event"])
        self.assertEqual(initial[1][ANCHOR],"u1")

    def test_tool_images_and_repeated_dispatch(self):
        state=advance(pick(),None,None,summary_epoch(None),0,False)
        messages=[msg("user","question","u1")]
        a=project_messages(messages,{},"u1",state["event"])
        messages.extend([{"role":"assistant","tool_calls":[{"id":"c"}]},
                         {"role":"tool","tool_call_id":"c","content":"result"},
                         msg("user","image from tool")])
        original=copy.deepcopy(messages)
        b=project_messages(messages,{},"u1",state["event"])
        self.assertEqual(a,b[:len(a)])
        self.assertEqual(messages,original)
        self.assertEqual(b[-1]["role"],"user")
        self.assertEqual(project_messages(messages,{},"u1",state["event"]),b)
        self.assertEqual(advance(pick("fast"),None,state,summary_epoch(None),100000,False),state)

    def test_compaction_reassert_and_then_no_repeat(self):
        a=advance(pick(),None,None,summary_epoch(None),0,False)
        b=advance(pick(),a,None,summary_epoch(None),1000,True)
        self.assertIsNone(b["event"])
        c=advance(pick(),a,b,summary_epoch("new summary"),1000,False)
        self.assertEqual(c["event"],a["event"])
        self.assertEqual(advance(pick(),a,c,summary_epoch("new summary"),1000,False),c)
        d=advance(pick(),c,None,summary_epoch("new summary"),2000,True)
        self.assertIsNone(d["event"])
        self.assertFalse(active_event_retained([msg("user","new","u2")],{"u1":a["event"]}))

    def test_refresh_interval_and_config_edit(self):
        controls=copy.deepcopy(CONTROLS)
        controls["thinking"]["refresh_after_tokens"]=1000
        selection=pick(controls=controls)
        epoch=summary_epoch(None)
        a=advance(selection,None,None,epoch,100,False)
        self.assertIsNone(advance(selection,a,None,epoch,1099,True)["event"])
        self.assertIsNotNone(advance(selection,a,None,epoch,1100,True)["event"])
        controls["thinking"]["options"]["medium"]["developer_hint"]="edited"
        b=advance(pick(controls=controls),a,None,epoch,200,True)
        self.assertIn("edited",b["event"])
        self.assertNotIn("edited",a["event"])

    def test_reset_and_branch(self):
        epoch=summary_epoch(None)
        a=advance(pick("fast","code"),None,None,epoch,0,False)
        b=advance(pick("instant","standard"),a,None,epoch,800,True)
        self.assertIn("No additional guidance",b["event"])
        off=resolve_selection({}, {}, {})
        c=advance(off,b,None,epoch,900,True)
        self.assertIn("reset",c["event"])
        self.assertIsNone(advance(off,None,None,epoch,0,False))
        # Replay only the canonical ancestry supplied by the caller.
        self.assertEqual(project_messages([msg("user","sibling","u9")],{"u1":a["event"]}),
                         [{"role":"user","content":"sibling"}])

    def test_missing_duplicate_anchor_fail_and_usage(self):
        with self.assertRaises(ValueError):
            project_messages([msg("user","other","u2")],{},"u1","hint")
        with self.assertRaises(ValueError):
            project_messages([msg("user","one","u1"),msg("user","again","u1")],{},"u1","hint")
        self.assertEqual(reported_tokens({"usage":{"prompt_tokens":100,"completion_tokens":12}}),112)
        self.assertIsNone(reported_tokens({"usage":{"prompt_tokens":100}}))

    def test_example_all_24_combinations_and_prefix_neutral_effort(self):
        for mode, option in CONTROLS["thinking"]["options"].items():
            self.assertEqual(option["params"]["reasoning_effort"],"none" if mode=="instant" else "medium")
            for task in CONTROLS["task_mode"]["options"]:
                event=advance(pick(mode,task),None,None,summary_epoch(None),0,False)["event"]
                self.assertIn(MARKER,event)
                self.assertIn("task_mode:",event)
