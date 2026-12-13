import unittest
from patch_transport import patch_model
class TransportPatchTests(unittest.TestCase):
    def test_scoped_model_patch_keeps_other_methods(self):
        s="""class Chat:
    async def update_chat_by_id(
        self,
        *,
        touch: bool = True,
    ):
                    updated['history'] = self.merge_history(stored.get('history'), chat['history'])

    async def analytics_method(self):
        return "analytics sentinel"
"""
        result=patch_model(s)
        compile(result,"fixture","exec")
        self.assertIn('return "analytics sentinel"',result)
        self.assertIn("preserve_assistants: bool = False",result)
        self.assertIn("preserve_canonical_assistants(",result)
    def test_wrong_anchor_fails(self):
        with self.assertRaises(ValueError):
            patch_model("async def update_chat_by_id(): pass\n")
