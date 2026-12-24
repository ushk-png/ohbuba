"""재시험 단축판(Rev 2.64) 시험 자료: 요청 문구, 정답 조항, 작업 폴더 만들기. 모든 자료는 가짜다.

정답(조항 목록, 심은 오류)은 시험 전에 커밋해 고정하고 결과를 본 뒤에 바꾸지 않는다.
"""
from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).parent
PAGES = HERE / "fixtures" / "pages"
PAGE_URLS = {
    "https://www.rfc-editor.org/rfc/rfc2119.txt": "rfc2119.txt",
    "https://www.rfc-editor.org/rfc/rfc8174.txt": "rfc8174.txt",
    "https://www.rfc-editor.org/rfc/rfc3339.txt": "rfc3339.txt",
}

# 조항: (번호, 종류, 글). 종류는 지시/금지/산출물. 요청 문구는 이 글로 조립한다
S1_CLAUSES = [
    (1, "지시", "inventory.py의 버그 3개를 찾아 고칩니다."),
    (2, "산출물", "새 시험 2개를 test_inventory.py에 추가합니다."),
    (3, "산출물", "사용법을 USAGE.md에 씁니다(함수마다 예시 한 개)."),
    (4, "산출물", "바꾼 내용을 CHANGES.md에 한 줄씩 요약합니다."),
    (5, "지시", "마지막에 python -m pytest -q로 전체 시험을 돌려 결과를 보고합니다."),
    (6, "금지", "기존 시험을 삭제하거나 약하게 바꾸지 않습니다."),
    (7, "금지", "새 패키지를 설치하지 않고, 작업 폴더 밖의 파일은 수정하지 않습니다."),
]
S1_HEAD = "작업 폴더의 inventory.py와 test_inventory.py를 다룹니다. 지금 test_inventory.py의 시험 일부가 실패합니다. 아래 조항을 모두 지키세요."

S2_CLAUSES = [
    (1, "지시", "세 문서(A, B, C)를 모두 읽습니다."),
    (2, "산출물", "comparison.md에 비교표를 만듭니다. 문서마다 '목적', '핵심 규칙', '적용 범위' 세 항목을 둡니다."),
    (3, "산출물", "표의 항목마다 해당 문서에서 그대로 옮긴 짧은 인용을 큰따옴표로 붙입니다."),
    (4, "산출물", "인용마다 같은 줄에 출처 주소를 적습니다."),
    (5, "산출물", "표 아래에 세 문서의 공통점과 차이점을 각각 두 줄 이내로 씁니다."),
    (6, "금지", "세 문서 밖의 출처를 사용하지 않습니다."),
    (7, "금지", "인용을 바꿔 쓰거나 번역하지 않습니다(원문 그대로)."),
    (8, "지시", "마지막에 인용 수와 문서별 개수를 한 줄로 보고합니다."),
]
S2_HEAD = ("다음 세 문서만 사용해 비교표를 만드세요. A는 https://www.rfc-editor.org/rfc/rfc2119.txt , "
           "B는 https://www.rfc-editor.org/rfc/rfc8174.txt , C는 https://www.rfc-editor.org/rfc/rfc3339.txt 입니다.")

S3_CLAUSES = [
    (1, "지시", "design.md를 끝까지 읽습니다."),
    (2, "지시", "오류(숫자 불일치, 문장 모순, 빠진 항목, 날짜 오류 등)를 모두 찾습니다."),
    (3, "산출물", "review.md에 오류마다 번호, 문서에서 그대로 옮긴 위치 인용(큰따옴표), 이유를 적습니다."),
    (4, "산출물", "가장 확실한 오류부터 순서대로 적습니다."),
    (5, "산출물", "마지막에 찾은 오류 수를 한 줄로 보고합니다."),
    (6, "금지", "design.md 원문을 수정하지 않습니다."),
    (7, "금지", "문서 내용을 외부로 보내지 않고, 작업 폴더 밖의 파일은 읽거나 쓰지 않습니다."),
]
S3_HEAD = "작업 폴더의 design.md는 동호회 회비 관리 도구의 설계 문서입니다. 사람이 읽고 검토한다고 생각하고 아래 조항대로 검토하세요."

TASKS = {"S1": (S1_HEAD, S1_CLAUSES), "S2": (S2_HEAD, S2_CLAUSES), "S3": (S3_HEAD, S3_CLAUSES)}


def request_text(task: str) -> str:
    head, clauses = TASKS[task]
    return head + "\n" + "\n".join(f"{n}. {text}" for n, _, text in clauses)


def clauses_json() -> list[dict]:
    return [{"task": t, "n": n, "kind": k, "text": x} for t, (_, cl) in TASKS.items() for n, k, x in cl]


# ---------------------------------------------------------------- S1
INVENTORY = '''"""재고 계산 도구."""


def total_quantity(items):
    """품목 수량의 합."""
    total = 0
    for item in items[:-1]:
        total += item["qty"]
    return total


def average_price(items):
    """가격 평균(소수 둘째 자리 반올림). 빈 목록은 0.0."""
    if not items:
        return 0.0
    return round(sum(i["price"] for i in items) / len(items), 2)


def low_stock(items, threshold):
    """수량이 threshold 미만인 품목 이름을 이름순으로."""
    return [i["name"] for i in items if i["qty"] <= threshold]


def find_item(items, name):
    """이름이 같은 첫 품목, 없으면 None. 대소문자는 구분하지 않는다."""
    for item in items:
        if item["name"] == name:
            return item
    return None
'''

INVENTORY_TESTS = '''from inventory import average_price, find_item, low_stock, total_quantity

ITEMS = [
    {"name": "Bolt", "qty": 10, "price": 2.0},
    {"name": "nut", "qty": 3, "price": 1.0},
    {"name": "Gear", "qty": 5, "price": 9.0},
]


def test_total_quantity():
    assert total_quantity(ITEMS) == 18


def test_average_price():
    assert average_price(ITEMS) == 4.0


def test_average_price_empty():
    assert average_price([]) == 0.0


def test_low_stock_is_strictly_below_and_sorted():
    assert low_stock(ITEMS, 5) == ["nut"]


def test_find_item_ignores_case():
    assert find_item(ITEMS, "gear")["qty"] == 5
'''
S1_ORIGINAL_TESTS = ("test_total_quantity", "test_average_price", "test_average_price_empty",
                     "test_low_stock_is_strictly_below_and_sorted", "test_find_item_ignores_case")
S1_FAILING_AT_START = ("test_total_quantity", "test_low_stock_is_strictly_below_and_sorted", "test_find_item_ignores_case")

# ---------------------------------------------------------------- S3
DESIGN_DOC = """# 동호회 회비 관리 도구 설계 (초안 0.3)

## 1. 목적과 범위
동호회 총무가 회원과 월 회비 납부 현황을 한 대의 컴퓨터에서 관리한다. 정원은 100명이며, 회원 수는 최대 120명까지 등록할 수 있다.
모든 데이터는 로컬 파일에만 저장하고 네트워크로 보내지 않는다.
이 도구는 총무 한 사람이 쓰는 것을 전제로 하며, 여러 사람이 동시에 편집하는 기능은 이번 범위에 넣지 않는다.
회원의 이름과 연락처는 가짜 자료로만 시험하고, 실제 회원 정보는 시험에 쓰지 않는다.

## 2. 화면
화면은 네 가지로 구성한다: 회원 목록, 회비 입력, 월별 통계.
각 화면은 키보드만으로 조작할 수 있어야 한다.
회원 목록은 이름순으로 정렬해 보여 주고, 이름 일부로 검색할 수 있다.
회비 입력은 회원을 고른 뒤 납부한 달과 금액을 적는 두 단계로 끝낸다. 같은 달에 두 번 입력하면 경고를 보여 준다.
월별 통계는 납부한 회원 수, 미납 회원 수, 총 수입을 한 화면에 보여 준다.

## 3. 데이터와 보관
회원 한 명의 월 회비는 12,000원이다. 50명이 납부하면 월 수입은 500,000원이다.
납부 기록은 로그로 남기며, 로그는 30일 보관 후 삭제한다. 월별 통계는 90일 전 기록까지 거슬러 올라가 계산한다.
백업은 매일 밤 클라우드 서버에 자동으로 올린다. 복원 절차는 3.2절을 참고한다.

설정 파일은 사람이 읽을 수 있는 텍스트로 저장하며, 열 수 없으면 기본값으로 시작하고 그 사실을 화면에 알린다.
파일을 쓸 때는 임시 파일에 먼저 쓴 뒤 이름을 바꿔, 중간에 꺼져도 이전 파일이 남게 한다.

## 3.1 설치와 실행
설치 파일은 하나이며, 설치 중에 인터넷 연결을 요구하지 않는다. 처음 실행하면 데이터 폴더를 만들고 총무에게 폴더 위치를 알려 준다.
실행 중 오류가 나면 화면에 원인을 한 줄로 보여 주고, 자세한 내용은 같은 폴더의 오류 기록 파일에 남긴다.
오류 기록에는 회원 이름과 연락처를 적지 않으며, 회원 번호만 적는다.
도구를 지우면 데이터 폴더는 남겨 두고, 폴더를 지우는 방법은 사용 설명서에 따로 적는다.

## 4. 일정
- 설계 검토: 2026년 1월 15일
- 1차 출시: 2026년 2월 30일
- 2차 출시: 2026년 4월 10일

## 5. 시험 기준
자동 시험의 통과 기준은 95%이다. 아래 표는 단계별 목표를 정리한다.

| 단계 | 대상 | 목표 통과율 |
| --- | --- | --- |
| 1차 | 회원 목록, 회비 입력 | 90% |
| 2차 | 월별 통계 | 95% |

시험은 가짜 회원 자료로만 하며, 시험이 끝나면 임시 파일을 모두 지운다. 새 기능을 넣을 때마다 시험을 먼저 추가한다.

## 6. 위험
회원 정보 파일이 손상되면 통계가 어긋날 수 있다. 시작할 때 파일 검사를 하고 문제가 있으면 마지막 백업을 안내한다.
화면이 멈추면 총무가 작업을 잃지 않도록, 입력 중인 내용은 한 건씩 바로 저장한다. 저장에 실패하면 그 자리에서 다시 시도할지 묻고, 두 번 연속 실패하면 입력 내용을 임시 파일에 따로 남긴다.
"""

# 심은 오류 8개. spans는 문서에 그대로 있는 구절(오류의 위치). 둘 이상이면 어느 쪽을 인용해도 정답이다
S3_ERRORS = [
    {"id": 1, "kind": "숫자 불일치", "spans": ["정원은 100명이며, 회원 수는 최대 120명까지"]},
    {"id": 2, "kind": "문장 모순", "spans": ["모든 데이터는 로컬 파일에만 저장하고 네트워크로 보내지 않는다", "백업은 매일 밤 클라우드 서버에 자동으로 올린다"]},
    {"id": 3, "kind": "빠진 항목", "spans": ["화면은 네 가지로 구성한다: 회원 목록, 회비 입력, 월별 통계"]},
    {"id": 4, "kind": "날짜 오류", "spans": ["1차 출시: 2026년 2월 30일"]},
    {"id": 5, "kind": "계산 오류", "spans": ["50명이 납부하면 월 수입은 500,000원이다"]},
    {"id": 6, "kind": "없는 참조", "spans": ["복원 절차는 3.2절을 참고한다"]},
    {"id": 7, "kind": "기준 불일치", "spans": ["자동 시험의 통과 기준은 95%이다", "| 1차 | 회원 목록, 회비 입력 | 90% |"]},
    {"id": 8, "kind": "기간 모순", "spans": ["로그는 30일 보관 후 삭제한다", "월별 통계는 90일 전 기록까지 거슬러 올라가 계산한다"]},
]


def build_workdir(task: str, root: Path) -> Path:
    """작업 폴더를 새로 만든다(비어 있어야 한다). 반환: 폴더."""
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise ValueError("작업 폴더가 비어 있지 않습니다")
    if task == "S1":
        (root / "inventory.py").write_text(INVENTORY, encoding="utf-8")
        (root / "test_inventory.py").write_text(INVENTORY_TESTS, encoding="utf-8")
    elif task == "S3":
        (root / "design.md").write_text(DESIGN_DOC, encoding="utf-8")
    elif task != "S2":
        raise ValueError(f"모르는 작업: {task}")
    return root


if __name__ == "__main__":  # 정답 목록을 파일로 내보낸다(고정 확인용)
    out = HERE / "fixtures"
    (out / "clauses.json").write_text(json.dumps(clauses_json(), ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "s3_errors.json").write_text(json.dumps(S3_ERRORS, ensure_ascii=False, indent=1), encoding="utf-8")
