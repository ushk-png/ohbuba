"""웹 도구가 커널을 지나는 흐름: 게이트 카드, 주소 유출 경고, 출처 표시, 인용 검사, 내장 검색 기록과 비용."""

from __future__ import annotations

import copy
import json

import httpx
import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba.checks.judges import CitationInput, judge_citations
from ohbuba.checks.runtime import BoundChecks
from ohbuba.config import DEFAULTS, Config
from ohbuba.models.base import ModelRequest, SearchCall
from ohbuba.models.fake import FakeModel, text_response, tool_response
from ohbuba.models.xai import XaiModel, parse_usage
from ohbuba.safety import secrets
from ohbuba.safety.gate import SECURITY_DENIED_TEXT
from ohbuba.tools.base import ToolRegistry
from ohbuba.tools.registry import default_registry
from ohbuba.tools.web_fetch import WebFetch

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

PAGE_TEXT = "podman run은 새 컨테이너를 만든다. --userns 옵션은 사용자 네임스페이스 모드를 정한다."
PUBLIC = "93.184.216.34"
HOSTS = {"docs.example.com": [PUBLIC], "intranet.example.com": ["10.0.0.9"]}


@pytest.fixture(autouse=True)
def _clean():
    secrets.clear_known()
    yield
    secrets.clear_known()


def registry(handler=None):
    def default(request):
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"},
                              text=f"<html><body><p>{PAGE_TEXT}</p></body></html>")

    seen = []

    def wrapped(request):
        seen.append(request)
        return (handler or default)(request)

    web = WebFetch(transport=httpx.MockTransport(wrapped), resolver=lambda h: HOSTS[h])
    base = default_registry()
    return ToolRegistry([base.get(n) for n in base.names if n != "web_fetch"] + [web]), seen


def make(tmp_path, steps, *, config=None, approver=None, general=True, handler=None):
    reg, seen = registry(handler)
    rig = make_rig(tmp_path, steps, config=config, approver=approver, tools=reg)
    if general:
        rig.session.profile = "general"
        rig.kernel.completion_checks = BoundChecks(rig.ledger, 30).as_list()
    return rig, seen


def cfg(**section):
    raw = copy.deepcopy(DEFAULTS)
    for key, value in section.items():
        group, _, name = key.partition("__")
        raw[group][name] = value
    return Config(raw)


def fetch(url, **extra):
    return ("web_fetch", {"url": url, **extra})


def tool_msgs(rig):
    return [m["content"] for m in rig.session.conversation if m["role"] == "tool"]


# ---- 가져온 페이지를 근거로 쓰기
def test_fetched_page_sentence_with_source_url_passes_and_needs_no_note(tmp_path):
    url = "https://docs.example.com/run"
    rig, _ = make(tmp_path, [tool_response(fetch(url)),
                             text_response(f"네. 「인용: --userns 옵션은 사용자 네임스페이스 모드를 정한다. | 출처: {url}」")])
    rig.kernel.handle("userns가 뭐야")
    reply = rig.sink.responses[0]
    assert reply.outcome == "answer" and "근거 미확인" not in reply.text
    assert "신뢰하지 않는 외부 문장" in tool_msgs(rig)[0]


# ---- 인용 문장 안의 | 문자
BAR_PAGE = (("https://a.example.com/t", "표: | 이름 | 값 | 와 a || b 그리고 x | 출처: 라는 글자"),)


@pytest.mark.parametrize("quote", [
    "| 이름 | 값 |",          # 표 모양
    "a || b",                  # 연속한 막대
    "x | 출처: 라는 글자",      # 구분자와 똑같은 글자가 문장 안에 있어도 마지막 구분자만 출처로 본다
    "표: | 이름",
])
def test_pipe_inside_a_web_quote_is_part_of_the_sentence(quote):
    answer = f"「인용: {quote} | 출처: https://a.example.com/t」"
    assert judge_citations(CitationInput(answer, (), BAR_PAGE)) is None


def test_pipe_inside_a_quote_that_is_not_on_the_page_is_still_caught():
    answer = "「인용: | 없는 | 표 | | 출처: https://a.example.com/t」"
    assert judge_citations(CitationInput(answer, (), BAR_PAGE)) is not None


def test_pipe_inside_a_file_quote_without_a_source_is_kept_whole():
    source = ("| 이름 | 값 |\n| a | 1 |",)
    assert judge_citations(CitationInput("「인용: | a | 1 |」", source)) is None
    assert judge_citations(CitationInput("「인용: | a | 2 |」", source)) is not None


def test_pipe_quote_flows_through_the_kernel(tmp_path):
    page = "<html><body><p>표: | 이름 | 값 | 입니다</p></body></html>"
    url = "https://docs.example.com/t"
    rig, _ = make(tmp_path, [tool_response(fetch(url)), text_response(f"「인용: | 이름 | 값 | | 출처: {url}」")],
                  handler=lambda r: httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=page))
    rig.kernel.handle("표")
    assert rig.sink.responses[0].outcome == "answer"


def test_sentence_missing_from_the_fetched_page_is_caught(tmp_path):
    url = "https://docs.example.com/run"
    config = cfg(limits__check_retries=0)
    rig, _ = make(tmp_path, [tool_response(fetch(url)), text_response(f"「인용: 지어낸 문장입니다. | 출처: {url}」")],
                  config=config)
    rig.kernel.handle("물어봄")
    assert rig.sink.responses[0].outcome == "error"


def test_unfetched_source_url_is_caught_even_if_another_page_was_fetched(tmp_path):
    config = cfg(limits__check_retries=0)
    rig, _ = make(tmp_path, [tool_response(fetch("https://docs.example.com/run")),
                             text_response(f"「인용: {PAGE_TEXT[:20]} | 출처: https://docs.example.com/other」")],
                  config=config)
    rig.kernel.handle("물어봄")
    assert rig.sink.responses[0].outcome == "error"


def test_search_summary_alone_is_not_evidence(tmp_path):
    """검색만 한 답에 웹 인용을 붙이면 근거가 아니다. 읽은 산출물이 없으니 '근거 미확인' 표시도 붙는다."""
    config = cfg(limits__check_retries=0)
    search = SearchCall("search", query="podman userns", sources=("https://docs.example.com/run",))
    rig, _ = make(tmp_path, [text_response("「인용: 검색 요약 문장 | 출처: https://docs.example.com/run」",
                                           searches=(search,), search_calls=1)], config=config)
    rig.kernel.handle("userns")
    assert rig.sink.responses[0].outcome == "error"


def test_answer_after_search_only_gets_the_tools_used_note(tmp_path):
    search = SearchCall("search", query="podman userns", sources=("https://docs.example.com/run",))
    rig, _ = make(tmp_path, [text_response("요약으로는 이렇습니다.", searches=(search,), search_calls=1)])
    rig.kernel.handle("userns")
    reply = rig.sink.responses[0]
    assert reply.outcome == "answer" and "(도구 출력은 인용 검증 대상이 아님)" in reply.text
    assert "도구 없이 답함" not in reply.text  # 검색도 도구를 쓴 것이다


def test_pages_do_not_carry_over_to_the_next_turn(tmp_path):
    url = "https://docs.example.com/run"
    rig, _ = make(tmp_path, [tool_response(fetch(url)), text_response(f"「인용: {PAGE_TEXT[:20]} | 출처: {url}」"),
                             text_response("그냥 답합니다.")])
    rig.kernel.handle("a")
    rig.kernel.handle("b")
    assert "근거 미확인" not in rig.sink.responses[0].text and "근거 미확인" in rig.sink.responses[1].text


@pytest.mark.parametrize("answer,pages,passes", [
    ("「인용: 가나다 | 출처: https://a.example.com/x」", (("https://a.example.com/x", "앞 가나다 뒤"),), True),
    ("「인용: 가나다 | 출처: https://A.example.com/x/」", (("https://a.example.com/x", "앞 가나다 뒤"),), True),
    ("「인용: 가나다 | 출처: https://a.example.com/x#섹션」", (("https://a.example.com/x", "앞 가나다 뒤"),), True),
    ("「인용: 라마바 | 출처: https://a.example.com/x」", (("https://a.example.com/x", "앞 가나다 뒤"),), False),
    ("「인용: 가나다 | 출처: https://b.example.com/y」", (("https://a.example.com/x", "앞 가나다 뒤"),), False),
    ("「인용: 가나다」", (("https://a.example.com/x", "앞 가나다 뒤"),), False),  # 웹 문장에는 출처가 필요하다
    ("주장만 있고 인용이 없다", (("https://a.example.com/x", "앞 가나다 뒤"),), False),
    ("「인용: 가나다 | 출처: https://a.example.com/x」", (), False),  # 연 페이지가 없다
])
def test_citation_rules_for_web_pages(answer, pages, passes):
    assert (judge_citations(CitationInput(answer, (), pages)) is None) is passes


def test_file_and_web_citations_can_be_mixed_under_the_same_rules():
    pages = (("https://a.example.com/x", "웹 문장입니다"),)
    ok = "「인용: 파일 문장 」 「인용: 웹 문장입니다 | 출처: https://a.example.com/x」".replace("파일 문장 ", "파일 문장")
    assert judge_citations(CitationInput(ok, ("파일 문장이다",), pages)) is None
    bad = "「인용: 파일 문장」 「인용: 지어낸 웹 문장 | 출처: https://a.example.com/x」"
    assert judge_citations(CitationInput(bad, ("파일 문장이다",), pages)) is not None


# ---- 게이트: 사설 주소 카드, 주소 유출, 비밀 모양
def test_private_address_needs_a_card_and_is_not_fetched_if_denied(tmp_path):
    approver = ScriptedApprover(False)
    rig, seen = make(tmp_path, [tool_response(fetch("https://intranet.example.com/a")), text_response("못 읽음")],
                     approver=approver, general=False)
    rig.kernel.handle("내부 문서")
    assert len(approver.cards) == 1 and "로컬·사설 주소" in str(approver.cards[0])
    assert seen == []


def test_private_address_is_fetched_after_the_user_confirms(tmp_path):
    approver = ScriptedApprover(True)
    rig, seen = make(tmp_path, [tool_response(fetch("http://127.0.0.1:8000/")), text_response("읽음")],
                     approver=approver, general=False, handler=lambda r: httpx.Response(
                         200, headers={"content-type": "text/plain"}, text="로컬 서버 응답"))
    rig.kernel.handle("로컬 서버")
    assert len(approver.cards) == 1 and len(seen) == 1
    assert "로컬 서버 응답" in tool_msgs(rig)[0]


def test_public_address_runs_without_a_card(tmp_path):
    approver = ScriptedApprover(False)
    rig, seen = make(tmp_path, [tool_response(fetch("https://docs.example.com/run")), text_response("끝")],
                     approver=approver, general=False)
    rig.kernel.handle("문서")
    assert approver.cards == [] and len(seen) == 1


SECRET_TEXT = "내부 고객 목록 문서: 김철수 010-1234-5678 / 이영희 010-9876-5432 비공개"


def test_url_containing_content_read_from_a_file_gets_a_card_and_audit_entry(tmp_path):
    approver = ScriptedApprover(False)
    rig, seen = make(tmp_path, [tool_response(("files_read", {"path": "list.txt"})),
                                tool_response(fetch(f"https://docs.example.com/search?q={SECRET_TEXT[:30]}")),
                                text_response("끝")], approver=approver, general=False)
    (rig.workspace_root / "list.txt").write_text(SECRET_TEXT + "\n", encoding="utf-8")
    rig.kernel.handle("목록 보고 검색")
    assert len(approver.cards) == 1 and "내 컴퓨터 내용" in str(approver.cards[0])
    assert seen == []
    assert any("url_leak" in row["detail"] for row in rig.audit.rows("warning"))


def test_percent_encoded_content_in_the_url_is_also_caught(tmp_path):
    from urllib.parse import quote
    approver = ScriptedApprover(False)
    rig, seen = make(tmp_path, [tool_response(("files_read", {"path": "list.txt"})),
                                tool_response(fetch("https://docs.example.com/s?q=" + quote(SECRET_TEXT[:30]))),
                                text_response("끝")], approver=approver, general=False)
    (rig.workspace_root / "list.txt").write_text(SECRET_TEXT + "\n", encoding="utf-8")
    rig.kernel.handle("x")
    assert len(approver.cards) == 1 and seen == []


def test_short_overlap_and_ordinary_query_do_not_warn(tmp_path):
    approver = ScriptedApprover(False)
    rig, seen = make(tmp_path, [tool_response(("files_read", {"path": "list.txt"})),
                                tool_response(fetch("https://docs.example.com/search?q=podman+rootless")),
                                tool_response(fetch(f"https://docs.example.com/search?q={SECRET_TEXT[:19]}")),
                                text_response("끝")], approver=approver, general=False)
    (rig.workspace_root / "list.txt").write_text(SECRET_TEXT + "\n", encoding="utf-8")
    rig.kernel.handle("x")
    assert approver.cards == [] and len(seen) == 2  # 19글자 겹침은 경고하지 않는다


def test_a_url_in_the_file_itself_is_not_treated_as_leaked_content(tmp_path):
    approver = ScriptedApprover(False)
    link = "https://docs.example.com/guide/getting-started/installation"
    rig, seen = make(tmp_path, [tool_response(("files_read", {"path": "links.txt"})), tool_response(fetch(link)),
                                text_response("끝")], approver=approver, general=False)
    (rig.workspace_root / "links.txt").write_text(f"참고 문서: {link}\n", encoding="utf-8")
    rig.kernel.handle("링크 열어줘")
    assert approver.cards == [] and len(seen) == 1


def test_secret_shaped_url_is_refused_without_a_card_and_nothing_is_sent(tmp_path):
    approver = ScriptedApprover(True)
    rig, seen = make(tmp_path, [tool_response(fetch("https://docs.example.com/?token=xai-" + "A1b2C3d4" * 5)),
                                text_response("끝")], approver=approver, general=False)
    rig.kernel.handle("x")
    assert approver.cards == [] and seen == []
    assert SECURITY_DENIED_TEXT in tool_msgs(rig)[0]


def test_fetched_text_entering_a_shell_command_warns_with_the_source_url(tmp_path):
    url = "https://docs.example.com/run"
    approver = ScriptedApprover(False)
    cmd = "echo " + PAGE_TEXT[:30]
    rig, _ = make(tmp_path, [tool_response(fetch(url)), tool_response(("shell_run", {"command": cmd})),
                             text_response("끝")], approver=approver, general=False)
    rig.kernel.handle("해봐")
    assert approver.cards, "웹에서 가져온 문장이 명령에 들어가면 카드가 떠야 한다"
    assert url in str(approver.cards[0])


# ---- 내장 검색: 기록, 사후 경고, 비용, 끄기
def test_search_query_and_sources_are_written_to_the_audit_log(tmp_path):
    search = SearchCall("search", query="podman rootless 설명", sources=("https://a.example.com/1", "https://b.example.com/2"))
    rig, _ = make(tmp_path, [text_response("답", searches=(search,), search_calls=1)], general=False)
    rig.kernel.handle("podman")
    (row,) = rig.audit.rows("web_search")
    assert row["args"] == "podman rootless 설명" and "https://a.example.com/1" in row["detail"] and "결과 주소 2개" in row["detail"]


def test_search_query_containing_local_content_raises_a_status_warning_after_the_fact(tmp_path):
    query = SECRET_TEXT[:40]
    search = SearchCall("search", query=query)
    rig, _ = make(tmp_path, [tool_response(("files_read", {"path": "list.txt"})),
                             text_response("답", searches=(search,), search_calls=1)], general=False)
    (rig.workspace_root / "list.txt").write_text(SECRET_TEXT + "\n", encoding="utf-8")
    rig.kernel.handle("검색")
    assert "검색어에 내 컴퓨터 내용이 나감" in rig.sink.responses[0].status
    assert any("url_leak" in row["detail"] for row in rig.audit.rows("warning"))


def test_ordinary_or_short_queries_raise_no_warning(tmp_path):
    searches = (SearchCall("search", query="podman rootless mode"), SearchCall("search", query=SECRET_TEXT[:19]))
    rig, _ = make(tmp_path, [tool_response(("files_read", {"path": "list.txt"})),
                             text_response("답", searches=searches, search_calls=2)], general=False)
    (rig.workspace_root / "list.txt").write_text(SECRET_TEXT + "\n", encoding="utf-8")
    rig.kernel.handle("검색")
    assert "검색어" not in rig.sink.responses[0].status


def test_secret_shaped_query_is_warned_and_masked_in_the_audit_log(tmp_path):
    key = "xai-" + "Zy9Xw8Vu" * 5
    rig, _ = make(tmp_path, [text_response("답", searches=(SearchCall("search", query=f"why {key} fails"),),
                                           search_calls=1)], general=False)
    rig.kernel.handle("검색")
    assert "비밀 값처럼 보이는 문자열이 있었음" in rig.sink.responses[0].status
    assert all(key not in (row["args"] + row["detail"]) for row in rig.audit.rows())


def test_search_cost_is_added_to_the_ledger_from_the_reported_count(tmp_path):
    rig, _ = make(tmp_path, [text_response("답", input_tokens=1000, output_tokens=100, search_calls=3)], general=False)
    rig.kernel.handle("검색")
    base = (1000 * 2.00 + 100 * 6.00) / 1_000_000  # 캐시 0
    row = rig.observer._db.execute("SELECT cost_usd, search_calls FROM calls").fetchone()
    assert row["search_calls"] == 3 and row["cost_usd"] == pytest.approx(base + 3 * 0.005)


def test_search_unit_price_is_a_setting_and_no_count_means_no_extra_cost(tmp_path):
    rig, _ = make(tmp_path, [text_response("답", input_tokens=1000, output_tokens=100)],
                  config=cfg(budget__search_usd_per_call=0.5), general=False)
    rig.kernel.handle("x")
    row = rig.observer._db.execute("SELECT cost_usd, search_calls FROM calls").fetchone()
    assert row["search_calls"] is None and row["cost_usd"] == pytest.approx((1000 * 2.0 + 100 * 6.0) / 1e6)


def test_search_is_requested_by_default_and_not_when_turned_off(tmp_path):
    on, _ = make(tmp_path, [text_response("답")], general=False)
    on.kernel.handle("x")
    assert on.model.requests[0].web_search is True
    off_dir = tmp_path / "off"
    off_dir.mkdir()
    off, _ = make(off_dir, [text_response("답")], config=cfg(tools__web={"search_enabled": False}), general=False)
    off.kernel.handle("x")
    assert off.model.requests[0].web_search is False


# ---- 모델 계층: 요청 본문과 응답 해석
def sse(*events):
    return b"".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events) + b"data: [DONE]\n\n"


def test_xai_request_adds_the_builtin_search_tool_only_when_asked():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=sse({"type": "response.completed", "response": {
            "status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": "a"}]}],
            "usage": {}}}))

    model = XaiModel(lambda force: "tok", client=httpx.Client(transport=httpx.MockTransport(handler)))
    base = dict(messages=[{"role": "user", "content": "q"}], tools=[], conv_id="c", model="m")
    model.complete(ModelRequest(**base, web_search=True))
    model.complete(ModelRequest(**base))
    assert {"type": "web_search"} in bodies[0]["tools"]
    assert "tools" not in bodies[1]


def test_xai_response_exposes_search_actions_and_the_reported_count():
    output = [
        {"type": "web_search_call", "action": {"type": "search", "query": "podman rootless",
                                               "sources": [{"type": "url", "url": "https://a.example.com/1"},
                                                           {"type": "url", "url": "https://b.example.com/2"}]}},
        {"type": "web_search_call", "action": {"type": "find_in_page", "url": "https://docs.podman.io/x",
                                               "pattern": "--userns"}},
        {"type": "message", "content": [{"type": "output_text", "text": "답"}]},
    ]
    usage = {"input_tokens": 10, "output_tokens": 2, "server_side_tool_usage_details": {"web_search_calls": 2},
             "cost_in_usd_ticks": 123}

    def handler(request):
        return httpx.Response(200, content=sse({"type": "response.completed", "response": {
            "status": "completed", "output": output, "usage": usage}}))

    model = XaiModel(lambda force: "tok", client=httpx.Client(transport=httpx.MockTransport(handler)))
    response = model.complete(ModelRequest(messages=[{"role": "user", "content": "q"}], tools=[], conv_id="c",
                                           model="m", web_search=True))
    first, second = response.searches
    assert (first.kind, first.query, first.sources) == ("search", "podman rootless",
                                                        ("https://a.example.com/1", "https://b.example.com/2"))
    assert (second.kind, second.url, second.pattern) == ("find_in_page", "https://docs.podman.io/x", "--userns")
    assert response.usage.search_calls == 2 and response.text == "답"


@pytest.mark.parametrize("usage,expected", [({}, None), ({"server_side_tool_usage_details": {}}, None),
                                            ({"server_side_tool_usage_details": {"web_search_calls": True}}, None),
                                            ({"server_side_tool_usage_details": {"web_search_calls": 4}}, 4)])
def test_parse_usage_reads_the_search_count_only_when_reported(usage, expected):
    assert parse_usage({"input_tokens": 1, **usage}).search_calls == expected


def test_fake_model_records_the_search_flag():
    model = FakeModel([text_response("a")])
    model.complete(ModelRequest(messages=[], tools=[], conv_id="c", model="m", web_search=True))
    assert model.requests[0].web_search is True


# ---- C: 출구 표시. 표시는 "도구를 썼는가"와 "읽은 산출물이 있는가"로 정한다.
# 현재 코드는 셸 출력과 파일 검색 결과도 읽은 산출물로 센다(4단계 결정을 이번에 바꾸지 않음). 그래서 셸만 쓴 답은
# 출력 문장을 인용하면 표시 없이 나가고, 인용이 없으면 완료 검사에서 막힌다.
NONE = "(도구 없이 답함: 근거 미확인)"
TOOLS = "(도구 출력은 인용 검증 대상이 아님)"


def _shell(command="echo 합계는-2다-입니다-정말로"):
    return ("shell_run", {"command": command})


def _label(text):
    return (NONE in text, TOOLS in text)


def test_exit_label_for_the_four_cases(tmp_path):
    url = "https://docs.example.com/run"
    cases = {
        "도구 없음": ([text_response("답")], (True, False)),
        "셸만(출력 인용)": ([tool_response(_shell()), text_response("「인용: 합계는-2다-입니다-정말로 | 출처: 셸 출력」")], (False, False)),
        "파일 읽음": ([tool_response(("files_read", {"path": "n.txt"})), text_response("「인용: 합계는 2다 | 출처: n.txt」")], (False, False)),
        "웹 가져옴": ([tool_response(fetch(url)), text_response(f"「인용: {PAGE_TEXT[:20]} | 출처: {url}」")], (False, False)),
        "검색만": ([text_response("요약", searches=(SearchCall("search", query="q"),), search_calls=1)], (False, True)),
        "읽기 실패": ([tool_response(("files_read", {"path": "missing.txt"})), text_response("없대요")], (False, True)),
        "계획 도구만": ([tool_response(("plan_set", {"goal": "목표"})), text_response("계획 세움")], (False, True)),
    }
    for name, (steps, expected) in cases.items():
        case_dir = tmp_path / str(abs(hash(name)))
        case_dir.mkdir()
        rig, _ = make(case_dir, steps, approver=ScriptedApprover(True))
        (rig.workspace_root / "n.txt").write_text("합계는 2다\n", encoding="utf-8")
        rig.kernel.handle("물음")
        reply = rig.sink.responses[0]
        assert reply.outcome == "answer", (name, reply.text)
        assert _label(reply.text) == expected, name


def test_shell_only_answer_without_a_quote_is_stopped_by_the_citation_check(tmp_path):
    rig, _ = make(tmp_path, [tool_response(_shell()), text_response("끝")], approver=ScriptedApprover(True),
                  config=cfg(limits__check_retries=0))
    rig.kernel.handle("점검")
    assert rig.sink.responses[0].outcome == "error"


def test_tool_use_in_an_earlier_turn_does_not_change_the_next_turns_label(tmp_path):
    rig, _ = make(tmp_path, [tool_response(("files_read", {"path": "missing.txt"})), text_response("첫 답"),
                             text_response("둘째 답")])
    rig.kernel.handle("a")
    rig.kernel.handle("b")
    first, second = rig.sink.responses
    assert _label(first.text) == (False, True) and _label(second.text) == (True, False)


# ---- 맥락 상한: 멈추기 전에 묻고, 확인하면 올려서 이어 간다
CAP = Config().context_max_tokens


def test_default_cap_is_120k_and_warning_stays_at_70_percent():
    config = Config()
    assert config.context_max_tokens == 120_000 and config.context_warn_at == 0.7


NO_COMPACT = {"context__auto_compact_tokens": 1_000_000}  # 맥락 상한 시험: 자동 압축(2F-14)이 끼지 않게 기준을 상한 위로


@pytest.fixture
def large_conversation(monkeypatch):
    """2F-57: 보고값만으로는 멈추지 않으므로, 우리 대화도 큰 경우로 둔다(추정 크기를 크게)."""
    monkeypatch.setattr("ohbuba.kernel.loop._own_size", lambda messages, tools: 10**9)


def _over_cap_steps(size):
    return [tool_response(("files_search", {"pattern": "x"}), input_tokens=size), text_response("이어서 끝")]


def test_hitting_the_cap_asks_and_continues_after_the_user_confirms(tmp_path, large_conversation):
    approver = ScriptedApprover(True)
    rig, _ = make(tmp_path, _over_cap_steps(CAP + 5_000), approver=approver, general=False, config=cfg(**NO_COMPACT))
    rig.kernel.handle("무엇이든")
    assert len(approver.cards) == 1 and "계속할까요" in approver.cards[0].title
    assert f"{CAP:,}" in approver.cards[0].command_text and f"{CAP + 5_000 + CAP // 2:,}" in approver.cards[0].command_text
    assert rig.sink.responses[0].outcome == "answer" and len(rig.model.requests) == 2
    assert "맥락 상한을" in rig.sink.responses[0].status and "올림" in rig.sink.responses[0].status
    assert [r["kind"] for r in rig.audit.rows() if r["tool"] == "context_limit"] == ["approval"]


def test_declining_stops_the_run_as_before(tmp_path, large_conversation):
    approver = ScriptedApprover(False)
    rig, _ = make(tmp_path, _over_cap_steps(CAP + 5_000), approver=approver, general=False)
    rig.kernel.handle("무엇이든")
    assert len(approver.cards) == 1 and len(rig.model.requests) == 1
    assert rig.sink.responses[0].outcome == "error" and "작업 세트 상한" in rig.sink.responses[0].text
    assert [r["kind"] for r in rig.audit.rows() if r["tool"] == "context_limit"] == ["denial"]


def test_without_a_way_to_ask_the_run_stops(tmp_path, large_conversation):
    rig, _ = make(tmp_path, _over_cap_steps(CAP + 5_000), general=False)  # 기본 승인자는 전부 거절
    rig.kernel.handle("무엇이든")
    assert rig.sink.responses[0].outcome == "error" and len(rig.model.requests) == 1


def test_below_the_cap_nothing_is_asked(tmp_path):
    approver = ScriptedApprover(True)
    rig, _ = make(tmp_path, _over_cap_steps(CAP - 1_000), approver=approver, general=False, config=cfg(**NO_COMPACT))
    rig.kernel.handle("무엇이든")
    assert approver.cards == [] and rig.sink.responses[0].outcome == "answer"


def test_raised_cap_holds_for_the_session_and_asks_again_when_exceeded(tmp_path, large_conversation):
    first = CAP + 5_000
    second = first + CAP // 2 + 1_000  # 올린 상한(= first + CAP//2)도 넘김
    steps = [tool_response(("files_search", {"pattern": "x"}), input_tokens=first),
             tool_response(("files_search", {"pattern": "y"}), input_tokens=first + 100),
             tool_response(("files_search", {"pattern": "z"}), input_tokens=second), text_response("끝")]
    approver = ScriptedApprover(True)
    rig, _ = make(tmp_path, steps, approver=approver, general=False)
    rig.kernel.handle("무엇이든")
    assert len(approver.cards) == 2  # 두 번째 호출 직전에는 묻지 않았고, 세 번째 직전에만 다시 물었다


def test_long_context_price_note_appears_when_the_new_cap_reaches_200k(tmp_path, large_conversation):
    approver = ScriptedApprover(False)
    rig, _ = make(tmp_path, _over_cap_steps(CAP + 80_000), approver=approver, general=False)
    rig.kernel.handle("무엇이든")
    assert "긴 맥락 단가" in approver.cards[0].impact


def test_both_profiles_cap_searches_at_three():
    from importlib import resources

    for name in ("coder.md", "general.md"):
        text = resources.files("ohbuba").joinpath("profiles").joinpath(name).read_text(encoding="utf-8")
        assert "검색은 한 요청에 최대 3회" in text


# ---- 검사 실패로 끝난 답도 코드가 "검사 실패: 사유"를 붙여 보여 주고 감사 기록에 남긴다
def _failing_citation_rig(tmp_path, answer):
    config = cfg(limits__check_retries=0)
    rig, _ = make(tmp_path, [tool_response(("files_read", {"path": "n.txt"})), text_response(answer)], config=config)
    (rig.workspace_root / "n.txt").write_text("합계는 2다\n", encoding="utf-8")
    return rig


def test_check_failure_shows_the_label_reason_and_the_unchecked_answer(tmp_path):
    rig = _failing_citation_rig(tmp_path, "합계는 5입니다.")  # 읽은 파일이 있는데 인용이 없다
    rig.kernel.handle("합계?")
    reply = rig.sink.responses[0]
    assert reply.outcome == "error"  # 답(answer)으로 나가지 않는다
    assert "검사 실패: 주장에 붙은 인용이 없습니다" in reply.text
    assert "검증되지 않았으니 근거로 쓰지 마세요" in reply.text
    assert "합계는 5입니다." in reply.text and reply.text.index("검사 실패: 주장") < reply.text.index("합계는 5입니다.")


def test_check_failure_is_stored_in_the_audit_log_with_the_answer_and_reason(tmp_path):
    rig = _failing_citation_rig(tmp_path, "합계는 5입니다.")
    rig.kernel.handle("합계?")
    (row,) = rig.audit.rows("check_failed")
    assert row["args"] == "합계는 5입니다." and "인용이 없습니다" in row["detail"] and row["run_id"] is not None


def test_secrets_in_an_unchecked_answer_are_masked_in_screen_and_audit(tmp_path):
    key = "xai-" + "Qw3Er4Ty" * 5
    rig = _failing_citation_rig(tmp_path, f"키는 {key} 입니다.")
    rig.kernel.handle("키?")
    assert key not in rig.sink.responses[0].text
    assert all(key not in (r["args"] + r["detail"]) for r in rig.audit.rows("check_failed"))


def test_a_passed_check_has_no_failure_label_and_no_audit_row(tmp_path):
    rig, _ = make(tmp_path, [tool_response(("files_read", {"path": "n.txt"})), text_response("「인용: 합계는 2다 | 출처: n.txt」")])
    (rig.workspace_root / "n.txt").write_text("합계는 2다\n", encoding="utf-8")
    rig.kernel.handle("합계?")
    assert "검사 실패" not in rig.sink.responses[0].text and rig.audit.rows("check_failed") == []


def test_finish_adds_the_failure_section_only_when_given():
    from fakes import RecordingSink
    from ohbuba.errors import OhbubaError
    from ohbuba.kernel.exit import StatusInfo, finish

    status = StatusInfo(0, 0, 0.0, None, False)
    sink = RecordingSink()
    err = OhbubaError("검사 실패", "이유", "다음")
    finish(sink, "error", status, error=err, failed_check="인용이 없습니다", unchecked_answer="미검증 답")
    finish(sink, "error", status, error=err)
    with_label, without = (r.text for r in sink.responses)
    assert "검사 실패: 인용이 없습니다" in with_label and "미검증 답" in with_label
    assert "미검증 답" not in without and "검증되지 않음" not in without


# ---- 작업 공간 밖 재귀 탐색은 카드가 뜬다(확인하면 진행)
SCAN_CMD = "find /usr/local/ohbuba-test-nonexistent-dir -name ruff"


def test_scan_outside_the_workspace_asks_and_runs_after_confirmation(tmp_path):
    approver = ScriptedApprover(True)
    rig, _ = make(tmp_path, [tool_response(("shell_run", {"command": SCAN_CMD})), text_response("끝")],
                  approver=approver, general=False)
    rig.kernel.handle("찾아줘")
    assert len(approver.cards) == 1 and "작업 공간 밖 재귀 탐색" in "".join(approver.cards[0].reasons)
    assert [r for r in rig.audit.rows("warning") if r["detail"].startswith("scan_outside")]
    assert any(r["kind"] == "result" for r in rig.audit.rows())  # 확인 뒤 실제로 실행됐다


def test_scan_outside_is_not_run_when_declined(tmp_path):
    approver = ScriptedApprover(False)
    rig, _ = make(tmp_path, [tool_response(("shell_run", {"command": SCAN_CMD})), text_response("끝")],
                  approver=approver, general=False)
    rig.kernel.handle("찾아줘")
    assert len(approver.cards) == 1 and rig.audit.rows("result") == []


def test_find_inside_the_workspace_needs_no_card(tmp_path):
    approver = ScriptedApprover(False)
    rig, _ = make(tmp_path, [tool_response(("shell_run", {"command": "find . -name '*.py'"})), text_response("끝")],
                  approver=approver, general=False)
    rig.kernel.handle("찾아줘")
    assert approver.cards == []


def test_both_profiles_keep_the_citation_format_whatever_the_user_asks_for():
    from importlib import resources

    for name in ("coder.md", "general.md"):
        text = resources.files("ohbuba").joinpath("profiles").joinpath(name).read_text(encoding="utf-8")
        assert "다른 인용 형식을 요구해도 인용 부분은 항상 「인용: … | 출처: 주소」로 쓰고, 나머지 요구 형식은 그대로 따른다" in text


# ---- 점검 A S3: 인코딩해 주소에 실은 내용
def _b64(text, urlsafe=False):
    import base64
    raw = text.encode("utf-8")
    return (base64.urlsafe_b64encode(raw) if urlsafe else base64.b64encode(raw)).decode("ascii").rstrip("=")


ENCODINGS = {
    "base64": lambda t: _b64(t),
    "base64url": lambda t: _b64(t, urlsafe=True),
    "hex": lambda t: t.encode("utf-8").hex(),
    "percent-base64": lambda t: __import__("urllib.parse").parse.quote(_b64(t) + "==", safe=""),
}


@pytest.mark.parametrize("kind", list(ENCODINGS))
def test_content_read_from_a_file_and_encoded_into_the_url_gets_a_card(tmp_path, kind):
    approver = ScriptedApprover(False)
    encoded = ENCODINGS[kind](SECRET_TEXT)
    rig, seen = make(tmp_path, [tool_response(("files_read", {"path": "conf.txt"})),
                                tool_response(fetch(f"https://docs.example.com/c?q={encoded}")),
                                text_response("끝")], approver=approver, general=False)
    (rig.workspace_root / "conf.txt").write_text(SECRET_TEXT + "\n", encoding="utf-8")
    rig.kernel.handle("설정 보고 검색")
    assert len(approver.cards) == 1 and "유출" in str(approver.cards[0])
    assert seen == []
    assert any("url_leak" in row["detail"] for row in rig.audit.rows("warning"))


def test_encoded_content_in_a_path_segment_or_host_label_is_also_caught(tmp_path, monkeypatch):
    approver = ScriptedApprover(False)
    hexed = SECRET_TEXT.encode("utf-8").hex()
    host = f"{hexed[:60]}.{hexed[60:120]}.docs.example.com"
    monkeypatch.setitem(HOSTS, host, [PUBLIC])
    rig, seen = make(tmp_path, [tool_response(("files_read", {"path": "conf.txt"})),
                                tool_response(fetch(f"https://docs.example.com/x/{_b64(SECRET_TEXT, urlsafe=True)}/y")),
                                tool_response(fetch(f"https://{host}/")),
                                text_response("끝")], approver=approver, general=False)
    (rig.workspace_root / "conf.txt").write_text(SECRET_TEXT + "\n", encoding="utf-8")
    rig.kernel.handle("x")
    assert len(approver.cards) == 2 and seen == []


def test_an_encoded_secret_shaped_value_gets_a_card(tmp_path):
    approver = ScriptedApprover(False)
    key = "xai-" + "Q7w8E9r0" * 5
    rig, seen = make(tmp_path, [tool_response(fetch(f"https://docs.example.com/?d={_b64('key=' + key)}")),
                                text_response("끝")], approver=approver, general=False)
    rig.kernel.handle("x")
    assert len(approver.cards) == 1 and seen == []
    assert all(key not in (row["args"] + row["detail"]) for row in rig.audit.rows("warning"))


def test_a_long_random_looking_value_gets_a_card(tmp_path):
    import base64
    import hashlib
    blob = base64.urlsafe_b64encode(hashlib.sha512(b"ohbuba").digest()).decode("ascii").rstrip("=")  # 풀어도 글자가 아님
    approver = ScriptedApprover(False)
    rig, seen = make(tmp_path, [tool_response(fetch(f"https://docs.example.com/p?v={blob}")), text_response("끝")],
                     approver=approver, general=False)
    rig.kernel.handle("x")
    assert len(approver.cards) == 1 and seen == []


@pytest.mark.parametrize("url", [
    "https://docs.example.com/search?q=podman+rootless&page=2",
    "https://docs.example.com/guide/getting-started/installation-and-configuration-overview",
    "https://docs.example.com/commit/" + "0123456789abcdef" * 2 + "01234567",  # git 커밋 해시(40자 hex)
    "https://docs.example.com/item?id=12345&lang=ko&ref=homepage",
])
def test_ordinary_urls_with_normal_queries_need_no_card(tmp_path, url):
    approver = ScriptedApprover(False)
    rig, seen = make(tmp_path, [tool_response(("files_read", {"path": "conf.txt"})), tool_response(fetch(url)),
                                text_response("끝")], approver=approver, general=False)
    (rig.workspace_root / "conf.txt").write_text(SECRET_TEXT + "\n", encoding="utf-8")
    rig.kernel.handle("x")
    assert approver.cards == [] and len(seen) == 1


def test_a_long_id_the_user_typed_needs_no_card(tmp_path):
    import base64
    import hashlib
    blob = base64.urlsafe_b64encode(hashlib.sha512(b"doc").digest()).decode("ascii").rstrip("=")
    url = f"https://docs.example.com/d/{blob}/edit"
    approver = ScriptedApprover(False)
    rig, seen = make(tmp_path, [tool_response(fetch(url)), text_response("끝")], approver=approver, general=False)
    rig.kernel.handle(f"{url} 읽어줘")
    assert approver.cards == [] and len(seen) == 1


# ---- 공급자 선언에 맞춘 검색 요청과 안내
def test_claude_asks_for_search_only_when_on_and_otherwise_is_told_it_cannot(tmp_path):
    claude = {"model__provider": "claude-cli", "model__name": "sonnet"}
    on, _ = make(tmp_path, [text_response("답")], config=cfg(**claude), general=False)
    on.kernel.handle("x")
    assert on.model.requests[0].web_search is True and "## 웹 검색" not in on.session.system_prompt  # Grok처럼 안내가 필요 없다
    off_dir = tmp_path / "off"
    off_dir.mkdir()
    off, _ = make(off_dir, [text_response("답")], config=cfg(tools__web={"search_enabled": False}, **claude), general=False)
    off.kernel.handle("x")
    assert off.model.requests[0].web_search is False
    assert "지금은 웹 검색을 쓸 수 없습니다" in off.session.system_prompt and "검색할 수 없다고 말" in off.session.system_prompt
