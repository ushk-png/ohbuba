"""2F-8 R1: 사용자 도구(user_)는 영수증의 "그 밖의 도구"로 센다. "명령" 칸에 합치지 않는다(셸이 아니어서 하는 일을 모름).

무해한 가짜 프로그램과 가짜 모델, 임시 HOME만 쓴다.
"""

from __future__ import annotations

from tools2e_helpers import Rig2C, install, spec, text_response, tools_config, use  # noqa: I001

RECEIPT = "이번 작업에서 실제로 한 일:"


def test_r1_user_tool_counts_as_other_tool(tmp_path, monkeypatch):
    install(spec("echo-words"), read_confirmed=True, config=tools_config())
    r = Rig2C(tmp_path, monkeypatch, [use("echo-words", {"text": "안녕"}), text_response("끝")], config=tools_config())
    r.say("echo-words 도구로 안녕을 출력해 줘")
    lines = [line for resp in r.rig.sink.responses for line in resp.text.splitlines() if line.startswith(RECEIPT)]
    assert lines == [f"{RECEIPT} 그 밖의 도구 1회(성공 1, 실패 0)"]  # 명령 칸도, "파일 변경 없음"도 아니다
    assert "echo-words" not in lines[0]
