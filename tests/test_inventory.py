import json,sqlite3,unittest
from ops.inventory import inventory,endpoint
class InventoryTests(unittest.TestCase):
    def test_no_secret_content(self):
        db=sqlite3.connect(":memory:")
        db.executescript('CREATE TABLE config(key TEXT,value TEXT);CREATE TABLE model(id,name,base_model_id,is_active,params,meta);CREATE TABLE "user"(role);')
        db.execute('INSERT INTO model VALUES(?,?,?,?,?,?)',("yuki","Yuki",None,1,json.dumps({"system":"SECRET_PROMPT","reasoning_effort":"low"}),json.dumps({"toolIds":["search"],"knowledge":[{"id":"SECRET_KNOWLEDGE"}]})))
        db.execute("INSERT INTO config VALUES(?,?)",("tool_server.connections",json.dumps([{"url":"https://user:SECRET_PASSWORD@localhost:8766/mcp?token=SECRET_TOKEN","key":"SECRET_KEY","info":{"id":"search"},"config":{"enable":True}}])))
        report=inventory(db)
        self.assertEqual(report["models"][0]["tool_ids"],["search"])
        self.assertEqual(report["connections"][0]["endpoint"],{"scheme":"https","host":"localhost","port":8766})
        self.assertNotIn("SECRET_",json.dumps(report))
    def test_url(self):
        self.assertIsNone(endpoint("file:///private"))
        self.assertIsNone(endpoint("http://x:bad"))
