"""Native interpreter smoke test on the existing disposable browser fixture."""
import uuid
from saved_chat_acceptance import BASE, call, login
from browser_transport import complete_browser
from code_interpreter_provider import ANSWER, PREFIX


def main():
    admin = login("admin@example.test")
    user = login("user@example.test")
    options = {"features": {"code_interpreter": True}}

    def check(token, mode, **kwargs):
        return complete_browser(BASE, call, token, "tethys-ci-model",
            prompt=PREFIX + mode + ":" + str(uuid.uuid4()),
            answer=ANSWER, extra=options, **kwargs)

    first = check(user, "seed")
    check(user, "persist", chat_id=first["chat_id"], parent_id=first["message_id"])
    check(admin, "error", admin=True)
    print("PASS native server interpreter and persistent Python state")


if __name__ == "__main__":
    main()
