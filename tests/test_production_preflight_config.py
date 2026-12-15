import importlib.util
import sqlite3
import unittest
from pathlib import Path

spec=importlib.util.spec_from_file_location("preflight",Path(__file__).resolve().parents[1]/"ops/production-preflight-70ef953.py")
preflight=importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)

class SQLiteConfig(unittest.TestCase):
    def test_numeric_affinity_and_json_values(self):
        with sqlite3.connect(":memory:") as db:
            db.execute("create table config(key text primary key,value JSON)")
            for key,raw in [("threshold","400"),("zero","0"),("float","1.5"),("bool","true"),("false","false"),("map",'{"a":1}'),("null","null"),("sqlnull",None)]:
                db.execute("insert into config values(?,?)",(key,raw))
            self.assertEqual(db.execute("select typeof(value) from config where key='threshold'").fetchone()[0],"integer")
            for key,expected in [("threshold",400),("zero",0),("float",1.5),("bool",True),("false",False),("map",{"a":1}),("null",None),("sqlnull",None),("missing",None)]:
                self.assertEqual(preflight.config(db,key),expected)
            self.assertEqual(preflight.config(db,"absent",123),123)
    def test_bad_value_redacted(self):
        with sqlite3.connect(":memory:") as db:
            db.execute("create table config(key text,value JSON)")
            db.execute("insert into config values('test','secret-invalid-json')")
            with self.assertRaisesRegex(RuntimeError,r"invalid SQLite config encoding for test \(str\)"):
                preflight.config(db,"test")
