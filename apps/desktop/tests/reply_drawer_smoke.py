"""Offline UI regression for the narrow reply drawer.

Run npm run dev -- --host 127.0.0.1 --port 16443 from apps/desktop,
then run this file with Python Playwright and Chromium installed.
Only the local Vite preview is allowed. Both reply outcomes are synthetic.
"""

from playwright.sync_api import expect, sync_playwright

ORIGIN = "http://127.0.0.1:16443/"
MOCK = """
window.calls = 0;
ipc.replyForceCurrentDialog = async () => {
  window.calls++;
  emitPreviewEvent('onBossWindow', await ipc.setDockMode('docked_strip'));
  return new Promise((resolve, reject) => {
    window.finish = () => resolve({
      ok: true, action: 'replied', message: '已发送', reply_text: '测试回复已完成'
    });
    window.timeout = () => reject(new Error('模拟超时'));
  });
};
"""


def intercept(route):
    if not route.request.url.startswith(ORIGIN):
        return route.abort()
    if "/src/lib/ipc.ts" in route.request.url:
        response = route.fetch()
        return route.fulfill(response=response, body=response.text() + MOCK)
    route.continue_()


def check_drawer(page):
    expanded = {"width": 410, "height": 600}
    narrow = {"width": 10, "height": 600}
    page.set_viewport_size(expanded)
    page.route("**/*", intercept)
    page.goto(ORIGIN)
    page.get_by_text("高级设置", exact=True).click()
    page.get_by_text("本机离线模式", exact=True).last.click()
    page.locator(".tab-btn").filter(has_text="回复").click()
    page.get_by_role("tab", name="回复设置").click()
    button = page.locator(".reply-control-card .btn-force")
    strip = page.locator(".edge-strip")
    card = page.locator(".reply-force-result")
    button.evaluate("el => el.scrollIntoView({block:'center'})")
    assert page.evaluate("window.calls") == 0
    button.click()
    expect(strip).to_be_visible()
    page.set_viewport_size(narrow)
    page.mouse.move(-10, 85)
    strip.hover()
    expect(button).to_be_disabled()
    page.set_viewport_size(expanded)
    expect(button).to_be_in_viewport()
    expect(button).to_contain_text("正在读取")
    assert page.evaluate("window.calls") == 1

    page.mouse.move(-5, 180)
    expect(strip).to_be_visible()
    page.set_viewport_size(narrow)
    page.evaluate("window.finish()")
    page.wait_for_timeout(6300)  # wait out the toast while the drawer is hidden
    strip.hover()
    expect(button).to_be_enabled()
    page.set_viewport_size(expanded)
    expect(card).to_be_in_viewport()
    expect(card).to_contain_text("测试回复已完成")
    button.click()
    expect(strip).to_be_visible()
    expect(card).to_have_count(0)
    page.evaluate("window.timeout()")
    page.mouse.move(40, 105)
    strip.hover()
    expect(card).to_contain_text("待核对")
    expect(card).to_contain_text("模拟超时")
    assert page.evaluate("window.calls") == 2

    page.get_by_role("button", name="固定展开", exact=True).click()
    page.mouse.move(-5, 180)
    page.wait_for_timeout(600)  # beyond the ordinary leave delay
    expect(card).to_be_visible()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        check_drawer(browser.new_page())
        browser.close()
        print("Reply drawer regression passed")
