"""Inside one isolated container; stdin/stdout are an internal JSONL protocol."""
import ast
import contextlib
import io
import json
import os
import sys
import traceback
import stat
import tempfile
from tethys_code_protocol import MAX_FILE_BYTES, MAX_WIRE_BYTES, names, pack, unpack

LIMIT = 128 * 1024
MAX_LINE = MAX_WIRE_BYTES


class Capped(io.TextIOBase):
    def __init__(self):
        self.parts = []
        self.remaining = LIMIT
        self.truncated = False

    def write(self, text):
        if not isinstance(text, str):
            raise TypeError("expected text")
        data = text.encode("utf-8", errors="replace")
        prefix = data[:self.remaining]
        self.parts.append(prefix.decode("utf-8", errors="ignore")) if prefix else None
        self.remaining -= len(prefix)
        self.truncated |= len(data) > len(prefix)
        return len(text)

    def value(self):
        return "".join(self.parts) + ("\n[output truncated]" if self.truncated else "")


def run(code, scope):
    out, err, result = Capped(), Capped(), Capped()
    status = "success"
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            tree = ast.parse(code, mode="exec")
            if tree.body and isinstance(tree.body[-1], ast.Expr):
                last = tree.body.pop()
                exec(compile(tree, "<sandbox>", "exec"), scope)
                value = eval(compile(ast.Expression(last.value), "<sandbox>", "eval"), scope)
                if value is not None:
                    result.write(repr(value))
            else:
                exec(compile(tree, "<sandbox>", "exec"), scope)
    except BaseException:
        status = "error"
        err.write(traceback.format_exc(limit=12))
    return dict(status=status, stdout=out.value(), stderr=err.value(), result=result.value())


def import_files(items):
    for name, raw in unpack(items):
        with tempfile.NamedTemporaryFile(dir="/workspace", delete=False) as f:
            temp = f.name
            try:
                f.write(raw)
                f.flush()
                os.replace(temp, "/workspace/" + name)
            finally:
                if os.path.exists(temp):
                    os.unlink(temp)


def export_files(exports):
    total = 0
    files = []
    for name in names(exports):
        fd = os.open("/workspace/" + name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise ValueError("Artifact must be a regular file")
            raw = f.read(MAX_FILE_BYTES - total + 1)
        total += len(raw)
        if total > MAX_FILE_BYTES:
            raise ValueError("Artifact transfer limit exceeded")
        files.append(pack(name, raw))
    return files


def main():
    wire = os.fdopen(os.dup(1), "wb", buffering=0)
    # Native extension/subprocess stdout must not accidentally break framing.
    with open(os.devnull, "wb") as null:
        os.dup2(null.fileno(), 1)
        os.dup2(null.fileno(), 2)
    scope = {"__name__": "__main__"}
    os.chdir("/workspace")
    while True:
        line = sys.stdin.buffer.readline(MAX_LINE + 1)
        if not line or len(line) > MAX_LINE:
            break
        request = json.loads(line)
        try:
            import_files(request.get("files", []))
            response = run(request["code"], scope)
            if response["status"] == "success":
                response["artifacts"] = export_files(request.get("exports", []))
        except Exception:
            response = dict(status="error", stdout="", stderr="Workspace file transfer failed", result="")
        response.update(version=1, request_id=request["request_id"])
        wire.write(json.dumps(response, ensure_ascii=True).encode("ascii") + b"\n")


if __name__ == "__main__":
    main()
