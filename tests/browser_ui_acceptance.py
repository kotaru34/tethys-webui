"""Actual Chromium fixture; no screenshots or production credentials."""
from playwright.sync_api import sync_playwright,expect
from tool_roundtrip_provider import MARKER,CALL_ID,ANSWER

def main():
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        page=browser.new_page(locale="en-US",viewport={"width":1280,"height":900})
        frames=[]
        page.on("websocket",lambda ws:ws.on("framereceived",lambda payload:frames.append(str(payload))))
        page.goto("http://127.0.0.1:18080/auth",wait_until="domcontentloaded")
        page.locator("#email").fill("user@example.test")
        page.locator("#password").fill("Fixture-Only-Password42!")
        page.locator('button[type="submit"]').click()
        controls=page.get_by_role("button",name="Model controls",exact=True)
        expect(controls).to_be_visible(timeout=60000)
        controls.click()
        slider=page.get_by_role("slider",name="Thinking")
        expect(slider).to_be_visible()
        expect(slider).to_have_attribute("max","3")
        slider.focus();slider.press("End")
        expect(slider).to_have_attribute("aria-valuetext","XHigh")
        expect(slider).to_be_enabled(timeout=15000)
        page.keyboard.press("Escape")
        editor=page.locator('[contenteditable="true"][role="textbox"]').first
        expect(editor).to_be_visible()
        editor.fill("TETHYS_CONTROL_FIXTURE:xhigh")
        page.get_by_role("button",name="Send message",exact=True).click()
        expect(page.get_by_text("Control fixture accepted.",exact=True)).to_be_visible(timeout=90000)
        # Separate new chat to avoid the provider fixture's earlier control prompt.
        page.goto("http://127.0.0.1:18080/",wait_until="domcontentloaded")
        editor=page.locator('[contenteditable="true"][role="textbox"]').first
        expect(editor).to_be_visible(timeout=60000)
        editor.fill("TETHYS_NATIVE_TIME_FIXTURE")
        page.get_by_role("button",name="Send message",exact=True).click()
        expect(page.get_by_text(ANSWER,exact=True)).to_be_visible(timeout=90000)
        visible=page.locator("body").inner_text()
        wire="\n".join(frames)
        for marker in (MARKER,CALL_ID,"current_timestamp"):
            assert marker not in visible and marker not in wire,marker
        browser.close()
    print("PASS Chromium login, thinking slider and native tool response presentation")
if __name__=="__main__":main()
