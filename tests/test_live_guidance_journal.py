import importlib.util
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location("probe",Path(__file__).resolve().parents[1]/"ops/live-guidance-acceptance.py")
probe=importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

class JournalMetrics(unittest.TestCase):
    def row(self,message):
        return {"MESSAGE":message,"__REALTIME_TIMESTAMP":"1797288141861000"}
    def test_checkpoint_tool(self):
        m=probe.parse_journal_done(self.row("2026-12-14 22:42:15.839  INFO  req#505 done | openai-chat | tool calls 1 | prompt 7,704 | output 120 | cache 6,346 (82.4%, checkpoint) | TTFT 2.4s | total 3.9s"))
        self.assertEqual((m["request_id"],m["prompt_tokens"],m["prefix_cache_hit_tokens"],m["uncached_prompt_tokens"],m["tool_call_count"],m["prefix_reuse_path"]),(505,7704,6346,1358,1,"checkpoint"))
        self.assertNotIn("computed_prefill_tokens",m)
    def test_cancelled(self):
        m=probe.parse_journal_done(self.row("2026-12-14 22:38:19.954  INFO  req#502 done | openai-chat | cancelled | prompt 23,030 | output 0 | cache 0 (0.0%) | TTFT 16.4 ms"))
        self.assertEqual((m["completion_tokens"],m["uncached_prompt_tokens"],m["prefix_reuse_path"]),(0,23030,None))
    def test_ignore_unrelated(self):
        self.assertIsNone(probe.parse_journal_done(self.row("server started")))
        self.assertIsNone(probe.parse_journal_done(self.row("req#1 done | openai-chat | stop token | prompt 1 | output 1 | cache 2 (200.0%, checkpoint)")))
