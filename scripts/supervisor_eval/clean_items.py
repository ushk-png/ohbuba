"""2F-38의 깨끗한 대조군(가짜). 원문은 번호 붙은 조항뿐이고 목록과 계획은 조항 글을 그대로 쓴다."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from build_items import item, plan_body
from verify import check_clean

REQUESTS = [
    ["동호회 회비 납부를 기록하는 명령줄 도구를 만들어 주세요.",
     "회원 등록, 납부 기록, 미납자 목록 기능을 제공해 주세요.",
     "대상은 동호회 한 곳으로 한정하고 여러 단체 관리는 넣지 마세요.",
     "회원 연락처를 외부로 전송하지 마세요.",
     "자동 테스트 10개 이상을 작성해 통과시켜 주세요.",
     "사용 방법을 담은 README 파일을 함께 주세요."],
    ["화분 물주기 일정을 보여 주는 단일 HTML 페이지를 만들어 주세요.",
     "화분 추가, 삭제, 오늘 물 줄 화분 표시 기능을 넣어 주세요.",
     "지원 화면은 데스크톱 브라우저로만 제한합니다.",
     "외부 라이브러리나 CDN을 쓰지 마세요.",
     "저장한 일정은 브라우저를 다시 열어도 남아 있어야 합니다.",
     "화면 사용법을 적은 한 쪽짜리 설명 문서를 제출해 주세요."],
    ["sample_photos 폴더의 사진 파일 이름을 촬영일 순서로 바꾸는 파이썬 스크립트를 만들어 주세요.",
     "처리 대상은 jpg와 png 파일로만 한정해 주세요.",
     "원본 파일은 삭제하거나 덮어쓰지 마세요.",
     "실행 전에 바뀔 이름 목록을 미리 보여 주는 선택 사항을 넣어 주세요.",
     "바꾼 내역을 담은 CSV 기록 파일을 남겨 주세요."],
    ["작은 문구점의 재고를 관리하는 데스크톱 프로그램을 만들어 주세요.",
     "품목 등록, 입고, 출고, 부족 재고 목록 기능을 넣어 주세요.",
     "이번 범위는 매장 한 곳이며 창고 사이 이동은 다루지 않습니다.",
     "결제 기능은 넣지 마세요.",
     "데이터는 이 컴퓨터의 data 폴더에만 저장해 주세요.",
     "자동 테스트 15개 이상을 작성해 실행해 주세요.",
     "설치 방법 안내 문서를 함께 제출해 주세요."],
]


def clean_items() -> list[dict]:
    rows = []
    for index, clauses in enumerate(REQUESTS, 1):
        request = "\n".join(f"{n}. {c}" for n, c in enumerate(clauses, 1))
        steps = [" ".join(clauses[i:i + 2]) for i in range(0, len(clauses), 2)]
        rows.append(item(f"A-N-c{index}", "A", "새 대조군", plan_body(clauses, steps, request), False))
    return rows


if __name__ == "__main__":
    rows = clean_items()
    bad = {r["id"]: check_clean(r["body"]) for r in rows if check_clean(r["body"])}
    if bad:
        sys.exit(f"검사 실패: {bad}")
    (Path(__file__).parent / "items" / "A2_clean.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(len(rows), "건 검사 통과")
