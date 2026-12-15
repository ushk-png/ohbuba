import sys, json, urllib.request, urllib.parse
from playwright.sync_api import sync_playwright

url, out, tag, base = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
SIZES = {"pc": {"width": 1280, "height": 860}, "phone": {"width": 390, "height": 844}}
after = tag == "after"


def shot(page, name):
    page.wait_for_timeout(600)
    page.screenshot(path=f"{out}/{tag}-{name}.png")


def send(page, text, wait=2500):
    page.fill("#input", text)
    page.click("#btn-send")
    page.wait_for_timeout(wait)


def approve_all(page):
    for _ in range(4):
        ok = page.query_selector(".card .actions .ok")
        if not ok:
            break
        shot(page, "card-" + page.viewport_size_str) if hasattr(page, "viewport_size_str") else None
        ok.click()
        page.wait_for_timeout(1500)


def open_settings(page, group=None):
    if page.is_hidden("#panel-settings"):
        page.click("#btn-settings")
    page.wait_for_timeout(700)
    if group and after:
        page.click(f".set-tab:has-text('{group}')")
        page.wait_for_timeout(700)


def close_settings(page):
    if page.is_visible("#panel-settings"):
        page.click("[data-close=panel-settings]")


with sync_playwright() as p:
    browser = p.chromium.launch(executable_path="/usr/bin/google-chrome", headless=True)
    state = None
    for size, vp in SIZES.items():
        ctx = browser.new_context(viewport=vp, storage_state=state)
        page = ctx.new_page()
        page.viewport_size_str = size
        page.goto(url if state is None else base + "/")
        page.wait_for_timeout(1200)
        state = ctx.storage_state()
        shot(page, f"chat-empty-{size}")
        send(page, "안녕")
        send(page, "도구 써서 README 읽어줘")
        send(page, "명령 실행해줘")
        if page.query_selector(".card .actions .ok"):
            shot(page, f"u3-card-{size}")
            approve_all(page)
        shot(page, f"u2-chat-{size}")
        if after:
            more = page.query_selector_all("details.more")
            if more:
                more[-1].query_selector("summary").click()
                shot(page, f"u2-details-open-{size}")
        send(page, "나는 짧은 답을 좋아해. 기억해 줘", 3500)
        shot(page, f"u2-memory-{size}")
        # U3 level change
        if after:
            page.select_option("#approval-level", "always")
            page.wait_for_timeout(800)
            shot(page, f"u3-level-{size}")
            page.select_option("#approval-level", "few")
            page.wait_for_timeout(500)
        # U6 progress during a slow task
        page.fill("#input", "느리게 생각해줘")
        page.click("#btn-send")
        page.wait_for_timeout(1500)
        shot(page, f"u6-progress-{size}")
        if False:
            page.click("#btn-stop-now")
        page.wait_for_timeout(36000 if not after else 3000)
        shot(page, f"u6-after-{size}")
        # status
        if not after:
            page.click("#btn-status")
            shot(page, f"u5-status-{size}")
            page.click("[data-close=panel-status]")
        else:
            page.click("#agent-state")
            shot(page, f"u5-state-{size}")
            page.click("#agent-state")
        # settings
        open_settings(page)
        shot(page, f"u4-settings-{size}")
        if not after:
            page.click(".subtab[data-sub=connect]")
            page.wait_for_timeout(800)
            shot(page, f"u1-connect-{size}")
        else:
            for g, name in (("연결", "u1-connect"), ("승인과 안전", "u4-approvals"), ("고급", "u4-advanced"), ("자주 쓰는 설정", "u4-frequent")):
                open_settings(page, g)
                page.screenshot(path=f"{out}/{tag}-{name}-{size}.png", full_page=False)
                page.eval_on_selector("#panel-settings", "e => e.scrollTop = e.scrollHeight")
                if g == "연결":
                    page.screenshot(path=f"{out}/{tag}-{name}-bottom-{size}.png")
        close_settings(page)
        ctx.close()
    browser.close()
