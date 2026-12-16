"""Compose server interpreter after existing Community/model-control overlays."""
import argparse
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def once(text, old, new):
    if text.count(old) != 1:
        raise ValueError("Unexpected interpreter overlay anchor: " + old[:100])
    return text.replace(old, new, 1)


def native(text):
    start = text.index("async def execute_code(")
    end = text.index("\nasync def run_program(", start)
    body = text[start:end]
    body = once(body, "    code: str,\n", "    code: str,\n    file_ids: Optional[list[str]] = None,\n    export_files: Optional[list[str]] = None,\n")
    body = once(body, "    __metadata__: dict = None,\n", "    __metadata__: dict = None,\n    __files__: list[dict] = None,\n")
    body = once(body, "    :param code: The Python code to execute\n", "    :param code: The Python code to execute\n    :param file_ids: Optional attached file IDs to import into the server workspace\n    :param export_files: Optional simple filenames in /workspace to return as downloads\n")
    body = once(body, "        if CODE_INTERPRETER_BLOCKED_MODULES:",
        "        from open_webui.utils.tethys_code_adapter import enabled, execute_for_chat\n"
        "        if CODE_INTERPRETER_BLOCKED_MODULES and not enabled():")
    body = once(body, "        if engine == 'pyodide':",
        "        execution_status = 'success'\n"
        "        if enabled():\n"
        "            output = await execute_for_chat(code, (__user__ or {}).get('id'), __chat_id__,\n"
        "                request=__request__, attached=__files__, file_ids=file_ids, export_files=export_files)\n"
        "            execution_status = output['status']\n"
        "            stdout, stderr, result = (output[k] for k in ('stdout', 'stderr', 'result'))\n"
        "        elif file_ids or export_files:\n"
        "            return JSONCodec.dumps({'status': 'error', 'stderr': 'File transfer requires Tethys server interpreter', 'stdout': '', 'result': ''})\n"
        "        elif engine == 'pyodide':")
    body = once(body, "            'status': 'success',", "            'status': execution_status,")
    return text[:start] + body + text[end:]


def legacy(text):
    text = once(text, "from open_webui.utils.code_interpreter import execute_code_jupyter",
        "from open_webui.utils.code_interpreter import execute_code_jupyter\n"
        "from open_webui.utils.tethys_code_adapter import enabled as tethys_code_enabled, execute_for_chat, PROMPT as TETHYS_CODE_PROMPT")
    text = once(text, "                if engine != 'jupyter':\n                    prompt += CODE_INTERPRETER_PYODIDE_PROMPT",
        "                if tethys_code_enabled():\n                    prompt += '\\n' + TETHYS_CODE_PROMPT\n"
        "                elif engine != 'jupyter':\n                    prompt += CODE_INTERPRETER_PYODIDE_PROMPT")
    text = once(text, "                if engine != 'jupyter':\n                    form_data['messages'] = add_or_update_system_message(",
        "                if tethys_code_enabled():\n"
        "                    form_data['messages'] = add_or_update_system_message(\n"
        "                        TETHYS_CODE_PROMPT, form_data['messages'], append=True,\n"
        "                    )\n"
        "                elif engine != 'jupyter':\n                    form_data['messages'] = add_or_update_system_message(")
    text = once(text, "                                if CODE_INTERPRETER_BLOCKED_MODULES:",
        "                                if CODE_INTERPRETER_BLOCKED_MODULES and not tethys_code_enabled():")
    text = once(text, "                                if ci_engine == 'pyodide':",
        "                                if tethys_code_enabled():\n"
        "                                    ci_output = await execute_for_chat(code, user.id, metadata.get('chat_id'))\n"
        "                                elif ci_engine == 'pyodide':")
    return text


def patch(checkout):
    base = checkout / "backend/open_webui"
    targets = {
        base / "tools/builtin.py": native,
        base / "utils/middleware.py": legacy,
    }
    output = {path: fn(path.read_text()) for path, fn in targets.items()}
    for name, source in (
        ("tethys_code_client.py", "tethys_code_client.py"),
        ("tethys_code_protocol.py", "tethys_code_protocol.py"),
        ("tethys_code_adapter.py", "owui_adapter.py"),
    ):
        target = base / "utils" / name
        if target.exists():
            raise ValueError("Unexpected existing interpreter module: " + str(target))
        output[target] = (ROOT / "code_interpreter" / source).read_text()
    for path, source in output.items():
        ast.parse(source, filename=str(path))
    for path, source in output.items():
        path.write_text(source)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("checkout", type=Path)
    patch(p.parse_args().checkout)
