"""OWUI adapter. Only a saved chat owned by the authenticated caller is eligible."""
import asyncio
import io
import os
import re
from pathlib import Path

from open_webui.utils.tethys_code_client import Settings, execute, failure
from open_webui.utils.tethys_code_protocol import MAX_FILES, MAX_FILE_BYTES, names, pack, unpack

PROMPT = (
    "Python executes on an isolated server in /workspace, not in the browser. "
    "Variables and workspace files persist for this saved chat until idle expiry or reset. "
    "Network access and host files are unavailable. "
    "For native execute_code, pass explicit attached file IDs and output filenames; "
    "each import is named input-<file ID>-<sanitized original name>. "
    "Files are transferred up to 2 MiB total in each direction per call. "
    "Inspect execution status; present the returned download links exactly as provided."
)
# Do not create browser-executable content or arbitrary executable downloads.
EXPORT_TYPES = frozenset((".txt", ".csv", ".tsv", ".json", ".png", ".jpg", ".jpeg",
                          ".pdf", ".xlsx", ".docx", ".pptx", ".zip", ".md"))


def enabled():
    return os.environ.get("TETHYS_CODE_INTERPRETER_ENABLED") == "1"


def workspace_name(file_id, filename):
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", filename or "file")[:72]
    if not re.fullmatch(r"[A-Za-z0-9-]{1,48}", file_id):
        raise ValueError("Invalid attachment ID")
    return "input-" + file_id + "-" + safe


def read_bounded(storage, path, limit):
    resolved = Path(storage.get_file(path))
    with resolved.open("rb") as f:
        return f.read(limit + 1)


async def load_inputs(user, attached, file_ids):
    from open_webui.models.files import Files
    from open_webui.storage.provider import Storage
    from open_webui.utils.access_control.files import has_access_to_file

    if not isinstance(file_ids, list) or len(file_ids) > MAX_FILES or any(
            not isinstance(i, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,48}", i) for i in file_ids):
        raise ValueError("Invalid input file list")
    if len(set(file_ids)) != len(file_ids):
        raise ValueError("Duplicate input file IDs")
    allowed = {item.get("id") for item in (attached or []) if isinstance(item, dict)
               and item.get("type", "file") == "file" and isinstance(item.get("id"), str)}
    result, total = [], 0
    for fid in file_ids:
        if fid not in allowed:
            raise ValueError("Input file not attached")
        file = await Files.get_file_by_id(fid)
        if not file or not file.path or not (
                file.user_id == user.id or await has_access_to_file(fid, "read", user)):
            raise ValueError("Input file unavailable")
        meta_size = (file.meta or {}).get("size")
        if type(meta_size) is int and meta_size > MAX_FILE_BYTES - total:
            raise ValueError("Input file too large")
        raw = await asyncio.to_thread(read_bounded, Storage, file.path, MAX_FILE_BYTES - total)
        total += len(raw)
        if total > MAX_FILE_BYTES:
            raise ValueError("Input file too large")
        result.append(pack(workspace_name(fid, file.filename), raw))
    return result


async def save_outputs(request, user, chat_id, artifacts):
    from starlette.datastructures import Headers, UploadFile
    from open_webui.routers.files import upload_file_handler

    files = unpack(artifacts)
    if any(Path(name).suffix.lower() not in EXPORT_TYPES for name, _ in files):
        raise ValueError("Unsupported output file type")
    links = []
    for name, raw in files:
        upload = UploadFile(io.BytesIO(raw), size=len(raw), filename=name,
                            headers=Headers({"content-type": "application/octet-stream"}))
        try:
            item = await upload_file_handler(request, file=upload, metadata={"chat_id": chat_id},
                                             process=False, process_in_background=False,
                                             user=user, background_tasks=None, db=None)
        finally:
            await upload.close()
        fid = item["id"] if isinstance(item, dict) else item.id
        if not re.fullmatch(r"[A-Za-z0-9-]{1,80}", fid):
            raise ValueError("Invalid stored artifact ID")
        links.append(f"[{name}](/api/v1/files/{fid}/content?attachment=true)")
    return links


async def execute_for_chat(code, user_id, chat_id, *, request=None, attached=None,
                           file_ids=None, export_files=None):
    from open_webui.config import CODE_INTERPRETER_BLOCKED_MODULES
    from open_webui.models.chats import Chats
    from open_webui.models.users import Users
    from open_webui.utils.chat_id import is_saved_chat_id

    if not enabled():
        return failure("Server interpreter disabled", "unavailable")
    if CODE_INTERPRETER_BLOCKED_MODULES:
        return failure("Server interpreter does not support configured Python import restrictions", "unavailable")
    if not user_id or not isinstance(chat_id, str) or not is_saved_chat_id(chat_id):
        return failure("Server interpreter requires a saved chat")
    if not await Chats.get_chat_by_id_and_user_id(chat_id, user_id):
        return failure("Server interpreter requires an owned chat")
    try:
        settings = Settings.from_env()
    except (ValueError, KeyError, TypeError):
        return failure("Server interpreter configuration unavailable", "unavailable")
    try:
        user = await Users.get_user_by_id(user_id)
        if not user or user.role not in ("admin", "user"):
            return failure("Server interpreter requires an approved user")
        exports = names(export_files if export_files is not None else [])
        if any(Path(name).suffix.lower() not in EXPORT_TYPES for name in exports):
            raise ValueError("Unsupported output file type")
        if exports and request is None:
            raise ValueError("Request context unavailable")
        files = await load_inputs(user, attached, file_ids if file_ids is not None else [])
    except Exception:
        return failure("Input or output file request rejected; check attachment permissions, type and size")
    result = await execute(settings, code=code, user_id=user_id, chat_id=chat_id, files=files, exports=exports)
    artifacts = result.pop("artifacts", [])
    if artifacts:
        try:
            links = await save_outputs(request, user, chat_id, artifacts)
            result["result"] = (result["result"] + "\n" + "\n".join(links)).strip()
        except Exception:
            result["status"] = "error"
            result["stderr"] += "\nExecution completed but artifact upload failed."
    return result
