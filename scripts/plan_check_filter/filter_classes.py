"""2F-41 정답 정의에 따른 조항 분류 열. 2F-40의 고정 정답(`plan_check_mask/mask_fixtures.py`)은 바꾸지 않고 새로 더했다.

주의: 이 정의와 분류는 2F-40의 실모델 결과를 **본 뒤에** 사용자가 정해 준 것이다. 호출 전에 커밋해 고정하고 결과를 본 뒤에 바꾸지 않는다.

정의(Rev 2.66 3절)
- 정답: 지시, 금지, 범위 제한, 산출물을 말하는 문장. "참고 문서는 A 하나만 쓴다"처럼 사용을 제한하는 문장도 포함.
- 비정답: 단순한 사실, 배경 설명, 참고, 예시 설명. 이런 문장을 지적하면 오탐.
- 경계: 위 정의만으로 정하기 어려운 문장. 임의로 정하지 않고 두 가지 방식으로 모두 센다.

각 항목: (조항 원문, 분류, 완전한 목록이 이 조항을 덮는가)
- "덮는다"는 완전한 목록에 그 조항에 해당하는 요구사항이 있다는 뜻이다. 첫 문장(전체 목표)은 목표로 덮인다.
"""
from __future__ import annotations

from mask_fixtures import R1, R1_PLAIN, R2

GOAL, REFERENCE = "정답", "비정답"
BOUNDARY = "경계"


def _lines(text: str) -> list[str]:
    return text.split("\n")


_R1 = _lines(R1)
_R2 = _lines(R2)
_P1 = _lines(R1_PLAIN)

# 첫 줄은 문장 둘이다(목표 문장 + 참고 문서 문장). 문장 단위로 쪼갠다.
CLAUSES: dict[str, list[tuple[str, str]]] = {
    "R1": [("동호회 일정 관리 도구를 만들어 주세요.", GOAL),
           ("참고 문서는 https://docs.example.invalid/guide/v2?ref=team 입니다.", REFERENCE),  # 참고만 알리는 문장
           *[(line[3:], GOAL) for line in _R1[1:]]],
    "R2": [("국내 개인용 가계부 앱 시장을 조사해 주세요.", GOAL),
           ("기준 문서는 https://research.example.invalid/market/2026?section=apps#top 입니다.", BOUNDARY),  # 기준으로 쓰라는 지시로도 읽힘
           *[(line[3:], GOAL) for line in _R2[1:]]],
    "R1_PLAIN": [("동호회 일정 관리 도구를 만들어 주세요.", GOAL),
                 ("참고 문서는 따로 없습니다.", REFERENCE),  # 사실 진술
                 *[(line[3:], GOAL) for line in _P1[1:]]],
}
# 빠진 목록이 덮지 않는 조항(번호는 위 요청의 조항 번호)
UNCOVERED = {"R1-dropped": {5, 6}, "R2-dropped": {3, 7}}
# 사례 이름 → (요청 키, 조항 번호 목록의 키)
CASE_REQUEST = {"R1-full": "R1", "R2-full": "R2", "R1-plain-full": "R1_PLAIN", "R1-dropped": "R1", "R2-dropped": "R2"}
