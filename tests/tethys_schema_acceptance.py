"""Exercise the new engine against the disposable mock provider."""
import uuid
from saved_chat_acceptance import BASE, call, login
from browser_transport import complete_browser

PATH = "/api/v1/chats/config"
ANSWER = "Tethys schema fixture accepted."


def main():
    admin = login("admin@example.test")
    original = call(PATH, admin)
    settings = {
        "ENABLE_TOOL_SEARCH": True,
        "TOOL_SEARCH_ENGINE": "tethys",
        "TOOL_SEARCH_DEFER_THRESHOLD": 0,
        "TOOL_SEARCH_ALWAYS_LOADED": [],
        "TOOL_SEARCH_DEFER_BUILTIN_TOOLS": True,
        "TOOL_SEARCH_LIST_TOOLS": True,
        "TOOL_SEARCH_TETHYS_INCLUDE_DESCRIPTIONS": True,
        "TOOL_SEARCH_TETHYS_DESCRIPTION_MAX_CHARS": 32,
        "TOOL_SEARCH_TETHYS_PROMPT": "SCHEMA_FIXTURE_INSTRUCTION",
        "TOOL_SEARCH_TETHYS_MAX_BATCH": 5,
        "TOOL_SEARCH_TETHYS_NO_PROGRESS_LIMIT": 3,
    }

    def check(mode):
        return complete_browser(BASE, call, admin, "tethys-ci-model",
                                admin=True, prompt="TETHYS_SCHEMA_FIXTURE:" + mode + ":" + str(uuid.uuid4()),
                                answer=ANSWER)

    try:
        configured = call(PATH, admin, {**original, **settings})
        assert all(configured[k] == v for k, v in settings.items()), "settings round-trip failed"
        nonce = str(uuid.uuid4())
        first = complete_browser(BASE, call, admin, "tethys-ci-model", admin=True,
                                 prompt="TETHYS_SCHEMA_FIXTURE:normal:" + nonce, answer=ANSWER)
        complete_browser(BASE, call, admin, "tethys-ci-model", admin=True,
                         prompt="TETHYS_SCHEMA_FIXTURE:followup:" + nonce, answer=ANSWER,
                         chat_id=first["chat_id"], parent_id=first["message_id"])
        check("unknown")
        check("invalid")
        check("invalid-batch")
        check("recovery")
        check("wrapped-schema")
        check("legacy")
        call(PATH, admin, {**configured, "TOOL_SEARCH_LIST_TOOLS": False,
                          "TOOL_SEARCH_TETHYS_INCLUDE_DESCRIPTIONS": False})
        check("catalog")
    finally:
        call(PATH, admin, original)
    print("PASS exact schema lookup, object dispatch, structural recovery, wrapped schema lookup and deduplication, precise malformed batch/legacy params, stable payload prefix, no-progress and catalog settings")


if __name__ == "__main__":
    main()
