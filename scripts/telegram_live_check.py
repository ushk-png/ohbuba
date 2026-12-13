"""C3 실제 시험(사용자가 직접 1회): 연결 1회, 인사 1회, 승인 카드 1건. 모델을 부르지 않는다($0).

    python scripts/telegram_live_check.py

- 봇 토큰은 이 터미널에서 숨김 입력으로만 받는다. 파일, 설정, 기록 어디에도 저장하지 않고 화면에 다시 보이지 않는다.
- 페어링 코드와 링크는 이 터미널에만 보인다. 폰에서 링크를 열고 [시작]을 누르면 연결된다.
- 연결되면 폰에서 아무 인사나 한 번 보낸다. 답이 오면 승인 카드 1건(아무것도 실행하지 않는 시험 카드)이 뜬다.
- 허용 목록은 이 실행 동안만 메모리에 둔다(설정 저장은 C4의 ohbuba connect telegram이 한다).
"""

from __future__ import annotations

import getpass
import sys
import time

from ohbuba.clock import SystemClock
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.telegram import (
    BotApi,
    Pairing,
    TelegramAdapter,
    TelegramError,
    connect_telegram,
    deep_link,
)
from ohbuba.kernel.exit import Response
from ohbuba.safety.approval import Card, action_hash

WAIT_SEC = 300


def _wait(pred, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.2)
    return False


def main() -> int:
    token = getpass.getpass("BotFather에서 받은 봇 토큰(입력해도 화면에 보이지 않습니다): ").strip()
    if not token:
        print("토큰이 비어 있어 끝냅니다.")
        return 2
    gateway = Gateway()
    pairing = Pairing(SystemClock())
    adapter = TelegramAdapter(BotApi(token, timeout=40), pairing=pairing)
    del token
    connect_telegram(gateway, adapter)
    try:
        me = adapter.prepare()
    except TelegramError as exc:
        print(f"토큰 확인 실패: {exc}")
        return 1
    code = pairing.new_code()
    print(f"봇 확인: @{me.get('username')}")
    print(f"폰에서 이 링크를 열고 [시작]을 누르세요(5분 유효): {deep_link(str(me.get('username')), code)}")
    print(f"또는 봇 채팅에 직접 입력: /start {code}")
    gateway.start()
    try:
        if not _wait(lambda: bool(adapter.allowed_user_ids), WAIT_SEC):
            print("[연결] 5분 안에 연결되지 않았습니다. 미실시로 기록하세요.")
            return 1
        print("[연결] 통과: 폰과 연결되었습니다. 이제 폰에서 인사를 한 번 보내세요.")
        if not _wait(lambda: gateway.queue.running is not None, WAIT_SEC):
            print("[인사] 5분 안에 메시지가 오지 않았습니다.")
            return 1
        gateway.run_pending(lambda task: gateway.deliver(Response("answer", "안녕하세요, OhBuba 연결 시험입니다. "
                                                                             "곧 시험용 승인 카드가 뜹니다.", "")))
        print("[인사] 답을 보냈습니다. 폰에 답이 왔는지 확인하세요.")
        card = Card(title="연결 시험용 승인 카드(아무것도 실행하지 않음)", tool="live_check",
                    command_text="(실행할 명령 없음)", impact="없음", reversible="예", reasons=["C3 실제 시험"],
                    action_hash=action_hash("live_check", {}), args={}, risk="warning")
        approved = gateway.ask(card)
        print(f"[승인 카드] 결과: {'승인됨' if approved else '거절 또는 만료'}")
        return 0
    finally:
        gateway.stop()
        print(f"무시한 메시지 수: {adapter.ignored}, 오류 종류: {sorted(set(adapter.errors)) or '없음'}")


if __name__ == "__main__":
    sys.exit(main())
