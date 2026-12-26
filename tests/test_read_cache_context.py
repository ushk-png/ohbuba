"""files_read의 "이미 읽은 내용" 답은 그 내용이 지금 대화에 있을 때만 한다: 새 대화, /정리, 압축 뒤에는 본문을 다시 준다."""
from __future__ import annotations

import pytest

from fakes import make_rig
from gitrepo import make_repo
from ohbuba.kernel.compact import Compactor
from ohbuba.kernel.loop import _RunState
from ohbuba.models.fake import text_response, tool_response

BODY = "".join(f"data line {i:03d} {'x' * 24}\n" for i in range(150))  # 압축 1단계가 줄이는 크기(4096바이트 초과)
SHORT = "one\ntwo\n"


def read(path):
    return tool_response(("files_read", {"path": path}))


def make(tmp_path, steps):
    repo = make_repo(tmp_path / "ws", {"big.txt": BODY, "a.txt": SHORT})
    return make_rig(tmp_path, steps, workspace_root=repo)


def last_tool(rig):
    return [m["content"] for m in rig.session.conversation if m["role"] == "tool"][-1]


def compact(rig, threshold=20_000):
    run = _RunState(run_id=1, started=rig.kernel._clock.monotonic())
    Compactor()._compact(rig.kernel, run, 50_000, threshold)


@pytest.mark.parametrize("start", ["new_conversation", "tidy"])
def test_new_conversation_reads_the_file_again(tmp_path, start):
    rig = make(tmp_path, [read("a.txt"), text_response("끝"), read("a.txt"), text_response("끝")])
    rig.kernel.handle("읽어 줘")
    getattr(rig.kernel, start)()
    rig.kernel.handle("읽어 줘")
    assert "1\tone" in last_tool(rig) and "변경 없음" not in last_tool(rig)


def test_shrunk_result_is_read_again(tmp_path):
    rest = [step for _ in range(6) for step in (tool_response(("files_search", {"pattern": "one"})),)]
    rig = make(tmp_path, [read("big.txt"), *rest, text_response("끝"), read("big.txt"), text_response("끝")])
    rig.kernel.handle("읽어 줘")
    rig.kernel._config.raw["context"]["auto_compact_stage1_min_share"] = 0.0
    compact(rig, 10_000_000)  # 1단계만으로 끝난다
    assert "이전 도구 결과 생략" in next(m["content"] for m in rig.session.conversation if m["role"] == "tool")
    rig.kernel.handle("다시 읽어 줘")
    assert "data line 149" in last_tool(rig) and "변경 없음" not in last_tool(rig)


def test_summarized_result_is_read_again(tmp_path):
    rig = make(tmp_path, [read("a.txt"), tool_response(("files_search", {"pattern": "one"})), text_response("끝"),
                          text_response("요약"), read("a.txt"), text_response("끝")])
    rig.kernel.handle("읽어 줘")
    compact(rig)
    assert not any("1\tone" in str(m.get("content")) for m in rig.session.conversation)
    rig.kernel.handle("다시 읽어 줘")
    assert "1\tone" in last_tool(rig) and "변경 없음" not in last_tool(rig)


def test_compaction_that_removes_nothing_keeps_the_notice(tmp_path):
    rig = make(tmp_path, [read("a.txt"), text_response("끝"), text_response(""), read("a.txt"), text_response("끝")])
    rig.kernel.handle("읽어 줘")
    compact(rig)  # 줄일 결과가 없고 요약도 빈 답: 대화는 그대로
    rig.kernel.handle("다시 읽어 줘")
    assert "변경 없음" in last_tool(rig)
