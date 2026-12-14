"""Version-pinned launcher; does not change MemPalace files or settings."""
import hashlib
import importlib.metadata
import os
import sys
import threading
from pathlib import Path
from api import BoundedHTTPServer, SharedWorker

EXPECTED = {
    "mempalace/embedding.py": "4d4d7298f9b075b2126e5d8a2613ed8c99c22874",
    "mempalace/mcp_server.py": "d34d286c2a250c126ae13a263cb19bafd0903c52",
}


def source_identity():
    dist = importlib.metadata.distribution("mempalace")
    result = {"version": dist.version, "blobs": {}}
    for path in EXPECTED:
        data = Path(dist.locate_file(path)).read_bytes()
        result["blobs"][path] = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
    return result


def main():
    identity = source_identity()
    if sys.argv[1:] == ["--check"]:
        import json
        print(json.dumps(identity))
        return
    if identity["version"] != "3.9.0" or identity["blobs"] != EXPECTED:
        raise SystemExit("Installed MemPalace source differs; review before launch")
    from mempalace import embedding
    worker = SharedWorker(embedding)
    # Token file read locally, not argv, stdout or public repository.
    token = Path(os.environ["TETHYS_EMBEDDINGS_TOKEN_FILE"]).read_text().strip()
    port = int(os.environ.get("TETHYS_EMBEDDINGS_PORT", "8767"))
    if not 1024 <= port <= 65535:
        raise SystemExit("Invalid embedding listener port")
    httpd = BoundedHTTPServer(("127.0.0.1", port), worker, token)
    thread = threading.Thread(target=httpd.serve_forever, name="tethys-embeddings", daemon=True)
    thread.start()
    try:
        from mempalace import mcp_server
        # Existing MCP arguments and systemd environment are passed unchanged.
        mcp_server.main()
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)

if __name__ == "__main__":
    main()
