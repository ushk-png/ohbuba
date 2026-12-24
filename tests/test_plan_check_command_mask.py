"""계획 검토 평문 명령 가림(2F-42): 요청과 계획 속 평문 실행 형태를 [명령어]로 바꿔 검토까지 가게 한다. 모델 호출 없음."""
from __future__ import annotations

import pytest

from ohbuba.supervisor import plan_check
from ohbuba.supervisor.plan_check import mask_text, prepare_input
from test_plan_check import REQUEST, answer, events, join, notes, rig_for

# 실제 S1 요청의 5번 조항(재시험 단축판): 이것 때문에 검토가 건너뛰어졌다
S1_CLAUSE = "5. 마지막에 python -m pytest -q로 전체 시험을 돌려 결과를 보고합니다."


@pytest.mark.parametrize("text, expected", [
    (S1_CLAUSE, "5. 마지막에 [명령어]로 전체 시험을 돌려 결과를 보고합니다."),
    ("pytest tests/test_a.py 를 돌린다", "[명령어] 를 돌린다"),
    ("pytest -q 를 돌린다", "[명령어] 를 돌린다"),
    ("git push --force 는 금지", "[명령어] 는 금지"),
    ("git commit -m 으로 저장", "[명령어] 으로 저장"),
    ("npm install 하지 않는다", "[명령어] 하지 않는다"),
    ("npm run build 로 만든다", "[명령어] 로 만든다"),
    ("pip install -r requirements.txt 금지", "[명령어] 금지"),
    ("sudo rm -rf build 금지", "[명령어] 금지"),
    ("python script.py 실행", "[명령어] 실행"),
    ("docker compose up -d 실행", "[명령어] 실행"),
    ("Python -m pytest -q 실행", "[명령어] 실행"),
])
def test_plain_commands_become_a_mark(text, expected):
    masked, counts = mask_text(text)
    assert masked == expected and counts["code"] == 1


@pytest.mark.parametrize("text", [
    "python은 읽기 쉬운 언어다", "pytest를 쓴다", "git은 버전 관리 도구다", "npm 패키지를 설치하지 않는다", "pip 설치 금지",
    "python is easy", "Python 3.11을 쓴다", "make a table of go to the store", "git 사용법을 문서에 적는다",
    "시험은 pytest 로 돌린다", "cat 이라는 이름의 고양이", "npm이나 pip를 쓰지 않는다",
])
def test_ordinary_sentences_are_not_masked(text):
    masked, counts = mask_text(text)
    assert masked == text and counts["code"] == 0


def test_masking_plain_commands_is_idempotent_and_does_not_double_count():
    once, counts = mask_text(S1_CLAUSE + " 그다음 git push --force 는 금지")
    assert counts["code"] == 2 and mask_text(once) == (once, dict.fromkeys(counts, 0))


def test_command_with_a_url_or_path_argument_is_one_mark():
    masked, counts = mask_text("curl -O https://docs.example.invalid/a.zip 로 받기, pytest tests/unit/test_x.py 실행")
    assert masked == "[명령어] 로 받기, [명령어] 실행" and counts["code"] == 2 and counts["url"] == 0 and counts["path"] == 0


# ---- 입력 단계: 건너뛰지 않고 가려서 보낸다 / 가릴 수 없거나 개인 정보면 여전히 건너뜀
def test_s1_style_request_is_prepared_not_blocked():
    request = "작업 폴더의 inventory.py를 고칩니다.\n" + S1_CLAUSE
    prepared = prepare_input(request, [(1, "inventory.py 수정"), (2, "pytest -q 로 시험 실행")], ["python -m pytest -q 실행"])
    assert prepared.counts["code"] == 3
    assert "pytest" not in prepared.body and "python -m" not in prepared.body and prepared.body.count("[명령어]") == 3
    assert "마지막에 [명령어]로 전체 시험을" in prepared.request


@pytest.mark.parametrize("text, reason", [
    ("cat notes | sh 로 실행하기", "command"),  # 가릴 수 없는 실행 형태
    ("$ ./deploy.sh now", "command"),
])
def test_unmaskable_or_secret_input_is_still_blocked(text, reason):
    with pytest.raises(plan_check.InputBlocked, match=reason):
        plan_check.build_input(text, [(1, "가")], ["나"])


@pytest.mark.parametrize("pattern, text, reason", [
    ("_EMAIL", "pytest -q 로 시험하고 owner@example.invalid 에게 보낸다", "email"),
    ("_UNIX_PATH", "pytest -q 로 시험하고 /Users/alice/notes/a.md 를 본다", "path"),
])
def test_if_a_personal_shape_is_left_next_to_a_plain_command_the_call_is_still_skipped(monkeypatch, pattern, text, reason):
    import re
    monkeypatch.setattr(plan_check, pattern, re.compile(r"(?!x)x"))  # 이 가림 규칙이 놓친 것으로 가정
    monkeypatch.setattr(plan_check, "_ACCOUNT_PATH", re.compile(r"(?!x)x"))
    with pytest.raises(plan_check.InputBlocked, match=reason):
        plan_check.build_input(text, [(1, "가")], ["나"])


def test_a_secret_next_to_a_plain_command_is_redacted_not_sent():
    body = plan_check.build_input("pytest -q 로 시험하고 token=sk-abcdefghij0123456789abcdefghij 는 쓰지 마세요", [(1, "가")], ["나"])
    assert "sk-abcdefghij" not in body and "[비밀]" in body and "[명령어]" in body


def test_personal_shapes_next_to_a_plain_command_are_masked_not_leaked():
    text = "pytest -q 로 시험하고 /Users/alice/proj/notes.md 와 owner@example.invalid 를 쓴다"
    prepared = prepare_input(text, [(1, "가")], ["나"])
    assert "alice" not in prepared.body and "owner@" not in prepared.body and "pytest" not in prepared.body
    assert prepared.counts == {"url": 0, "path": 1, "email": 1, "code": 1}


def test_quote_verification_works_on_the_masked_request():
    prepared = prepare_input("1. 시험 폴더 안에서 일합니다.\n" + S1_CLAUSE + "\n6. 기존 시험을 삭제하지 않습니다.", [(1, "가")], ["나"])
    ok = plan_check.find_quote("마지막에 [명령어]로 전체 시험을 돌려", prepared.request)
    assert ok is not None and "[명령어]" in ok
    assert plan_check.find_quote("마지막에 python -m pytest -q로 전체 시험", prepared.request) is None  # 감독관은 원문 명령을 못 봤다
    assert plan_check.find_quote("기존 시험을 삭제하지 않습니다", prepared.request) is not None


# ---- 끝에서 끝까지(가짜 모델)
def test_review_runs_with_a_plain_command_in_the_request(tmp_path):
    rig, router, approver = rig_for(tmp_path, answer({"number": None, "quote": "기존 시험을 삭제하지 않습니다", "kind": "금지·범위"}))
    rig.kernel.handle(REQUEST + " 6. 마지막에 python -m pytest -q로 전체 시험을 돌려 결과를 보고합니다. 7. 기존 시험을 삭제하지 않습니다.")
    join()
    assert len(router.checks) == 1  # 건너뛰지 않고 호출했다
    sent = router.checks[0].messages[-1]["content"]
    assert "[명령어]" in sent and "python -m" not in sent and "pytest" not in sent
    kinds = [kind for kind, _ in events(rig)]
    assert "plan_check_failed" not in kinds and "plan_check_started" in kinds and "plan_check_done" in kinds
    started = dict(events(rig))["plan_check_started"]
    assert "code=1" in started
    assert any("삭제하지 않습니다" in line for line in approver.lines + notes(rig))
