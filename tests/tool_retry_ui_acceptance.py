"""Real admin API authorization and Chromium persistence on disposable accounts."""
import json
import re
import urllib.request
import urllib.error
from playwright.sync_api import sync_playwright, expect
from saved_chat_acceptance import BASE, call, login

ROUTE = '/api/v1/configs/tethys/tool-retry'


def denied(token, body=None):
    request = urllib.request.Request(BASE + ROUTE,
        headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'},
        data=None if body is None else json.dumps(body).encode())
    try:
        urllib.request.urlopen(request, timeout=30)
    except urllib.error.HTTPError as error:
        assert error.code in (401, 403), error.code
    else:
        raise AssertionError('Ordinary user accessed retry admin API')


def main():
    admin, user = login('admin@example.test'), login('user@example.test')
    original = call(ROUTE, admin)
    denied(user)
    denied(user, {'config': {'scope':'all'}, 'revision':original['revision']})
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(locale='en-US', viewport={'width':1280,'height':900})
            page.goto(BASE + '/auth', wait_until='domcontentloaded')
            page.locator('#email').fill('admin@example.test')
            page.locator('#password').fill('Fixture-Only-Password42!')
            page.locator('button[type="submit"]').click()
            expect(page.locator('[contenteditable="true"][role="textbox"]').first).to_be_visible(timeout=60000)
            page.goto(BASE + '/?settings=admin:features', wait_until='domcontentloaded')
            expect(page.get_by_role('heading', name='Tool retry reasoning')).to_be_visible(timeout=60000)
            access = page.get_by_label('Access', exact=True)
            access.select_option('selected')
            checkbox = page.get_by_role('checkbox', name=re.compile('user@example.test'))
            expect(checkbox).to_be_visible(timeout=30000)
            checkbox.check()
            page.get_by_label('Force thinking after', exact=True).fill('4')
            page.get_by_label('Forced thinking mode', exact=True).select_option('custom')
            page.get_by_label('Custom thinking budget', exact=True).fill('12345')
            button = page.get_by_role('button', name='Save retry settings')
            with page.expect_response(lambda r:r.url.endswith(ROUTE) and r.request.method=='POST') as response:
                button.click()
            assert response.value.ok, response.value.status
            expect(button).to_be_disabled()
            saved = call(ROUTE, admin)
            config = saved['config']
            assert config['scope']=='selected' and config['user_ids'] and config['force_after']==4
            assert config['force_mode']=='custom' and config['force_budget']==12345
            page.reload(wait_until='domcontentloaded')
            expect(page.get_by_label('Access', exact=True)).to_have_value('selected',timeout=60000)
            expect(page.get_by_label('Force thinking after', exact=True)).to_have_value('4')
            expect(page.get_by_label('Forced thinking mode', exact=True)).to_have_value('custom')
            expect(page.get_by_label('Custom thinking budget', exact=True)).to_have_value('12345')
            browser.close()
        call(ROUTE, admin, {'config':original['config'], 'revision':original['revision']}, expected=409)
        print('PASS tool retry admin UI, authorization, saved selected user, threshold, mode and reload')
    finally:
        current = call(ROUTE, admin)
        call(ROUTE, admin, {'config':original['config'], 'revision':current['revision']})


if __name__ == '__main__':
    main()
