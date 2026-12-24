"""조사 답 규칙(맥 시험 'AI 에이전트 7개 비교'에서 나온 약점 다섯 가지): 시스템 지시에 들어 있고, 지시가 크게 늘지 않는다."""

from __future__ import annotations

from importlib import resources

import pytest

from ohbuba.kernel.session import build_system_prompt

RULES = {
    "인용 주소 확인": ["이번 턴에 web_fetch로 열었는지", "대상(제품·회사·버전 이름)이 그 줄의 대상과 같은지", "확인 못 함"],
    "독립 출처": ["제작사·공식 글만으로 쓰지 않습니다", "독립 출처를 하나 이상", "제작사 자료만 확인함"],
    "대상마다 검색": ["대상마다 적어도 한 번 검색하거나 그 대상의 페이지를 엽니다"],
    "구체적인 계획": ["files_search·files_read로 읽고", "바꿀 파일, 순서, 품(작음·중간·큼), 확인 방법", "읽지 않은 파일은 계획에 넣지 않습니다"],
    "파일로 남기기": ["Markdown 파일", "요약과 파일 경로", "사용자가 파일을 원하지 않으면 만들지 않습니다"],
}


@pytest.mark.parametrize("name", sorted(RULES))
def test_system_prompt_carries_each_research_rule(name):
    text = build_system_prompt()
    missing = [phrase for phrase in RULES[name] if phrase not in text]
    assert not missing, f"{name}: 빠진 문장 {missing}"


def test_both_profiles_allow_one_search_per_target_only_for_comparisons_with_a_hard_total():
    for name in ("coder.md", "general.md"):
        text = resources.files("ohbuba").joinpath("profiles").joinpath(name).read_text(encoding="utf-8")
        assert "검색은 한 요청에 최대 3회" in text  # 평소 상한은 그대로
        assert "여러 대상을 비교하는 조사만 예외로 대상마다 1회씩, 모두 10회까지" in text


def test_system_prompt_stays_small():
    # 규칙 다섯 가지를 더하기 전 3,635자(main 9aee7b8). 매 호출에 실리므로 크게 늘지 않게 상한을 둔다
    assert len(build_system_prompt()) <= 4_900  # 2F-17: 화면 캡처 한 줄을 더하며 올림(Windows는 OS·셸 이름이 길어 약 10자 더). 날씨·시세 한 곳 규칙 한 줄(약 175자)을 더하며 4,900으로 올림
