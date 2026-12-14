import base64
import json
import threading
import unittest
import urllib.error
import urllib.request
from types import SimpleNamespace
from api import BoundedHTTPServer, MODEL, DIM, SharedWorker

TOKEN = "fixture-" + "x"*48
VECTOR = [1.0] + [0.0]*(DIM-1)


class FakeWorker:
    def __init__(self):
        self.calls = []
    def embed(self, texts):
        self.calls.append(texts)
        return [VECTOR[:] for _ in texts], 7*len(texts)


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.worker = FakeWorker()
        self.server = BoundedHTTPServer(("127.0.0.1", 0), self.worker, TOKEN)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:"+str(self.server.server_address[1])

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def call(self, path="/v1/embeddings", body=None, token=TOKEN, headers=None, status=200):
        h = {"Content-Type": "application/json"}
        if token is not None:
            h["Authorization"] = "Bearer "+token
        h.update(headers or {})
        req = urllib.request.Request(self.base+path,
            data=json.dumps(body).encode() if body is not None else None, headers=h)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                self.assertEqual(r.status,status)
                return json.load(r)
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code,status)
            return json.load(e)

    def test_float_batch_and_order(self):
        result = self.call(body={"model":MODEL,"input":["one","two"]})
        self.assertEqual([x["index"] for x in result["data"]],[0,1])
        self.assertEqual(result["data"][0]["embedding"],VECTOR)
        self.assertEqual(result["usage"]["total_tokens"],14)
        self.assertEqual(self.worker.calls,[["one","two"]])

    def test_base64_and_single(self):
        result = self.call(body={"model":MODEL,"input":"one","encoding_format":"base64"})
        self.assertEqual(len(base64.b64decode(result["data"][0]["embedding"])),DIM*4)

    def test_auth_and_no_mcp(self):
        self.call(body={"model":MODEL,"input":"one"},token=None,status=401)
        self.call(body={"model":MODEL,"input":"one"},token="wrong",status=401)
        self.call("/mcp",{"method":"tools/call"},status=404)
        self.call("/statusz",status=404)
        self.call("/v1/models",headers={"Origin":"http://bad.example"},status=403)
        self.call("/healthz",headers={"Host":"bad.example"},status=403)
        self.assertEqual(self.worker.calls,[])

    def test_docker_host_alias_requires_auth_and_exact_port(self):
        host = "host.docker.internal:" + str(self.server.server_address[1])
        self.call(body={"model": MODEL, "input": "a"}, headers={"Host": host})
        self.call(body={"model": MODEL, "input": "a"}, headers={"Host": host},
                  token=None, status=401)
        self.call("/healthz", headers={"Host": host, "Origin": "http://bad.example"}, status=403)
        self.call("/healthz", headers={"Host": "host.docker.internal:1"}, status=403)
        self.call("/healthz", headers={"Host": "host.docker.internal.evil.example"}, status=403)
        self.assertEqual(self.worker.calls, [["a"]])

    def test_bounds_and_format(self):
        for body,status in [
            ({"model":"other","input":"a"},404),
            ({"model":MODEL,"input":[]},400),
            ({"model":MODEL,"input":[1,2]},400),
            ({"model":MODEL,"input":["x"]*17},400),
            ({"model":MODEL,"input":"x"*16385},400),
            ({"model":MODEL,"input":"\ud800"},400),
            ({"model":MODEL,"input":"a","dimensions":768},400),
            ({"model":MODEL,"input":"a","prefix":"other"},400),
            ({"model":MODEL,"input":["x"*16000]*16},413),
        ]:
            self.call(body=body,status=status)
        self.assertEqual(self.worker.calls,[])

    def test_worker_failure_is_redacted(self):
        def fail(texts):
            raise RuntimeError("PRIVATE SENTINEL")
        self.worker.embed=fail
        result=self.call(body={"model":MODEL,"input":"one"},status=503)
        self.assertNotIn("PRIVATE SENTINEL",json.dumps(result))


class SharedWorkerTests(unittest.TestCase):
    def test_single_cached_native_instance_and_batching(self):
        class EF:
            _providers=["CUDAExecutionProvider","CPUExecutionProvider"]
            _session=SimpleNamespace(get_providers=lambda:["CUDAExecutionProvider"])
            _tokenizer=SimpleNamespace(encode_batch=lambda texts:[
                SimpleNamespace(attention_mask=[1,1,0]) for _ in texts])
            def __init__(self):self.calls=[]
            def _lazy_load(self):pass
            def __call__(self,input):
                self.calls.append(input)
                return [VECTOR[:] for _ in input]
        ef=EF()
        e=SimpleNamespace(EmbeddinggemmaONNX=EF,current_model_name=lambda:"embeddinggemma",
            get_embedding_function=lambda:ef,_EMBEDDINGGEMMA_PREFIX="prefix ")
        worker=SharedWorker(e)
        ef(input=["native"])
        vectors,tokens=worker.embed(["a","b","c"])
        self.assertIs(worker.ef,ef)
        self.assertEqual(ef.calls,[["native"],["a","b"],["c"]])
        self.assertEqual(len(vectors),3)
        self.assertEqual(tokens,6)
        ef._session=SimpleNamespace(get_providers=lambda:["CPUExecutionProvider"])
        with self.assertRaises(RuntimeError):worker.embed(["a"])


if __name__ == "__main__":
    unittest.main()
