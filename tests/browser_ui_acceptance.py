"""Actual Chromium fixture; no screenshots or production credentials."""
from playwright.sync_api import sync_playwright,expect
from tool_roundtrip_provider import MARKER,CALL_ID,ANSWER
from saved_chat_acceptance import call, login

def main():
    admin = login("admin@example.test")
    original = call("/api/config", admin).get("ui", {}).get("visibility") or {}
    route = "/api/v1/configs/interface/visibility"
    call(route, admin, {"visibility": {**original, "chat.single_model_selector": False}})
    try:
        exercise_browser()
    finally:
        call(route, admin, {"visibility": original})


def exercise_browser():
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        context=browser.new_context(locale="en-US",viewport={"width":1280,"height":900})
        frames=[]
        def new_page():
            page=context.new_page()
            page.on("websocket",lambda ws:ws.on("framereceived",lambda payload:frames.append(str(payload))))
            page.on("pageerror",lambda error:print("fixture page error:",str(error)[:500]))
            return page
        page=new_page()
        page.goto("http://127.0.0.1:18080/auth",wait_until="domcontentloaded")
        page.locator("#email").fill("user@example.test")
        page.locator("#password").fill("Fixture-Only-Password42!")
        page.locator('button[type="submit"]').click()
        controls=page.get_by_role("button",name="Model controls",exact=True)
        expect(controls).to_be_visible(timeout=60000)
        pinned=page.locator('[data-model-control="thinking"]')
        try:
            expect(pinned).to_be_visible(timeout=60000)
        except AssertionError:
            # Print only synthetic fixture's public UI metadata and DOM; no
            # credentials, privileged settings or real chat content.
            fixture=next(m for m in call("/api/models",login("user@example.test"))["data"]
                         if m["id"]=="tethys-ci-model")
            print("composer fixture controls:",fixture.get("info",{}).get("params",{}).get("model_controls"))
            print("composer fixture visible text:",page.locator("body").inner_text()[-2000:])
            raise
        selector=page.locator("[data-composer-model-selector]")
        expect(selector).to_have_count(1)
        expect(selector).to_be_hidden()
        pinned.click()
        slider=page.get_by_role("slider",name="Thinking")
        expect(slider).to_be_visible()
        expect(slider).to_have_attribute("max","3")
        slider.focus();slider.press("End")
        expect(slider).to_have_attribute("aria-valuetext","High")
        expect(slider).to_be_enabled(timeout=15000)
        page.keyboard.press("Escape")
        expect(pinned).to_have_text("High")
        task=page.locator('[data-model-control="task_mode"]')
        expect(task).to_be_visible()
        task.click()
        page.get_by_role("menuitemradio",name="Text",exact=True).click()
        expect(task).to_have_text("Text")
        page.keyboard.press("Escape")
        editor=page.locator('[contenteditable="true"][role="textbox"]').first
        expect(editor).to_be_visible()
        editor.fill("TETHYS_CONTROL_FIXTURE:high:text")
        page.get_by_role("button",name="Send message",exact=True).click()
        expect(page.get_by_text("Control fixture accepted.",exact=True)).to_be_visible(timeout=90000)
        # First request choices must survive creation, reload and a different chat.
        page.wait_for_url("**/c/*",timeout=30000)
        first_url=page.url
        cid=first_url.split("/c/")[-1].split("?")[0]
        user_token=login("user@example.test")
        saved=call("/api/v1/chats/"+cid,user_token)
        picks=saved["chat"]["params"]["model_controls"]["tethys-ci-model"]
        assert picks=={"thinking":"xhigh","task_mode":"text"},picks
        page.reload(wait_until="domcontentloaded")
        expect(page.locator('[data-model-control="thinking"]')).to_have_text("High",timeout=60000)
        expect(page.locator('[data-model-control="task_mode"]')).to_have_text("Text")
        # Fresh page with the same authenticated context, not a reload of the prior chat.
        page.close()
        frames.clear()
        page=new_page()
        page.goto("http://127.0.0.1:18080/",wait_until="domcontentloaded")
        editor=page.locator('[contenteditable="true"][role="textbox"]').first
        expect(editor).to_be_visible(timeout=60000)
        expect(page.locator('[data-model-control="thinking"]')).to_have_text("Medium",timeout=60000)
        expect(page.locator('[data-model-control="task_mode"]')).to_have_text("Standard")
        # A saved chat with no explicit state also follows the model default.
        old=call("/api/v1/chats/new",user_token,{"chat":{"title":"No saved control fixture",
                    "models":["tethys-ci-model"],"history":{"messages":{},"currentId":None}}})
        page.goto("http://127.0.0.1:18080/c/"+old["id"],wait_until="domcontentloaded")
        expect(page.locator('[data-model-control="thinking"]')).to_have_text("Medium",timeout=60000)
        expect(page.locator('[data-model-control="task_mode"]')).to_have_text("Standard")
        page.goto(first_url,wait_until="domcontentloaded")
        expect(page.locator('[data-model-control="thinking"]')).to_have_text("High",timeout=60000)
        expect(page.locator('[data-model-control="task_mode"]')).to_have_text("Text")
        # Changing a saved chat persists immediately via the native params PATCH.
        page.locator('[data-model-control="thinking"]').click()
        slider=page.get_by_role("slider",name="Thinking")
        with page.expect_response(lambda r:r.request.method=="PATCH" and r.url.endswith("/params")) as patched:
            slider.focus()
            slider.press("Home")
        assert patched.value.ok
        page.keyboard.press("Escape")
        page.reload(wait_until="domcontentloaded")
        expect(page.locator('[data-model-control="thinking"]')).to_have_text("None",timeout=60000)
        page.goto("http://127.0.0.1:18080/",wait_until="domcontentloaded")
        editor=page.locator('[contenteditable="true"][role="textbox"]').first
        expect(editor).to_be_visible(timeout=60000)
        expect(page.locator('[data-model-control="thinking"]')).to_have_text("Medium",timeout=60000)
        # Wait for the authenticated Socket.IO handshake, not merely a visible composer.
        import time
        deadline=time.monotonic()+30
        while not any(frame.startswith("40") for frame in frames) and time.monotonic()<deadline:
            page.wait_for_timeout(100)
        assert any(frame.startswith("40") for frame in frames),"No authenticated socket handshake on second page"
        editor.fill("TETHYS_NATIVE_TIME_FIXTURE")
        try:
            with page.expect_response(lambda r:r.request.method=="POST" and r.url.endswith("/api/chat/completions"),timeout=30000) as response:
                page.get_by_role("button",name="Send message",exact=True).click()
            assert response.value.ok,("native tool HTTP",response.value.status)
            final=page.get_by_text(ANSWER,exact=True)
            failure=page.get_by_text("Fixture tool result missing.",exact=True).or_(
                page.get_by_text("Fixture native tool unavailable.",exact=True))
            expect(final.or_(failure)).to_be_visible(timeout=90000)
            expect(final).to_be_visible(timeout=1000)
        except Exception:
            print("native fixture visible text:",page.locator("body").inner_text()[-2500:])
            print("native fixture websocket frames:",len(frames))
            raise
        visible=page.locator("body").inner_text()
        wire="\n".join(frames)
        for marker in (MARKER,CALL_ID,"current_timestamp"):
            assert marker not in visible and marker not in wire,marker
        browser.close()
    print("PASS Chromium login, thinking slider and native tool response presentation")
if __name__=="__main__":main()
