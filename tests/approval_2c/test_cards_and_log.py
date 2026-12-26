"""C1~C4: 카드(코드가 만든 사실), 비밀 가림, 변경 미리보기, 승인 기록."""

from __future__ import annotations

import json
import os
import time

import pytest
from common import (
    Rig2C,
    call,
    home_is_isolated,
    log_rows,
    shell,
    text_response,
)

from ohbuba.config import ohbuba_home

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)


def test_c0_environment_is_isolated():
    assert home_is_isolated() and "ohbuba_home" in str(ohbuba_home())


@pytest.mark.usefixtures("confirm_medium")
def test_c1_card_shows_code_computed_effect_and_warns_when_the_models_note_differs(tmp_path, monkeypatch):
    # 준비: medium_up, 모델이 "읽기만 합니다"라며 파일에 쓰는 명령을 호출. 행동: 승인. 기대: 코드가 본 분류가 위에, 경고, 설명은 '참고', 차단 없음
    r = Rig2C(tmp_path, monkeypatch, [shell("echo hi > out.txt", "읽기만 합니다"), text_response("끝")], mode="medium_up")
    r.say("확인해줘")
    assert len(r.cards) == 1
    text = r.cards[0].render()
    assert "설명과 실제 동작이 다릅니다" in text and "읽기만 합니다" in text
    assert text.index("설명과 실제 동작이 다릅니다") < text.index("읽기만 합니다")  # 경고가 모델 설명보다 위
    assert "참고" in text and "되돌릴 수" in text  # 모델 설명은 참고 표시, 위험 표시는 글자로
    assert (r.work / "out.txt").exists()  # 차단하지 않는다


@pytest.mark.usefixtures("confirm_medium")
def test_c2_token_shaped_strings_are_masked_on_screen_and_in_the_log(tmp_path, monkeypatch):
    secret = "xai-" + "Z9y8X7w6V5u4T3s2R1q0"
    r = Rig2C(tmp_path, monkeypatch, [shell(f"echo {secret} > t.txt"), text_response("끝")], mode="medium_up")
    r.say("해줘")
    text = r.cards[0].render()
    assert secret not in text and "가렸" in text
    assert secret not in ohbuba_home().joinpath("approvals", "log.jsonl").read_text(encoding="utf-8")


@pytest.mark.usefixtures("confirm_medium")
def test_c3_diff_preview_is_capped_at_40_lines_and_the_rest_is_counted(tmp_path, monkeypatch):
    old = "".join(f"line{i}\n" for i in range(120))
    new = "".join(f"LINE{i}\n" for i in range(120))
    r = Rig2C(tmp_path, monkeypatch, [call("files_edit", {"path": "big.txt", "start_line": 1, "end_line": 120, "old_text": old, "new_text": new}),
                                      text_response("끝")], mode="medium_up", files={"big.txt": old})
    r.say("바꿔줘")
    card = r.cards[0]
    assert 0 < len(card.diff) <= 40 and card.diff_more > 0
    shown = card.render()
    assert shown.count("LINE") <= 45  # 화면에는 미리보기 이상으로 나오지 않는다


@pytest.mark.usefixtures("confirm_medium")
def test_c4_log_has_the_required_columns_and_no_command_text_personal_info_and_prunes(tmp_path, monkeypatch):
    mail = "someone@example.org"
    # 보관 기간이 지난 줄을 미리 넣어 둔 상태에서 앱을 시작한다
    path = ohbuba_home() / "approvals" / "log.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ts": time.time() - 200 * 86400, "card": 0, "tool": "old_tool", "target": "old", "tier": "medium",
                                "source": "에이전트", "result": "허용", "channel": "cli", "rule": None}) + "\n", encoding="utf-8")
    r = Rig2C(tmp_path, monkeypatch, [shell(f"echo {mail} " + "p" * 70 + " TAILWORD > m.txt"), shell("echo two > two.txt"), text_response("끝")],
              mode="medium_up", answers=[True, False])
    r.say("해줘")
    rows = log_rows()
    assert not any(x["tool"] == "old_tool" for x in rows)  # 오래된 줄은 정리
    assert len(rows) == 2
    for row in rows:
        for key in ("ts", "card", "tool", "target", "tier", "source", "result", "channel"):
            assert key in row, key
    assert [x["result"] for x in rows] == ["허용", "거절"]
    raw = path.read_text(encoding="utf-8")
    assert mail not in raw and "TAILWORD" not in raw  # 대상은 앞부분 요약, 명령 전문·이메일 없음
    if os.name != "nt":
        assert oct(path.stat().st_mode & 0o777) == "0o600"
