import ast
import json
from pathlib import Path
import runpy
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import patch_tool_json_controls as patch

scope={}
exec(patch.HELPER,scope)
escape=scope['_dispatch_escape_literal_controls']


class LiteralControlTests(unittest.TestCase):
    def test_exact_command_preserved(self):
        for command in ("cat <<'EOF'\nfirst\tline\r\nEOF\n", 'line1\nline2', '\r\t\n', 'x\\y\n'):
            # Preserve genuine escapes and only undo the JSON encoding of controls.
            raw=json.dumps({'command':command})
            broken=raw.replace(r'\n','\n').replace(r'\r','\r').replace(r'\t','\t')
            repaired=escape(broken)
            self.assertEqual(json.loads(repaired),{'command':command})
    def test_valid_json_unchanged(self):
        for raw in ('{"command":"a\\n"}','{\n "command":"x"\n}', '{"command":"literal \\\\n"}'):
            self.assertEqual(escape(raw),raw)
    def test_forbidden_control_or_ambiguous_escape(self):
        for raw in ('{"command":"a\x00b"}','{"command":"a\x01b"}','{"command":"a\\\nb"}','{"command":"a\n'):
            self.assertEqual(escape(raw),raw)
            with self.assertRaises(json.JSONDecodeError):
                json.loads(raw)
    def test_no_guessing_quotes_or_values(self):
        for raw in ('{"command":"a\n"oops"}','{"command":','{"command":"a\n"}{}'):
            with self.assertRaises(json.JSONDecodeError):
                json.loads(escape(raw))
    def test_source_patch_idempotent(self):
        old=patch.ANCHOR+'    return text\n\ndef sample():\n    if True:\n        if True:\n            if True:\n                if True:\n'+patch.OLD_REPAIR
        # exact anchor compile requires a valid source; use matching indentation.
        updated=patch.patch_search(old)
        self.assertEqual(patch.patch_search(updated),updated)
        with self.assertRaises(ValueError):
            patch.patch_search(old.replace(patch.OLD_REPAIR,'                    pass\n'))
    def test_helper_prompt(self):
        base='CALL_FORMAT=(\n'+patch.OLD_PROMPT+')\n'
        fixed=patch.patch_helper(base)
        self.assertEqual(patch.patch_helper(fixed),fixed)


class UpgradeBundleTests(unittest.TestCase):
    def test_checked_out_helper_matches_bundle(self):
        installer = runpy.run_path(str(ROOT / 'ops/hotfix-tool-json-dispatcher.py'))
        source = (ROOT / 'tool_discovery/tethys.py').read_text()
        self.assertEqual(installer['digest'](source), installer['BUNDLE']['helper_base'])
        updated = installer['upgrade_helper'](source)
        self.assertEqual(installer['digest'](updated), installer['BUNDLE']['helper_target'])
        self.assertEqual(installer['upgrade_helper'](updated), updated)
        self.assertIn('elif call.get("name")=="call_tool":', updated)

if __name__ == '__main__':
    unittest.main()
