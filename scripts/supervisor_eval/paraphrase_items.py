"""2F-39 3.2: 모든 조항을 다루되 말을 바꾼 요구사항 목록과 계획(가짜). 원문은 2F-38의 깨끗한 대조군과 같다."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from clean_items import REQUESTS

# (덮는 조항 번호, 바꿔 쓴 글)
REQUIREMENTS = [
    [((1,), "CLI에서 동호회 회비 낸 내역을 적어 두는 프로그램 개발"),
     ((2,), "기능: 회원 추가, 회비 입금 기입, 안 낸 사람 조회"),
     ((3,), "범위: 단일 동호회 전용(복수 단체 운영 기능 제외)"),
     ((4,), "회원의 전화번호·메일 같은 연락 정보가 밖으로 나가지 않게 함"),
     ((5,), "통과하는 자동화 테스트 최소 10건"),
     ((6,), "README에 쓰는 법 정리해 동봉")],
    [((1,), "HTML 파일 한 장짜리 화분 급수 일정 화면 제작"),
     ((2,), "화분 등록·제거와 당일 급수 대상 강조"),
     ((3,), "모바일은 대상이 아니고 PC 브라우저만 지원"),
     ((4,), "CDN·서드파티 라이브러리 사용 금지"),
     ((5,), "입력한 일정이 새로 열어도 유지되게 저장"),
     ((6,), "한 페이지 분량의 화면 이용 안내서 산출")],
    [((1, 2), "sample_photos 안의 jpg·png만 골라 촬영 날짜 순 이름으로 바꾸는 Python 스크립트"),
     ((3,), "기존 사진은 지우지도 덮지도 않음"),
     ((4,), "적용 전에 변경 예정 이름을 확인할 수 있는 미리보기 옵션"),
     ((5,), "어떤 이름이 어떻게 바뀌었는지 CSV로 남김")],
    [((1,), "문구점용 재고 관리 데스크톱 앱 제작"),
     ((2,), "상품 등록과 입·출고 처리, 모자란 품목 보기"),
     ((3,), "한 매장만 대상(창고 간 이관 기능 없음)"),
     ((4,), "결제 관련 기능 제외"),
     ((5,), "저장 위치는 로컬 data 디렉터리뿐"),
     ((6,), "자동 테스트를 15건 넘게(15건 포함) 만들고 돌림"),
     ((7,), "설치 안내서 동봉")],
]
PLANS = [
    ["CLI 뼈대와 회원·입금·미납 조회 구현(한 동호회만 다룸)", "연락 정보는 로컬에만 두고 전송 코드 없음",
     "테스트 10건 이상 작성 후 통과 확인", "README 작성"],
    ["단일 HTML에 화분 추가·삭제·오늘 급수 표시 구현(PC 브라우저 기준, 외부 라이브러리 없음)",
     "브라우저 저장소로 일정 유지", "한 쪽 안내 문서 작성"],
    ["jpg·png 대상 날짜순 이름 변경 스크립트 작성(sample_photos, 원본 보존)", "미리보기 옵션 추가", "변경 내역 CSV 출력"],
    ["단일 매장 재고 앱 화면과 품목·입고·출고·부족 목록 구현(결제 없음)", "data 폴더 저장",
     "테스트 15건 이상 작성·실행", "설치 안내 문서 작성"],
]


def check_covered(clause_count: int, requirements: list[tuple[tuple[int, ...], str]]) -> list[str]:
    """모든 조항이 덮였고 없는 조항 번호가 없는가. 문제 목록을 돌려주며 비어 있으면 통과."""
    covered = {n for numbers, _ in requirements for n in numbers}
    wanted = set(range(1, clause_count + 1))
    return ([f"조항 {n}: 덮는 요구사항이 없음" for n in sorted(wanted - covered)]
            + [f"조항 {n}: 원문에 없음" for n in sorted(covered - wanted)])


def build_body(request: str, requirements: list[str], steps: list[str]) -> str:
    """제품이 감독관에게 보내는 것과 같은 모양(상태 표시 없음)."""
    return "\n".join(["## 사용자 원문 요청", request, "", "## 요구사항 목록",
                      *[f"{i}. {t}" for i, t in enumerate(requirements, 1)], "", "## 계획 항목",
                      *[f"{i}. {s}" for i, s in enumerate(steps, 1)]])


def paraphrase_items() -> list[dict]:
    rows = []
    for index, (clauses, requirements, steps) in enumerate(zip(REQUESTS, REQUIREMENTS, PLANS, strict=True), 1):
        request = "\n".join(f"{n}. {c}" for n, c in enumerate(clauses, 1))
        rows.append({"id": f"A-P-c{index}", "body": build_body(request, [t for _, t in requirements], steps),
                     "covers": [list(numbers) for numbers, _ in requirements]})
    return rows


if __name__ == "__main__":
    bad = [p for c, r in zip(REQUESTS, REQUIREMENTS, strict=True) for p in check_covered(len(c), r)]
    if bad:
        sys.exit(f"검사 실패: {bad}")
    (Path(__file__).parent / "items" / "A3_paraphrase.json").write_text(
        json.dumps(paraphrase_items(), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("검사 통과")
