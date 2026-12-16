"""OWUI adapter. Only a saved chat owned by the authenticated caller is eligible."""
import os

from open_webui.utils.tethys_code_client import Settings, execute, failure

PROMPT = (
    "Python executes on an isolated server in /workspace, not in the browser. "
    "Variables and workspace files persist for this saved chat until idle expiry or reset. "
    "Network access and host files are unavailable. "
    "Attachments are not automatically copied. Inspect the returned execution status."
)


def enabled():
    return os.environ.get("TETHYS_CODE_INTERPRETER_ENABLED") == "1"


async def execute_for_chat(code, user_id, chat_id):
    from open_webui.config import CODE_INTERPRETER_BLOCKED_MODULES
    from open_webui.models.chats import Chats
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
    return await execute(settings, code=code, user_id=user_id, chat_id=chat_id)
