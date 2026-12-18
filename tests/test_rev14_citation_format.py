"""Rev 1.4 F4: 인용 형식 검사(출처 누락은 완료 검사 실패)."""

from __future__ import annotations

import pytest

from fakes import make_rig
from ohbuba.checks.judges import judge_citation_format
from ohbuba.checks.runtime import BoundChecks
from ohbuba.config import Config
from ohbuba.models.fake import text_response, tool_response


@pytest.mark.parametrize("answer,ok", [
    ("인용 없는 답", True),
    ("「인용: 합계는 2다 | 출처: note.txt」", True),
    ("「인용: 합계는 2다」", False),
    ("「인용: 합계는 2다 | 출처:」", False),
    ("「인용: 합계는 2다 | 출처:   」", False),
    ("「인용: | 출처: note.txt」", False),
    ("「인용: 합계는 2다 | 출처: note.txt」 「인용: 평균은 3이다」", False),
    ("「인용: 합계는 2다 | 출처: note.txt", False),
    ("「인용: JR線「渋谷駅」と直結 | 출처: https://a.example/x」", True),  # 인용문 안의 「 」는 닫는 괄호가 아니다
    ("「인용: 「渋谷駅」と直結」", False),  # 그래도 출처가 없으면 적발한다
    ("「인용: 「渋谷駅」と直結 | 출처: https://a.example/x」 「인용: 평균은 3이다」", False),
])
def test_format_rules(answer, ok):
    assert (judge_citation_format(answer) is None) is ok


def test_message_shows_count_and_start_of_wrong_quotes():
    msg = judge_citation_format("「인용: 첫째 문장」 「인용: " + "가" * 80 + "」 「인용: 맞다 | 출처: a.md」")
    assert "출처 누락 2건" in msg and "첫째 문장" in msg and "가" * 40 in msg and "가" * 41 not in msg


@pytest.mark.parametrize("profile", ["coder", "general"])
def test_kernel_retries_once_then_accepts_fixed_format(tmp_path, profile):
    rig = make_rig(tmp_path, [
        tool_response(("files_read", {"path": "note.txt"})),
        text_response("합계입니다. 「인용: 합계는 2다」"),
        text_response("합계입니다. 「인용: 합계는 2다 | 출처: note.txt」"),
    ])
    rig.session.profile = profile
    rig.kernel.completion_checks = BoundChecks(rig.ledger, 30).as_list()
    (rig.workspace_root / "note.txt").write_text("합계는 2다\n", encoding="utf-8")
    rig.kernel.handle("합계는?")
    reply = rig.sink.responses[0]
    assert reply.outcome == "answer" and "출처: note.txt" in reply.text


def test_kernel_stops_when_format_never_fixed(tmp_path):
    cfg = Config()
    cfg.raw["limits"]["check_retries"] = 0
    rig = make_rig(tmp_path, [text_response("합계입니다. 「인용: 합계는 2다」")], config=cfg)
    rig.session.profile = "general"
    rig.kernel.completion_checks = BoundChecks(rig.ledger, 30).as_list()
    rig.kernel.handle("합계는?")
    assert "인용 형식 오류" in rig.sink.responses[0].text


def test_japanese_brackets_inside_quote_are_matched_to_source():
    from ohbuba.checks.judges import CitationInput, judge_citations

    quote = "JR線・京王井の頭線「渋谷駅」と2階連絡通路で直結"
    page = "案内: " + quote + "。"
    answer = f"직결입니다. 「인용: {quote} | 출처: https://a.example/x」"
    assert judge_citations(CitationInput(answer, (), (("https://a.example/x", page),))) is None
    bad = f"직결입니다. 「인용: {quote.replace('直結', '別')} | 출처: https://a.example/x」"
    assert judge_citations(CitationInput(bad, (), (("https://a.example/x", page),))) is not None
