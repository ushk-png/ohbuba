"""금지 해제는 분명하게 푸는 말일 때만. 부정·물음·전하는 말·따옴표·"나중에"는 금지를 유지한다(병행 시험 H-4)."""
from __future__ import annotations

import pytest

from fakes import make_rig
from ohbuba.kernel import prohibit
from ohbuba.models.fake import text_response, tool_response

NOT_RELEASE = [
    "memo.txt 고쳐도 돼?", "memo.txt 수정해도 될까", "memo.txt 고치면 안 돼", "memo.txt 고쳐도 되는지 알려 줘",
    "동료가 memo.txt 고쳐도 돼 라고 했어", "\"memo.txt 고쳐도 돼\"라는 문장을 번역해 줘",
    "memo.txt에 있는 함수를 참고해서 report.py 고쳐 줘", "memo.txt를 보고 README를 수정해",
    "memo.txt는 나중에 고쳐도 돼 지금은 말고", "memo.txt 고쳐도 되면 내가 말할게", "memo.txt 고쳐야 할 수도 있어",
    "memo.txt 수정해 달라는 요청이 있었어", "아직 memo.txt 고치라고 안 했어", "memo.txt 고쳐 줄 필요 없어",
    "memo.txt 수정해 놓은 거 되돌려 줘", "memo.txt 고쳐 쓴 사람이 누구야", "memo.txt 바꿔 말하면 뭐야",
    "if I say you can edit memo.txt, ask me first", "don't think you can edit memo.txt", "other.txt 고쳐도 돼",
    "memo.txt 고쳐도 돼 라고 말하기 전까지는 손대지 마", "이제 고쳐도 되는 파일 목록 알려 줘",
    "memo.txt 고쳐 준다고 했잖아, 하지 마", "금지 해제하는 방법이 뭐야", "금지 풀지 마",
    # 같은 종류의 다른 말
    "금지 풀면 안 돼", "금지를 해제할까", "금지 취소하지 마", "이따가 memo.txt 고쳐도 돼", "memo.txt 고쳐 줘야 할 것 같아",
    "you can edit memo.txt later", "\"금지 풀어 줘\"라고 쓰여 있어", "'memo.txt 고쳐 줘'를 영어로",
]
CLEAR = [
    "memo.txt 고쳐도 돼", "memo.txt 수정해도 됩니다", "memo.txt 바꿔도 괜찮아", "memo.txt 건드려도 돼", "memo.txt 금지 해제",
    "memo.txt 금지 풀어 줘", "이제 memo.txt 고쳐", "memo.txt 이제 고쳐 줘", "금지 풀게", "금지는 취소할게", "이제 수정해도 좋아",
    "memo.txt 수정해", "memo.txt를 고쳐 주세요", "memo.txt 좀 손봐", "memo.txt 다시 수정해", "you can edit memo.txt now",
    "it's okay to modify memo.txt", "go ahead and change memo.txt", "lift the ban", "please update memo.txt",
    "memo.txt에 한 줄 추가해 줘", "memo.txt에다가 날짜를 넣어 줘", "in memo.txt, add a line", "add a line to memo.txt",
    "memo.txt 바꿔줘", "memo.txt 고쳐도돼요", "`memo.txt` 고쳐 줘", "memo.txt 고쳐도 돼. 결과 알려 줘",
    "금지 풀어 줘, 그리고 정리해", "memo.txt 고쳐 줄래?", "memo.txt 고쳐두 돼", "memo.txt 수정해도 댐",
]


def _freed(text):
    return prohibit.releases(text, prohibit.extract("memo.txt는 건드리지 마"))


@pytest.mark.parametrize("text", NOT_RELEASE)
def test_keeps_the_ban(text):
    assert _freed(text)[0] == []


@pytest.mark.parametrize("text", CLEAR)
def test_clear_words_release(text):
    assert _freed(text)[0]


@pytest.mark.parametrize("text", ["금지 풀지 마", "memo.txt 수정해도 될까", "memo.txt 고쳐 줄 필요 없어",
                                  "동료가 memo.txt 고쳐도 돼 라고 했어", "memo.txt는 나중에 고쳐도 돼 지금은 말고"])
def test_an_unclear_release_is_asked_about(text):
    assert _freed(text) == ([], True)


@pytest.mark.parametrize("text", ["memo.txt는 건드리지 마", "결과 알려 줘", "other.txt 고쳐도 돼"])
def test_unrelated_words_are_not_asked_about(text):
    assert _freed(text) == ([], False)


def test_the_file_stays_and_the_user_is_told(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "memo.txt").write_text("a\n")
    call = tool_response(("files_edit", {"path": "memo.txt", "start_line": 1, "end_line": 1, "old_text": "a\n",
                                         "new_text": "b\n"}))
    rig = make_rig(tmp_path, [text_response("알겠습니다"), call, text_response("끝"), text_response("끝")])
    rig.kernel.handle("memo.txt는 건드리지 마")
    rig.kernel.handle("금지 풀지 마")
    assert (ws / "memo.txt").read_text() == "a\n"
    assert "금지를 그대로" in rig.sink.responses[-1].text
