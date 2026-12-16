"""Synthetic provider for native execute_code through the normal OWUI tool loop."""
import json
import re

PREFIX = "TETHYS_CODE_FIXTURE:"
ANSWER = "Tethys code fixture accepted."


def handle_code_fixture(payload, chunk):
    messages = payload.get("messages") or []
    markers = [m["content"] for m in messages if isinstance(m, dict)
               and m.get("role") == "user" and isinstance(m.get("content"), str)
               and m["content"].startswith(PREFIX)]
    if not markers:
        return False
    marker = markers[-1]
    _, mode, nonce = marker.split(":", 2)
    call_id = "tethys-code-" + nonce
    tools = {t.get("function", {}).get("name") for t in payload.get("tools", [])}
    results = [str(m.get("content", "")) for m in messages if m.get("role") == "tool"
               and m.get("tool_call_id") == call_id]
    answer = ""
    if mode == "disabled":
        answer = ANSWER if "execute_code" not in tools else "Code fixture unexpectedly enabled."
    elif results:
        body = " ".join(results)
        expected = {"seed": "CODE_SEED_PRIVATE", "persist": "CODE_PERSIST_42",
                    "isolated": "CODE_ISOLATED_True", "error": "CODE_FIXTURE_ERROR",
                    "disconnect": "CODE_DISCONNECTED", "file": "CODE_FILE_READY",
                    "deny_file": "Input or output file request rejected"}[mode]
        status = "error" if mode in ("error", "deny_file") else "success"
        ok = expected in body and bool(re.search(r'["\']status["\']\s*:\s*["\']' + status + r'["\']', body))
        answer = ANSWER if ok else "Code fixture mismatch."
        if mode == "file" and ok:
            match = re.search(r'/api/v1/files/[A-Za-z0-9-]+/content\?attachment=true', body)
            answer = ANSWER + " [report.csv](" + match.group() + ")" if match else "Code fixture artifact missing."
    elif "execute_code" not in tools:
        answer = "Code fixture tool unavailable."
    else:
        code = {
            "seed": "x=42; print('CODE_SEED_PRIVATE')",
            "persist": "print('CODE_PERSIST_'+str(x))",
            "isolated": "print('CODE_ISOLATED_'+str('x' not in globals()))",
            "error": "raise ValueError('CODE_FIXTURE_ERROR')",
            "disconnect": "import time; time.sleep(3); print('CODE_DISCONNECTED')",
            "file": "from pathlib import Path; import glob; Path('report.csv').write_bytes(Path(glob.glob('input-*.csv')[0]).read_bytes()); print('CODE_FILE_READY')",
            "deny_file": "print('SHOULD_NOT_RUN')",
        }[mode]
        args = {"code": code}
        if mode in ("file", "deny_file"):
            args["file_ids"] = [nonce]
        if mode == "file":
            args["export_files"] = ["report.csv"]
        chunk(choices=[{"index": 0, "delta": {"tool_calls": [{"index": 0, "id": call_id,
            "type": "function", "function": {"name": "execute_code", "arguments": json.dumps(args)}}]},
            "finish_reason": None}])
        chunk(choices=[{"index": 0, "delta": {}, "finish_reason": "tool_calls"}])
        return True
    chunk(choices=[{"index": 0, "delta": {"content": answer}, "finish_reason": None}])
    chunk(choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}])
    return True
