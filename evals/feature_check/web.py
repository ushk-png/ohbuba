"""웹 화면 확인: 실제 웹 서버를 띄우고 380px와 PC 폭에서 연다. playwright와 Chrome이 필요하다(없으면 못 돌림).

시나리오 13(설정 적용), 2w(이해 기록이 화면에 어떻게 보이는가), 7w([더 깊게] 단추).
"""

from __future__ import annotations

import argparse
import io
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from scenarios import Scenario, T, c, create, edit, gear_of, intent

WIDTHS = (("380", 380, 760), ("pc", 1280, 860))
SHOTS = Path("screens")  # run.py가 결과 파일 옆으로 정한다


@contextmanager
def server(rig: Any):
    from ohbuba.gateway.web.run import run_web

    env, gateway, kernel = rig.env, rig.env.gateway, rig.kernel
    gateway.conversation_fn = lambda: kernel.conversation_id
    gateway.conversations_fn = lambda: [x.session.conversation_id for x in kernel.contexts]
    gateway.title_fn = kernel.conversation_title
    out, stop = io.StringIO(), threading.Event()
    args = argparse.Namespace(lan=False, port=0, config=None, config_sub=None)
    thread = threading.Thread(target=lambda: run_web(args, env.config, gateway, kernel, env.observer, env.audit, env.session,
                                                     out, io.StringIO(), until=stop, model=env.budget), daemon=True)
    thread.start()
    try:
        for _ in range(200):
            found = re.search(r"http://127\.0\.0\.1:(\d+)/", out.getvalue())
            if found:
                break
            time.sleep(0.05)
        else:
            raise RuntimeError("웹 서버가 뜨지 않음")
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 860})
            errors: list[str] = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{found.group(1)}/")
            ready(page)
            try:
                yield page, errors
            finally:
                browser.close()
    finally:
        stop.set()
        thread.join(10)


def ready(page: Any) -> None:
    page.wait_for_selector("#input")
    page.wait_for_timeout(1500)
    page.evaluate("var g = document.getElementById('guide'); if (g) g.remove()")


def wait_done(rig: Any, page: Any, before: int, what: str, timeout: float = 240) -> None:
    end, idle = time.time() + timeout, 0
    while time.time() < end:
        page.wait_for_timeout(500)
        busy = rig.env.gateway.queue.running is not None or len(rig.recorder.log) == before
        idle = 0 if busy else idle + 1
        if idle >= 3:
            return
    raise TimeoutError("답이 오지 않음: " + what)


def send(rig: Any, page: Any, text: str) -> None:
    """화면에서 보내고 작업이 끝날 때까지 기다린다."""
    before = len(rig.recorder.log)
    page.fill("#input", text)
    page.click("#btn-send")
    wait_done(rig, page, before, text)


def widths(page: Any, name: str, look: str | None = None) -> dict[str, bool]:
    """두 폭에서 찍고, 가로로 넘치지 않는지와 look(선택자)이 보이는지 본다."""
    fits, seen = True, True
    for tag, width, height in WIDTHS:
        page.set_viewport_size({"width": width, "height": height})
        page.reload()  # 폭마다 새로 연다(넓은 화면에서 열어 둔 옆줄이 좁은 화면을 덮지 않게)
        ready(page)
        if look:
            target = page.locator(look)
            seen = seen and target.count() > 0 and target.last.is_visible()
            if target.count():
                target.last.scroll_into_view_if_needed()
        fits = fits and page.evaluate("document.documentElement.scrollWidth") <= width
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"{name}-{tag}.png"))
    return {"fits": fits, "seen": seen}


def toggle(page: Any, key: str, on: bool) -> bool:
    """설정 화면의 검색으로 항목을 찾아 스위치를 누른다. 바라는 상태가 되었으면 True."""
    page.evaluate("document.getElementById('btn-settings').click()")
    page.wait_for_timeout(1200)
    page.fill("#set-q", key)
    page.wait_for_timeout(800)
    switch = page.locator("#set-name-" + key.replace(".", "-")).first.locator("xpath=..").locator("input.switch")
    if switch.is_checked() != on:
        switch.click()
        page.wait_for_timeout(1500)
    done = switch.is_checked() == on
    page.fill("#set-q", "")
    page.evaluate("document.getElementById('btn-settings').click()")
    page.wait_for_timeout(600)
    return done


def new_chat(page: Any) -> None:
    page.evaluate("document.getElementById('sb-new').click()")
    page.wait_for_timeout(1500)


def front(rig: Any) -> str:
    return str(rig.recorder.log[-1]["messages"][0]["content"])


def w13(ctx, v):
    rig = ctx.rig("w13", {}, steps=[
        T("2입니다."), T("3입니다."), T("4입니다."),
        intent(("add 고치기", "고치기")), edit("util.py", "    return a - b", "    return a + b", 2), T("고쳤습니다."), T("고쳤습니다."),
        intent(("total 설명 달기", "고치기")), edit("calc.py", "def total(values):", "def total(values):  # 합계", 1), T("달았습니다."), T("달았습니다.")])
    with server(rig) as (page, errors):
        send(rig, page, "1 더하기 1은?")
        first = front(rig)
        ev: dict[str, Any] = {"table_at_start": "방법표" in first}
        on_methods, off_verify = toggle(page, "methods.enabled", True), toggle(page, "verify.enabled", False)
        ev["toggled_on"] = on_methods and off_verify
        send(rig, page, "1 더하기 2는?")
        ev["front_kept"] = front(rig) == first
        new_chat(page)
        send(rig, page, "1 더하기 3은?")
        ev["table_in_new_chat"] = "방법표" in front(rig)
        before = len(rig.table("verify_results"))  # 끄기 전 답의 기록은 세지 않는다
        send(rig, page, "util.py의 add 함수가 빼기를 하고 있어. 고쳐 줘.")
        ev["rows_when_off"] = len(rig.table("verify_results")) - before
        off_methods, on_verify = toggle(page, "methods.enabled", False), toggle(page, "verify.enabled", True)
        ev["toggled_back"] = off_methods and on_verify
        new_chat(page)
        before = len(rig.table("verify_results"))
        send(rig, page, "calc.py의 total 함수 정의 줄 끝에 '합계'라는 주석을 달아 줘.")
        ev.update(table_after_off="방법표" in front(rig), rows_when_on=len(rig.table("verify_results")) > before, errors=len(errors),
                  fits=widths(page, "13-after")["fits"])
    return ev


def w2(ctx, v):
    rig = ctx.rig("w2", {}, steps=[
        T("memo 요약과 할 일 3건입니다.\n@@intent {\"relation\":\"새 일\",\"items\":[{\"goal\":\"memo 요약\",\"type\":\"글 가공\"},"
          "{\"goal\":\"할 일 수\",\"type\":\"바로 답\"}],\"guesses\":[]}")])
    with server(rig) as (page, errors):
        send(rig, page, "memo.txt를 세 줄로 요약하고, todo.txt의 할 일 개수도 알려 줘.")
        shot = widths(page, "02-intent")
        return {"hidden_shown": "@@intent" in page.inner_text("body"), "fits": shot["fits"], "errors": len(errors)}


def w7(ctx, v):
    rig = ctx.rig("w7", {}, steps=[
        intent(("타임아웃 보기", "판단·검토")), create("note.txt", "본 결과\n"), T("맞습니다."), T("맞습니다."),
        intent(("타임아웃 더 보기", "판단·검토")), T("더 봤습니다.")])
    with server(rig) as (page, errors):
        send(rig, page, "config.py와 server.py의 타임아웃 설정이 서로 맞는지 보고, 본 결과를 note.txt에 적어 줘.")
        page.wait_for_timeout(1000)
        selector = ".verify-btn:has-text('더 깊게')"
        shot = widths(page, "07-button", selector)
        gear = 0
        button = page.locator(selector)
        if button.count():
            before = len(rig.recorder.log)
            button.last.click()
            level = page.locator(".verify-bad-reasons button", has_text="기어 1")
            if level.count() and level.last.is_visible():  # 기어가 여럿이면 고른다
                level.last.click()
            wait_done(rig, page, before, "더 깊게")
            gear = gear_of(page.inner_text("body"))
            widths(page, "07-after")
        return {"button": shot["seen"], "fits": shot["fits"], "gear": gear, "errors": len(errors)}


SCENARIOS = [
    Scenario("13", "설정 적용(웹)", w13, {"on": [
        c("처음에는 방법표 없음", "table_at_start", False, True), c("화면에서 켜고 끔", "toggled_on", True, False),
        c("지금 대화의 앞부분은 그대로", "front_kept", True, False), c("새 대화부터 방법표", "table_in_new_chat", True, False),
        c("확인을 끄면 바로 기록 없음", "rows_when_off", 0, 1), c("화면에서 되돌림", "toggled_back", True, False),
        c("끄면 새 대화에 방법표 없음", "table_after_off", False, True),
        c("확인을 켜면 바로 기록", "rows_when_on", True, False, "model"),
        c("화면 오류 없음", "errors", 0, 1), c("두 폭에서 넘침 없음", "fits", True, False)]}),
    Scenario("2w", "이해 기록 화면", w2, {"on": [
        c("숨은 줄이 화면에 없음", "hidden_shown", False, True), c("두 폭에서 넘침 없음", "fits", True, False),
        c("화면 오류 없음", "errors", 0, 1)]}),
    Scenario("7w", "[더 깊게] 단추", w7, {"on": [
        c("두 폭에서 단추가 보임", "button", True, False, "model"), c("단추로 기어 1", "gear", 1, 0),
        c("두 폭에서 넘침 없음", "fits", True, False), c("화면 오류 없음", "errors", 0, 1)]}),
]
