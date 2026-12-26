"""텔레그램 자동 모드 암호 시험 도우미. 시험 암호는 시험 안에서만 쓰는 임의의 값이다."""

from __future__ import annotations

from ohbuba import telegram_auto_password
from test_integration import wait_for

PW = "시험-암호 t3st!"  # 시험용 값
NOW = 1_700_000_000.0


def set_pw(password: str = PW) -> None:
    telegram_auto_password.set_password(password, NOW)


def tg_auto_on(s, password: str = PW) -> None:
    """텔레그램에서 /승인 자동을 치고 암호를 입력해 자동 모드를 켠다(스택 시험용)."""
    set_pw(password)
    s.tg_say("/승인 자동")
    wait_for(lambda: any("암호를 입력하세요" in t for t in s.tg_texts()), "암호 요청")
    s.tg_say(password)
    wait_for(lambda: any("자동 모드로 바꿨습니다" in t for t in s.tg_texts()), "폰 자동 모드")
