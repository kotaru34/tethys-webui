"""Test the pure shape predicate without importing the full OWUI runtime."""
import ast,unittest
from pathlib import Path
src=Path(__file__).resolve().parents[1]/"community/http_policy.py"
module=ast.parse(src.read_text())
fn=next(n for n in module.body if isinstance(n,ast.FunctionDef) and n.name=="valid_browser_shape")
ns={}
exec(compile(ast.Module(body=[fn],type_ignores=[]),str(src),"exec"),ns)
valid=ns["valid_browser_shape"]

class BrowserShapeTests(unittest.TestCase):
    def test_shapes(self):
        base={"model":"yuki","session_id":"fixture-session","parent_id":None,"id":"fixture-message"}
        self.assertTrue(valid(base))
        self.assertTrue(valid({**base,"chat_id":"saved-chat","parent_id":"previous"}))
        self.assertTrue(valid({**base,"message_ids":[{"model_id":"yuki","message_id":"fixture-message"}]}))
        for change in ({"session_id":None},{"chat_id":"channel:fixture"},{"chat_id":"local:fixture"},
                       {"id":None},{"message_ids":[{"model_id":"other","message_id":"m"}]},
                       {"message_ids":[]},{"model":"agent:fixture"},{"automation_id":"fixture"},
                       {"machine_id":"fixture"}):
            self.assertFalse(valid({**base,**change}),change)
        self.assertFalse(valid({"model":"yuki","stream":True}))
