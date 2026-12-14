"""Embedding-only HTTP interface to MemPalace's existing cached ONNX worker.

No palace, database, tool dispatch, or file access in the HTTP handler.
This initial adapter listens on loopback only. A separately authenticated
transport is needed for remote clients.
"""
import base64
import functools
import hmac
import json
import math
import os
import socket
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODEL = "embeddinggemma-300m-384"
DIM = 384
MAX_BODY = 128 * 1024
MAX_BATCH = 16
MAX_TEXT = 16384
# Bound GPU memory independently of the native mining batch size.
API_SUB_BATCH = 2


class Rejected(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def parse_request(body):
    if not isinstance(body, dict):
        raise Rejected(400, "JSON object required")
    if body.get("model") != MODEL:
        raise Rejected(404, "Unknown embedding model")
    if set(body) - {"model", "input", "encoding_format", "dimensions", "user"}:
        raise Rejected(400, "Unsupported parameter")
    if body.get("dimensions", DIM) != DIM:
        raise Rejected(400, "Only 384 dimensions are supported")
    encoding = body.get("encoding_format", "float")
    if encoding not in ("float", "base64"):
        raise Rejected(400, "Unsupported encoding format")
    texts = body.get("input")
    if isinstance(texts, str):
        texts = [texts]
    if not isinstance(texts, list) or not 1 <= len(texts) <= MAX_BATCH:
        raise Rejected(400, "Input must contain 1–16 strings")
    if any(not isinstance(s, str) or not s.strip() or len(s) > MAX_TEXT for s in texts):
        raise Rejected(400, "Invalid input string")
    # JSON escape sequences may encode invalid UTF-8 surrogate code points.
    try:
        if sum(len(s.encode("utf-8")) for s in texts) > MAX_BODY:
            raise Rejected(413, "Input too large")
    except UnicodeError:
        raise Rejected(400, "Invalid Unicode") from None
    return texts, encoding


def encode_response(vectors, count, encoding, tokens):
    if len(vectors) != count:
        raise RuntimeError("Embedding count mismatch")
    data = []
    for i, vector in enumerate(vectors):
        if len(vector) != DIM or any(not math.isfinite(x) for x in vector):
            raise RuntimeError("Invalid vector")
        if not math.isclose(math.sqrt(sum(x*x for x in vector)), 1.0, abs_tol=0.005):
            raise RuntimeError("Invalid vector norm")
        row = list(vector) if encoding == "float" else base64.b64encode(
            struct.pack("<" + "f"*DIM, *vector)).decode("ascii")
        data.append({"object": "embedding", "index": i, "embedding": row})
    return {"object": "list", "model": MODEL, "data": data,
            "usage": {"prompt_tokens": tokens, "total_tokens": tokens}}


class SharedWorker:
    def __init__(self, embedding):
        if embedding.current_model_name() != "embeddinggemma":
            raise RuntimeError("Native embedding model must remain embeddinggemma")
        self.embedding = embedding
        self.lock = threading.RLock()
        cls = embedding.EmbeddinggemmaONNX
        self.ef = embedding.get_embedding_function()
        if type(self.ef) is not cls or not self.ef._providers or self.ef._providers[0] != "CUDAExecutionProvider":
            raise RuntimeError("Native CUDA EmbeddingGemma required")
        original = cls.__call__
        if getattr(original, "_tethys_serialized", False):
            raise RuntimeError("Worker already wrapped")

        # Keep the native factory, cache key, class identity and vector space.
        # Serialize actual native and HTTP inference to avoid overlapping ORT
        # allocations on 4 GB cards. Do not change native batching or output.
        @functools.wraps(original)
        def serialized(instance, *args, **kwargs):
            with self.lock:
                return original(instance, *args, **kwargs)
        serialized._tethys_serialized = True
        cls.__call__ = serialized

    def embed(self, texts):
        # Bound wait time for HTTP traffic; no unbounded native-call queue.
        if not self.lock.acquire(timeout=5):
            raise Rejected(503, "Embedding worker busy")
        try:
            if self.embedding.current_model_name() != "embeddinggemma" or self.embedding.get_embedding_function() is not self.ef:
                raise RuntimeError("Native embedding configuration changed")
            self.ef._lazy_load()
            if "CUDAExecutionProvider" not in self.ef._session.get_providers():
                raise RuntimeError("CUDA session unavailable")
            vectors, tokens = [], 0
            for i in range(0, len(texts), API_SUB_BATCH):
                chunk = texts[i:i+API_SUB_BATCH]
                vectors.extend(self.ef(input=chunk))
                # Report actual nonpadding tokens after native prefix/truncation.
                encodings = self.ef._tokenizer.encode_batch([
                    self.embedding._EMBEDDINGGEMMA_PREFIX + s for s in chunk
                ])
                tokens += sum(sum(row.attention_mask) for row in encodings)
            return vectors, tokens
        finally:
            self.lock.release()


class BoundedHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 8

    def __init__(self, address, worker, token):
        if address[0] != "127.0.0.1":
            raise ValueError("Initial listener must be IPv4 loopback")
        if len(token) < 32 or not token.isascii() or any(c.isspace() for c in token):
            raise ValueError("A dedicated random bearer token is required")
        self.worker, self.token = worker, token
        self.slots = threading.BoundedSemaphore(4)
        super().__init__(address, Handler)

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(10)
        return sock, addr

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            # Reject overload before allocating another HTTP worker thread.
            try:
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def handle_error(self, request, address):
        # No request bodies, authorization values, paths or stack traces in logs.
        pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "TethysEmbeddings"
    sys_version = ""

    def log_message(self, *_):
        pass

    def reply(self, status, payload):
        encoded = json.dumps(payload, allow_nan=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(encoded)
        self.close_connection = True

    def error(self, status, message):
        self.reply(status, {"error": {"message": message,
            "type": "server_error" if status >= 500 else "invalid_request_error"}})

    def authorize(self):
        if self.headers.get("Origin"):
            raise Rejected(403, "Browser origins are not accepted")
        host = self.headers.get_all("Host") or []
        port = self.server.server_address[1]
        # A local SSH forward on the Docker bridge preserves the HTTP Host.
        # Only the exact Docker host alias and this listener's port are allowed;
        # the listener remains loopback-only, and auth/Origin checks still apply.
        allowed_hosts = ("127.0.0.1", "localhost", f"127.0.0.1:{port}",
                         f"localhost:{port}", f"host.docker.internal:{port}")
        if len(host) != 1 or host[0] not in allowed_hosts:
            raise Rejected(403, "Invalid host")
        auth = self.headers.get_all("Authorization") or []
        if len(auth) != 1 or not hmac.compare_digest(
            auth[0].encode("utf-8"), ("Bearer " + self.server.token).encode("ascii")
        ):
            raise Rejected(401, "Unauthorized")

    def do_GET(self):
        try:
            self.authorize()
            if self.path == "/healthz":
                # Liveness only, not a GPU readiness claim.
                self.reply(200, {"status": "alive"})
            elif self.path == "/v1/models":
                self.reply(200, {"object": "list", "data": [
                    {"object": "model", "id": MODEL, "owned_by": "tethys"}]})
            else:
                raise Rejected(404, "Not found")
        except Rejected as e:
            self.error(e.status, str(e))

    def do_POST(self):
        try:
            self.authorize()
            if self.path != "/v1/embeddings":
                raise Rejected(404, "Not found")
            if self.headers.get("Transfer-Encoding") or self.headers.get("Content-Encoding"):
                raise Rejected(400, "Unsupported body encoding")
            lengths = self.headers.get_all("Content-Length") or []
            if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
                raise Rejected(411, "Content-Length required")
            if len(lengths[0]) > 8:
                raise Rejected(413, "Body too large")
            n = int(lengths[0])
            if not 0 < n <= MAX_BODY:
                raise Rejected(413, "Body too large")
            if self.headers.get_content_type() != "application/json":
                raise Rejected(415, "JSON required")
            try:
                raw = self.rfile.read(n)
                if len(raw) != n:
                    raise Rejected(400, "Incomplete body")
                body = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeError, RecursionError):
                raise Rejected(400, "Invalid JSON") from None
            texts, encoding = parse_request(body)
            vectors, tokens = self.server.worker.embed(texts)
            self.reply(200, encode_response(vectors, len(texts), encoding, tokens))
        except Rejected as e:
            self.error(e.status, str(e))
        except (socket.timeout, OSError):
            self.close_connection = True
        except Exception:
            self.error(503, "Embedding inference unavailable")
