import importlib.util
from pathlib import Path
import unittest

spec=importlib.util.spec_from_file_location("resilience_hotfix",Path(__file__).resolve().parents[1]/"ops/hotfix-search-failure-resilience.py")
mod=importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

class PlanTests(unittest.TestCase):
    def test_exact_or_format_equivalent(self):
        self.assertEqual(mod.plan("x = 1\n","x=1","x=2"),"x=2")
        self.assertEqual(mod.plan("x = 2\n","x=1","x=2"),"x = 2\n")
    def test_drift_fails_closed(self):
        with self.assertRaises(RuntimeError):
            mod.plan("x=3","x=1","x=2")
