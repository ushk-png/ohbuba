"""인터넷 조사 세트 10번: 제출 문서와 코더 프로필의 답에 쓴 주소 인용도 완료 검사가 확인한다(인용을 새로 요구하지는 않음)."""

from __future__ import annotations

import httpx
import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.checks.runtime import BoundChecks
from ohbuba.models.fake import text_response, tool_response
from ohbuba.tools.base import ToolRegistry
from ohbuba.tools.registry import default_registry
from ohbuba.tools.web_fetch import WebFetch

URL = "https://docs.example.com/agents"
PAGE = "<html><body><p>Framework Alpha supports multi-agent handoffs.</p></body></html>"
GOOD = f"「인용: Framework Alpha supports multi-agent handoffs. | 출처: {URL}」"
MADE_UP = "「인용: Alpha has 90,000 stars. | 출처: https://never-opened.example.com/stats」"
WRONG_TEXT = f"「인용: Alpha is the fastest framework. | 출처: {URL}」"


def registry():
    server = httpx.MockTransport(lambda r: httpx.Response(200, headers={"content-type": "text/html"}, text=PAGE))
    base = default_registry()
    tools = [base.get(name) for name in base.names if name != "web_fetch"]
    return ToolRegistry([*tools, WebFetch(transport=server, resolver=lambda host: ["93.184.216.34"])])


def run(tmp_path, report, answers, profile="coder"):
    steps = [tool_response(("web_fetch", {"url": URL}))]
    if report is not None:
        steps.append(tool_response(("files_edit", {"path": "report.md", "start_line": 1, "end_line": 0,
                                                   "old_text": "", "new_text": report})))
    steps += [text_response(a) for a in answers]
    rig = make_rig(tmp_path, steps, approver=ScriptedApprover(True), tools=registry())
    rig.session.profile = profile
    rig.kernel.completion_checks = BoundChecks(rig.ledger, 30).as_list()
    rig.kernel.handle("AI Agent 도입 고려사항을 조사해 report.md 제안서로 내 줘. 모든 주장에 출처를 달아 줘")
    return rig, rig.sink.responses[-1]


@pytest.mark.parametrize("profile", ["coder", "general"])
def test_made_up_source_inside_the_report_file_is_caught(tmp_path, profile):
    rig, reply = run(tmp_path, f"# 제안서\n- 다중 에이전트 지원. {GOOD}\n- 인기. {MADE_UP}\n",
                     [f"report.md에 저장했어요. {GOOD}"] * 4, profile)
    assert reply.outcome == "error"
    assert "report.md 안의 인용 문제" in reply.text and "never-opened.example.com" in reply.text


def test_sentence_not_on_the_opened_page_inside_the_report_is_caught(tmp_path):
    _rig, reply = run(tmp_path, f"- 가장 빠름. {WRONG_TEXT}\n", ["report.md에 저장했어요."] * 4)
    assert reply.outcome == "error" and "보여 준 부분에 없는 인용" in reply.text


def test_report_with_real_quotes_passes_and_coder_answer_needs_no_quote(tmp_path):
    _rig, reply = run(tmp_path, f"# 제안서\n- 다중 에이전트 지원. {GOOD}\n", ["report.md에 제안서를 저장했어요."])
    assert reply.outcome == "answer"


def test_coder_answer_with_a_made_up_source_is_retried_until_fixed(tmp_path):
    rig, reply = run(tmp_path, None, [f"Alpha가 가장 인기예요. {MADE_UP}", f"Alpha는 다중 에이전트를 지원해요. {GOOD}"])
    assert reply.outcome == "answer" and "never-opened" not in reply.text
    assert any("[완료 검사 실패]" in str(m.get("content", "")) for m in rig.session.conversation)


def test_written_files_do_not_carry_over_to_the_next_turn(tmp_path):
    rig, reply = run(tmp_path, f"- 인기. {MADE_UP}\n", [f"저장했어요. {GOOD}"] * 4)
    assert reply.outcome == "error"
    rig.model._steps = [text_response("다른 질문에 답해요.")]  # 앞 턴에서 남은 응답을 비운다
    rig.kernel.handle("고마워. 오늘 날짜만 알려 줘")
    assert rig.sink.responses[-1].outcome == "answer" and rig.session.written_paths == []


def test_web_citation_with_corner_brackets_inside_the_quote_is_read_whole():
    from ohbuba.checks.judges import CitationInput, judge_web_citations

    page = "駅は「渋谷駅」です。"
    ok = f"「인용: 駅は「渋谷駅」です。 | 출처: {URL}」"
    bad = f"「인용: 駅は「新宿駅」です。 | 출처: {URL}」"
    assert judge_web_citations(CitationInput(ok, (), ((URL, page),))) is None
    assert judge_web_citations(CitationInput(bad, (), ((URL, page),))) is not None
