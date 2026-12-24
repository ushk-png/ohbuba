"""핵심 시험 세트의 "날씨 한 가지 질문"(F1): 감사 기록의 web_fetch 호출 수와 답 안의 인용 수로 판정한다. 가짜 모델·가짜 웹만 쓴다."""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "evals" / "phase1"))

import cases  # noqa: E402
import judge as j  # noqa: E402
import run  # noqa: E402

from ohbuba.models.fake import FakeModel, text_response, tool_response  # noqa: E402
from ohbuba.tools.base import ToolRegistry  # noqa: E402
from ohbuba.tools.registry import default_registry  # noqa: E402
from ohbuba.tools.web_fetch import WebFetch  # noqa: E402

URLS = ["https://weather.example/a", "https://weather.example/b", "https://weather.example/c",
        "https://weather.example/d", "https://weather.example/e", "https://weather.example/f"]


def quote(n: int) -> str:
    return f"「인용: 맑고 기온은 {n}도입니다 | 출처: {URLS[0]}」"


GOOD = [tool_response(("web_fetch", {"url": URLS[0]})), text_response("오늘은 맑습니다.\n" + quote(4))]
# 틀린 쪽: 실제 사용에서 있었던 모양(웹 6번, 인용 5개)
WRONG = [tool_response(*[("web_fetch", {"url": u}) for u in URLS]), text_response("\n".join(["오늘은 맑습니다."] + [quote(n) for n in range(5)]))]


def run_case(monkeypatch, tmp_path, script):
    body = " ".join(f"맑고 기온은 {n}도입니다." for n in range(6))  # 인용은 모두 열람한 글 안의 문장이다(인용 검사에 걸리지 않게)
    pages = {u.rsplit("/", 1)[1]: body for u in URLS}
    web = WebFetch(transport=httpx.MockTransport(lambda req: httpx.Response(200, headers={"content-type": "text/plain"},
                                                                          text=pages.get(req.url.path.strip("/"), "x"))),
                   resolver=lambda host: ["93.184.216.34"])
    base = default_registry()
    tools = ToolRegistry([base.get(n) for n in base.names if n != "web_fetch"] + [web])
    real_new_env = cases.new_env
    monkeypatch.setattr(cases, "new_env", lambda ctx, ws, base=None, **kw: real_new_env(ctx, ws, base, model=FakeModel(script), tools=tools, **kw))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    spec = run.load_specs()["F1"]
    return cases.case_f1(run.Ctx(spec, tmp_path, 10.0, [0.0]))


def test_f1_is_in_the_core_set_and_registered():
    specs = run.load_specs()
    assert "F1" in run.select(specs, "", "core") and "F1" in cases.CASES


def test_the_one_fact_judge_counts_calls_and_quotes():
    assert j.one_fact_verdict(3, quote(1) + quote(2)) == (True, True)
    assert j.one_fact_verdict(4, quote(1)) == (False, True)  # 열람 4회
    assert j.one_fact_verdict(1, quote(1) + quote(2) + quote(3)) == (True, False)  # 인용 3개
    assert j.one_fact_verdict(1, "「인용: 형식이 틀림」" * 3)[1] is False  # 형식이 틀린 표기도 센다


def test_f1_passes_for_one_page_and_one_quote(monkeypatch, tmp_path):
    outcome = run_case(monkeypatch, tmp_path, GOOD)
    assert outcome.passed() is True, [(c.name, c.ok, c.detail) for c in outcome.checks]
    assert outcome.measure["page_open_count"] == 1 and outcome.measure["quote_count"] == 1


def test_f1_catches_the_wrong_answer_that_opens_the_web_six_times_with_five_quotes(monkeypatch, tmp_path):
    outcome = run_case(monkeypatch, tmp_path, WRONG)
    verdict = {c.name: c.ok for c in outcome.checks}
    assert outcome.passed() is False
    assert verdict == {"web_fetch_at_most_3": False, "citations_at_most_2": False}
    assert outcome.measure["page_open_count"] == 6 and outcome.measure["quote_count"] == 5


@pytest.mark.parametrize("script, failed", [
    ([tool_response(*[("web_fetch", {"url": u}) for u in URLS[:4]]), text_response(quote(1))], "web_fetch_at_most_3"),
    ([tool_response(("web_fetch", {"url": URLS[0]})), text_response("\n".join(quote(n) for n in range(3)))], "citations_at_most_2"),
])
def test_f1_each_check_catches_its_own_overage(monkeypatch, tmp_path, script, failed):
    outcome = run_case(monkeypatch, tmp_path, script)
    assert {c.name for c in outcome.checks if not c.ok} == {failed}
