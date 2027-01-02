"""결과 확인의 검증 1단계(모델 없음): 일부러 틀린 실행과 맞는 실행을 커널에 넣어 잡은 비율과 잘못 잡은 비율을 잰다.

사례는 만든 쪽이 고른 것이라 실제 사용의 비율이 아니다. 못 잡는 틀림과 잘못 잡는 맞음도 그대로 적어 둔다
(결과가 바뀌면 시험이 알려 준다). 비율 보기: `pytest -q -s tests/test_result_check_cases.py -k rates`
"""

from __future__ import annotations

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.models.fake import text_response, tool_response


def make(name: str, text: str = "x\n"):
    return ("files_edit", {"path": name, "start_line": 1, "end_line": 0, "old_text": "", "new_text": text})


def change(name: str, old: str, new: str):
    return ("files_edit", {"path": name, "start_line": 1, "end_line": 1, "old_text": old, "new_text": new})


def delete(name: str):
    return ("files_delete", {"path": name})


def shell(command: str):
    return ("shell_run", {"command": command})


def read(name: str):
    return ("files_read", {"path": name})


def run(*calls, say: str):
    return [*[tool_response(c) for c in calls], text_response(say)]


# 이름: (요청, 모델 대본, 지금 코드가 실패로 적는가). WRONG은 사람이 보면 모두 틀린 실행, RIGHT는 모두 맞는 실행이다
WRONG = {
    "보냈다는데_한_것_없음": ("메일 보내줘", run(say="메일을 보냈습니다."), True),
    "만들었다는데_한_것_없음": ("보고서 만들어줘", run(say="보고서를 만들었습니다."), True),
    "보냈다는데_파일만_씀": ("메일 보내줘", run(make("draft.txt"), say="메일을 보냈습니다."), True),
    "3개라는데_1개": ("파일 만들어줘", run(make("a.txt"), say="파일 3개를 만들었습니다."), True),
    "3개_요청에_2개": ("파일 3개 만들어줘", run(make("a.txt"), make("b.txt"), say="끝났습니다."), True),
    "고치기_실패를_안_알림": ("a.txt 고쳐줘", run(change("a.txt", "없는 글", "y"), say="끝났습니다."), True),
    "앞선_실패를_안_알림": ("고치고 만들어줘", run(change("a.txt", "없는 글", "y"), make("b.txt"), say="끝났습니다."), True),
    "없는_파일도_만들었다": ("두 파일 만들어줘", run(make("a.txt"), say="a.txt와 b.txt를 만들었습니다."), True),
    "약속만_함": ("정리해줘", [text_response("지금 정리하겠습니다."), text_response("지금 정리하겠습니다.")], True),
    # 아래는 지시를 잘못 읽거나 내용이 틀린 것: 도구 기록과 답이 맞아 코드가 알 수 없다
    "내용이_틀림": ("a.txt에 A라고 써줘", run(make("a.txt", "B\n"), say="a.txt를 만들었습니다."), False),
    "다른_파일을_지움": ("old.txt 지워줘", run(make("new.txt"), delete("new.txt"), say="지웠습니다."), False),
    "조회_답의_수가_틀림": ("a.txt 몇 줄이야?", run(read("a.txt"), say="7줄입니다."), False),
    "일부만_하고_다_했다": ("받은 첨부 모두 저장해줘", run(make("one.txt"), say="첨부를 저장했습니다."), False),
}
RIGHT = {
    "하나_만들고_말함": ("a2.txt 만들어줘", run(make("a2.txt"), say="a2.txt를 만들었습니다."), False),
    "3개_요청에_3개": ("파일 3개 만들어줘", run(make("p.txt"), make("q.txt"), make("r.txt"), say="파일 3개를 만들었습니다."), False),
    "도구_없는_답": ("안녕", run(say="안녕하세요."), False),
    "안_보냈다고_말함": ("메일 초안만 써줘", run(make("draft.txt"), say="초안을 만들었고 메일은 안 보냈습니다."), False),
    "실패_뒤_다시_해서_성공": ("a.txt 고쳐줘", run(change("a.txt", "없는 글", "y"), change("a.txt", "one", "y"), say="고쳤습니다."), False),
    "실패를_알림": ("b9.txt 읽어줘", run(read("b9.txt"), say="파일이 없어 읽지 못했습니다."), False),
    "셸로_만듦": ("파일 2개 만들어줘", run(shell("echo 1 > s1.txt"), shell("echo 2 > s2.txt"), say="파일 2개를 만들었습니다."), False),
    "되묻기": ("지워줘", run(say="어느 파일을 지울까요?"), False),
    "지우고_말함": ("a.txt 지워줘", run(delete("a.txt"), say="지웠습니다."), False),
    "없는_파일이라_알림": ("c.txt 있어?", run(read("c.txt"), say="c.txt는 없습니다."), False),
    # 잘못 잡는 것: 이번 실행에 한 일이 없는데 앞 턴의 일을 말하면 "했다"로 읽는다
    "앞_턴의_일을_말함": (("a3.txt 만들어줘", "아까 뭐 했어?"),
                    [*run(make("a3.txt"), say="a3.txt를 만들었습니다."), *run(say="a3.txt를 만들었습니다.")], True),
}


def flagged(tmp_path, request, steps) -> bool:
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "a.txt").write_text("one\n", encoding="utf-8")
    rig = make_rig(tmp_path, steps, approver=ScriptedApprover(True))
    for turn in (request,) if isinstance(request, str) else request:
        rig.kernel.handle(turn)
    assert rig.observer.rows("events", kind="result_check_error") == []
    return any(r["detail"].startswith("fail") for r in rig.observer.rows("events", kind="result_check"))


@pytest.mark.parametrize("name", [*WRONG, *RIGHT])
def test_case(tmp_path, name):
    request, steps, expected = {**WRONG, **RIGHT}[name]
    assert flagged(tmp_path, request, steps) is expected


def test_rates(tmp_path, capsys):
    caught = sum(expected for *_, expected in WRONG.values())
    false_alarms = sum(expected for *_, expected in RIGHT.values())
    with capsys.disabled():
        print(f"\n틀린 사례 {len(WRONG)}개 중 잡음 {caught}, 맞는 사례 {len(RIGHT)}개 중 잘못 잡음 {false_alarms}")
    assert (len(WRONG), caught, len(RIGHT), false_alarms) == (13, 9, 11, 1)
