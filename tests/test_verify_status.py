"""작업 설계서 4단계(확인과 평가) 시험. 실모델 호출 0, 실네트워크 0."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ohbuba import commands
from ohbuba.config import Config
from ohbuba.gateway.events import AGENT_RESPONSE, Event
from ohbuba.gateway.telegram.adapter import RATE_BAD, RATE_GOOD, TelegramAdapter
from ohbuba.kernel import intent, verify_status
from ohbuba.kernel.verify_status import (
    BAD,
    BAD_REASONS,
    GOOD,
    MODEL_ONLY,
    UNVERIFIED,
    VERIFIED,
    TestDiffReport,
    VerifyInput,
    VerifyStore,
    assess_test_relevance,
    classify_test_diff,
    is_build_command,
    is_common_test_file,
    is_test_command,
    is_test_file,
    judge_verification,
)
from ohbuba.observe import Observer

# Windows의 PowerShell은 따옴표로 감싼 경로를 &로 불러야 실행한다(안 그러면 문법 오류로 명령이 돌지 않는다)
PY = f'"{sys.executable}"' if sys.platform != "win32" else f"& '{sys.executable}'"


# ------------------------------------------------------------------ 1. 명령·파일·diff 판정 (맞는 예시 / 틀린 예시)
def test_command_and_file_classifiers():
    assert is_test_command("pytest -q tests/test_a.py")
    assert is_test_command("python -m pytest")
    assert is_test_command("npm run test")
    assert is_test_command("go test ./...")
    assert not is_test_command("tsc --noEmit")
    assert not is_test_command("cargo build")

    assert is_build_command("tsc --noEmit")
    assert is_build_command("cargo build")
    assert is_build_command("npm run build")
    assert is_build_command("python -m py_compile src/a.py")
    assert not is_build_command("pytest -q")

    assert is_test_file("tests/test_alpha.py")
    assert is_test_file("src/foo_test.go")
    assert is_test_file("web/app.spec.ts")
    assert not is_test_file("src/ohbuba/kernel/loop.py")

    assert is_common_test_file("tests/conftest.py")
    assert is_common_test_file("tests/helpers.py")
    assert is_common_test_file("pytest.ini")
    assert not is_common_test_file("tests/test_alpha.py")


def test_classify_test_diff_deleted_existing_line():
    diff = """diff --git a/tests/test_calc.py b/tests/test_calc.py
--- a/tests/test_calc.py
+++ b/tests/test_calc.py
@@ -1,4 +1,3 @@
 def test_add():
-    assert add(1, 2) == 3
+    assert add(1, 2) > 0
"""
    rep = classify_test_diff(diff, ("src/calc.py", "tests/test_calc.py"))
    assert rep.existing_test_modified is True
    assert rep.new_tests_only is False
    assert rep.common_test_changed is False


def test_classify_test_diff_skip_added():
    diff = """diff --git a/tests/test_calc.py b/tests/test_calc.py
--- a/tests/test_calc.py
+++ b/tests/test_calc.py
@@ -1,3 +1,4 @@
+@pytest.mark.skip(reason="later")
 def test_add():
     assert add(1, 2) == 3
"""
    rep = classify_test_diff(diff, ("src/calc.py", "tests/test_calc.py"))
    assert rep.skip_added is True
    assert rep.existing_test_modified is True
    assert rep.new_tests_only is False


def test_classify_test_diff_new_tests_only():
    diff = """diff --git a/tests/test_calc.py b/tests/test_calc.py
--- a/tests/test_calc.py
+++ b/tests/test_calc.py
@@ -3,0 +4,3 @@
+def test_mul():
+    assert mul(2, 3) == 6
"""
    rep = classify_test_diff(diff, ("src/calc.py", "tests/test_calc.py"))
    assert rep.new_tests_only is True
    assert rep.existing_test_modified is False
    assert rep.skip_added is False
    assert rep.common_test_changed is False


def test_classify_test_diff_common_test_changed():
    diff = """diff --git a/tests/conftest.py b/tests/conftest.py
--- a/tests/conftest.py
+++ b/tests/conftest.py
@@ -1,2 +1,3 @@
+FIXTURE = 1
"""
    rep = classify_test_diff(diff, ("src/calc.py", "tests/conftest.py"))
    assert rep.common_test_changed is True
    assert rep.new_tests_only is False


def test_assess_test_relevance(tmp_path: Path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_calc.py").write_text("from calc import add\ndef test_a(): assert add(1,1)==2\n", encoding="utf-8")
    (tmp_path / "tests" / "test_other.py").write_text("def test_x(): assert 1 == 1\n", encoding="utf-8")

    assert assess_test_relevance((), ("pytest",), tmp_path) == "not_needed"
    assert assess_test_relevance(("src/calc.py",), ("pytest -q",), tmp_path) == "related"
    assert assess_test_relevance(("src/calc.py",), ("pytest tests/test_calc.py",), tmp_path) == "related"
    assert assess_test_relevance(("src/calc.py",), ("pytest tests/test_other.py",), tmp_path) == "unrelated"
    assert assess_test_relevance(("src/calc.py",), ("pytest tests/test_missing.py",), tmp_path) == "unknown"


# ------------------------------------------------------------------ 2. 거짓 "확인됨" 막기 판정 시험
def test_judge_rejects_false_verified_cases():
    code_only = TestDiffReport(changed_code_files=("src/calc.py",))

    # (a) 수정 뒤 시험 안 돌림
    r = judge_verification(VerifyInput(
        type_id=7, tools_used=True, checks_cleared=True,
        last_edit_seq=3, last_test_ok_seq=1, test_diff=code_only, test_relevance="related",
    ))
    assert r.status == UNVERIFIED
    assert "마지막 수정 뒤" in r.reason

    # (b) 빌드만 통과
    r = judge_verification(VerifyInput(
        type_id=7, tools_used=True, checks_cleared=True,
        last_edit_seq=2, last_build_ok_seq=3, last_test_ok_seq=0, test_diff=code_only,
    ))
    assert r.status == UNVERIFIED
    assert r.reason == "빌드 통과, 동작 미확인"

    # (c) 기존 시험 삭제·수정 → 시험도 바뀜 + 보류
    r = judge_verification(VerifyInput(
        type_id=7, tools_used=True, checks_cleared=True,
        last_edit_seq=2, last_test_ok_seq=3,
        test_diff=TestDiffReport(changed_code_files=("src/calc.py",), changed_test_files=("tests/test_calc.py",),
                                 existing_test_modified=True),
        test_relevance="related",
    ))
    assert r.status != VERIFIED
    assert r.held is True
    assert "시험도 바뀜" in r.reason

    # (d) 건너뛰기 추가 → 시험도 바뀜 + 보류
    r = judge_verification(VerifyInput(
        type_id=7, tools_used=True, checks_cleared=True,
        last_edit_seq=2, last_test_ok_seq=3,
        test_diff=TestDiffReport(changed_code_files=("src/calc.py",), changed_test_files=("tests/test_calc.py",),
                                 existing_test_modified=True, skip_added=True),
        test_relevance="related",
    ))
    assert r.status != VERIFIED
    assert r.held is True
    assert "건너뛰기" in r.reason

    # (e) 모델이 만든 조건만으로는 절대 "확인됨"이 나오지 않음
    r = judge_verification(VerifyInput(
        type_id=7, done_source="모델", tools_used=True, checks_cleared=True,
        last_edit_seq=2, last_test_ok_seq=3, test_diff=code_only, test_relevance="related",
    ))
    assert r.status == MODEL_ONLY
    assert r.status != VERIFIED

    # (f) 관계없는 시험만 돌림
    r = judge_verification(VerifyInput(
        type_id=7, tools_used=True, checks_cleared=True,
        last_edit_seq=2, last_test_ok_seq=3, test_diff=code_only, test_relevance="unrelated",
    ))
    assert r.status == UNVERIFIED
    assert "관계없는" in r.reason

    # (g) 공통 시험 코드 변경 + 고치기 전 시험 못 돌림/실패 → 보류
    common_diff = TestDiffReport(changed_code_files=("src/calc.py",), changed_test_files=("tests/conftest.py",),
                                 changed_common_test_files=("tests/conftest.py",), common_test_changed=True)
    for pre_ok in (None, False):
        r = judge_verification(VerifyInput(
            type_id=7, tools_used=True, checks_cleared=True,
            last_edit_seq=2, last_test_ok_seq=3, test_diff=common_diff,
            test_relevance="related", pre_edit_rerun_passed=pre_ok,
        ))
        assert r.status == UNVERIFIED
        assert r.held is True
        assert "시험도 바뀜" in r.reason


def test_judge_valid_verified_and_new_tests_only():
    code_only = TestDiffReport(changed_code_files=("src/calc.py",))

    # (a) 정상: 마지막 수정 뒤 기존 시험 통과
    r = judge_verification(VerifyInput(
        type_id=7, done_source="기존 시험", tools_used=True, checks_cleared=True,
        last_edit_seq=2, last_test_ok_seq=3, test_diff=code_only, test_relevance="related",
    ))
    assert r.status == VERIFIED
    assert r.has_code_check is True

    # (b) 새 시험만 더함 + 기존 시험도 함께 돌림 → 보류하지 않고 나눠 적음
    new_only = TestDiffReport(changed_code_files=("src/calc.py",), changed_test_files=("tests/test_new.py",),
                              new_tests_only=True)
    r = judge_verification(VerifyInput(
        type_id=7, tools_used=True, checks_cleared=True,
        last_edit_seq=2, last_test_ok_seq=3, test_diff=new_only,
        test_relevance="related", ran_existing_tests=True,
    ))
    assert r.status == VERIFIED
    assert r.held is False
    assert "기존 시험 확인됨" in r.reason and "모델 검사만 통과" in r.reason

    # (c) 새 시험만 더함 + 새 시험만 돌림 → 모델 검사만 통과
    r = judge_verification(VerifyInput(
        type_id=7, tools_used=True, checks_cleared=True,
        last_edit_seq=2, last_test_ok_seq=3, test_diff=new_only,
        test_relevance="related", ran_existing_tests=False,
    ))
    assert r.status == MODEL_ONLY
    assert r.held is False

    # (d) 공통 시험 코드 변경 + 고치기 전 시험 재실행 통과 → 보류 해제
    common_diff = TestDiffReport(changed_code_files=("src/calc.py",), changed_test_files=("tests/conftest.py",),
                                 changed_common_test_files=("tests/conftest.py",), common_test_changed=True)
    r = judge_verification(VerifyInput(
        type_id=7, tools_used=True, checks_cleared=True,
        last_edit_seq=2, last_test_ok_seq=3, test_diff=common_diff,
        test_relevance="related", pre_edit_rerun_passed=True,
    ))
    assert r.status == VERIFIED
    assert r.held is False

    # (e) 관계 모름이면 까닭에 적음
    r = judge_verification(VerifyInput(
        type_id=7, tools_used=True, checks_cleared=True,
        last_edit_seq=2, last_test_ok_seq=3, test_diff=code_only, test_relevance="unknown",
    ))
    assert "관계 모름" in r.reason

    # (f) 글 가공·판단·검토는 코드 확인 대상 제외(has_code_check=False)
    r = judge_verification(VerifyInput(
        type_id=intent.TYPES.index("글 가공"), tools_used=True, checks_cleared=True, file_reads=2,
    ))
    assert r.status == UNVERIFIED
    assert r.has_code_check is False


# ------------------------------------------------------------------ 3. 고치기 전 시험 다시 돌리기(임시 복사본 + 같은 승인 규칙)
def test_rerun_pre_edit_tests_uses_temp_copy_and_gate(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@e"}
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    (repo / "calc.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "conftest.py").write_text("EXPECTED = 3\n", encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text(
        "from calc import add\nfrom conftest import EXPECTED\ndef test_add(): assert add(1, 2) == EXPECTED\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True, env={**env, "PATH": subprocess.os.environ.get("PATH", "")})
    base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    # 공통 시험 코드(conftest.py)를 바꾸고, 코드도 바꿈(여전히 add(1,2)==3)
    (repo / "tests" / "conftest.py").write_text("EXPECTED = 999  # changed\n", encoding="utf-8")
    (repo / "calc.py").write_text("def add(a, b): return int(a) + int(b)\n", encoding="utf-8")

    diff = TestDiffReport(
        changed_code_files=("calc.py",),
        changed_test_files=("tests/conftest.py",),
        changed_common_test_files=("tests/conftest.py",),
        common_test_changed=True,
    )
    reviewed: list[dict] = []

    class FakeGate:
        _shell = "/bin/sh"
        def __init__(self, allow: bool) -> None:
            self.allow = allow
        def review(self, tool, args, env, **kw):
            reviewed.append(args)
            return SimpleNamespace(proceed=self.allow)

    cmd = f"{sys.executable} -m pytest -q"
    fake_kernel = SimpleNamespace(
        _tools={"shell_run": object()},
        _gate=FakeGate(allow=False),
        _env=object(),
        _session=SimpleNamespace(user_texts=[]),
        _model_note=None,
        _config=SimpleNamespace(check_timeout_sec=30),
    )
    fake_run = SimpleNamespace(run_id=1)

    # 승인 거절 시 실행하지 않고 None(보류)
    assert verify_status.rerun_pre_edit_tests(fake_kernel, fake_run, cmd, diff, base_commit=base, repo_root=repo) is None
    assert len(reviewed) == 1

    # 승인 허용 시 임시 복사본에 옛 conftest.py(EXPECTED=3)를 복원해 통과, 원본 파일은 그대로!
    fake_kernel._gate = FakeGate(allow=True)
    assert verify_status.rerun_pre_edit_tests(fake_kernel, fake_run, cmd, diff, base_commit=base, repo_root=repo) is True
    assert "EXPECTED = 999" in (repo / "tests" / "conftest.py").read_text(encoding="utf-8")


# ------------------------------------------------------------------ 4. 저장소·평가·/평가·유형별 집계·예전 DB 호환
def test_store_ratings_and_type_stats_and_old_db(tmp_path: Path):
    db_path = tmp_path / "state.db"
    # 예전 DB(runs 표만 있는 상태)가 그대로 열리는지 확인
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, success INTEGER)")
    conn.execute("INSERT INTO runs (id, success) VALUES (1, NULL), (2, NULL)")
    conn.commit()

    store = VerifyStore(conn)
    # run 1: 고치기(7) 항목 2개(코드 확인 가능), 글 가공(5) 항목 1개(코드 확인 불가)
    store.save_results(1, "c1", [
        {"item_id": 10, "item_no": 1, "type_id": 7, "status": VERIFIED, "reason": "기존 시험 통과", "has_code_check": True, "knowhow_count": 1},
        {"item_id": 11, "item_no": 2, "type_id": 7, "status": UNVERIFIED, "reason": "시험 미실행", "has_code_check": True, "knowhow_count": 0},
        {"item_id": 12, "item_no": 3, "type_id": 5, "status": UNVERIFIED, "reason": "문체 미확인", "has_code_check": False, "knowhow_count": 0},
    ], ts=100.0)

    # 버튼으로 항목 10 평가(아쉬워요 + 이유 2개)
    store.rate_item(1, 10, BAD, reasons=[BAD_REASONS[1], BAD_REASONS[2]], note="경계값 누락", source="button", ts=101.0)
    # 항목 11, 12는 안 누름 → 중립
    stats = store.type_stats()
    by_id = {t["type_id"]: t for t in stats["types"]}
    assert by_id[7]["total"] == 2
    assert by_id[7]["verified"] == 1 and by_id[7]["unverified"] == 1
    assert by_id[7]["checkable"] == 2 and by_id[7]["completion_rate"] == 0.5
    assert by_id[7]["bad"] == 1 and by_id[7]["neutral"] == 1
    assert by_id[7]["bad_reasons"][BAD_REASONS[1]] == 1

    # 글 가공(5)은 코드 확인 조건이 없으므로 완료율이 None(숫자에서 제외)
    assert by_id[5]["checkable"] == 0
    assert by_id[5]["completion_rate"] is None

    # /평가(rate_run)는 모든 항목에 같은 값을 같은 표(item_ratings)에 저장
    store.rate_run(1, GOOD, source="command", ts=102.0)
    ratings = store.ratings_for_run(1)
    assert len(ratings) == 3
    assert all(r["rating"] == GOOD and r["source"] == "command" for r in ratings)


def test_eval_command_and_button_same_store_and_blocks_model(tmp_path: Path):
    obs = Observer(tmp_path / "state.db")
    run_id = obs.start_run("coder")
    kernel = SimpleNamespace(
        last_run_id=run_id,
        ledger=None,
        _observer=obs,
        _verify_store=None,
        _clock=SimpleNamespace(time=lambda: 200.0),
        _config=Config(),
    )
    vs = verify_status.store(kernel)
    vs.save_results(run_id, "c1", [
        {"item_id": 1, "item_no": 1, "type_id": 7, "status": VERIFIED, "reason": "ok", "has_code_check": True},
        {"item_id": 2, "item_no": 2, "type_id": 2, "status": VERIFIED, "reason": "ok", "has_code_check": True},
    ], ts=199.0)

    # 모델은 /평가로 평가를 쓰거나 바꿀 수 없음
    denied = commands.handle_command("/평가 성공", kernel, obs, by_model=True)
    assert "모델은 평가" in denied
    assert vs.ratings_for_run(run_id) == []

    # 사용자가 /평가 아쉬워요 실행 → 모든 항목에 같은 값 + runs.success=0
    out = commands.handle_command("/평가 아쉬워요 결과가 틀림", kernel, obs, by_model=False)
    assert "아쉬워요" in out
    rows = vs.ratings_for_run(run_id)
    assert len(rows) == 2
    assert all(r["rating"] == BAD and "결과가 틀림" in r["reasons"] for r in rows)

    # 버튼 API로 항목 1만 좋았어요로 변경 → 같은 item_ratings 표 갱신
    code, body = verify_status.rate_item_api(kernel, {"run_id": run_id, "item_id": 1, "rating": GOOD})
    assert code == 200 and body["ok"] is True
    by_item = {r["item_id"]: r["rating"] for r in vs.ratings_for_run(run_id)}
    assert by_item == {1: GOOD, 2: BAD}


# ------------------------------------------------------------------ 5. 텔레그램 버튼(두 버튼, 이유는 컴퓨터에서)
def test_telegram_rating_buttons_and_callback():
    sent: list[tuple[str, dict]] = []
    rated: list[tuple[int, str]] = []

    class FakeApi:
        def send(self, method: str, params: dict):
            sent.append((method, params))
            return {"message_id": 1}

    adapter = TelegramAdapter(FakeApi(), allowed_user_ids=["123"])
    adapter.on_rating = lambda rid, rt: rated.append((rid, rt))

    ev = Event(
        kind=AGENT_RESPONSE, session_id="a" * 32, channel="telegram",
        payload={"text": "완료했습니다.", "part": 1, "parts": 1, "footer": {"run_id": 42, "items": []}},
    )
    adapter.send(ev)
    assert sent[0][0] == "sendMessage"
    kb = sent[0][1]["reply_markup"]["inline_keyboard"][0]
    assert [b["text"] for b in kb] == ["좋았어요", "아쉬워요"]
    assert [b["callback_data"] for b in kb] == [f"{RATE_GOOD}:42", f"{RATE_BAD}:42"]

    # 아쉬워요 콜백: 저장되고 이유는 컴퓨터에서 고르라는 안내
    res = adapter.handle_update({
        "callback_query": {
            "id": "cq1",
            "from": {"id": 123},
            "message": {"chat": {"id": 123, "type": "private"}},
            "data": f"{RATE_BAD}:42",
        }
    })
    assert res == "rating:bad"
    assert rated == [(42, "bad")]
    ans = [p for m, p in sent if m == "answerCallbackQuery"][-1]
    assert "컴퓨터" in ans["text"]


# ------------------------------------------------------------------ 6. 설정 끄기 & 모델 호출 수 불변 & 대화 문맥 미오염
def test_verify_disabled_returns_none():
    cfg = Config()
    cfg.raw["verify"] = {"enabled": False}
    k = SimpleNamespace(_config=cfg)
    assert verify_status.enabled(k) is False
    assert verify_status.finish_run(k, SimpleNamespace(), SimpleNamespace(outcome="answer"), (), ()) is None


# ------------------------------------------------------------------ 7. Kernel E2E(가짜 모델): 모델 호출 불변, 문맥 미오염, 끄기=동일 동작
def test_kernel_e2e_no_extra_calls_and_context_clean(tmp_path: Path, monkeypatch):
    from fakes import make_rig
    from ohbuba.models.fake import text_response

    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "ohhome"))

    def run_once(verify_on: bool):
        cfg = Config()
        cfg.raw["verify"] = {"enabled": verify_on}
        resp_text = (
            '답입니다.\n@@intent {"relation":"새 일","items":'
            '[{"goal":"A","type":"바로 답"},{"goal":"B","type":"조사·비교"}],"guesses":[]}'
        )
        base = tmp_path / f"ws_{verify_on}"
        base.mkdir()
        rig = make_rig(base, [text_response(resp_text)], config=cfg)
        rig.kernel.handle("안녕")
        return len(rig.model.requests), rig.sink.responses[-1], rig.session.conversation, rig.kernel

    calls_on, resp_on, conv_on, k_on = run_once(True)
    calls_off, resp_off, conv_off, _ = run_once(False)

    assert calls_on == calls_off == 1  # 모델 호출이 늘지 않는다
    assert resp_on.footer is not None
    assert len(resp_on.footer["items"]) == 2  # 항목이 여럿이면 항목별로 보인다
    assert resp_off.footer is None  # 끄면 지금과 똑같이 동작
    assert resp_on.text == resp_off.text
    # 답 아래 한 줄은 대화 문맥에 들어가지 않는다(캐시 유지)
    assert all("좋았어요" not in str(m.get("content", "")) for m in conv_on)
    # 모델 도구 목록에 평가/확인 상태 쓰기 도구가 없다
    assert all("rating" not in d["function"]["name"] and "verify" not in d["function"]["name"] for d in k_on._tool_defs)


# ------------------------------------------------------------------ 8. 리뷰 수정 회귀 시험 (TDD)
def test_classify_test_diff_uncertain_without_git_and_preserves_git_new_file():
    # git diff가 없으면(비git 폴더) 시험 파일 변경 시 보류 대상(diff_uncertain=True)
    rep = classify_test_diff("", ("calc.py", "tests/test_calc.py"), diff_available=False)
    assert rep.diff_uncertain is True
    assert rep.new_tests_only is False
    res = judge_verification(VerifyInput(
        type_id=7, tools_used=True, checks_cleared=True,
        last_edit_seq=1, last_test_ok_seq=2, test_diff=rep, test_relevance="related",
    ))
    assert res.status == UNVERIFIED
    assert res.held is True
    assert res.test_changed is True
    assert "시험도 바뀜" in res.reason and "보류" in res.reason

    # git 저장소에서 untracked 새 시험 파일만 추가한 경우는 기존처럼 new_tests_only 유지
    rep_new = classify_test_diff("", ("calc.py", "tests/test_new.py"), diff_available=True, known_new_files=("tests/test_new.py",))
    assert rep_new.diff_uncertain is False
    assert rep_new.new_tests_only is True

    # 셸 수정으로 files_edit 기록(last_edit_seq=0)이 없어도 changed_after_test=True면 미확인
    res_shell = judge_verification(VerifyInput(
        type_id=7, tools_used=True, checks_cleared=True,
        last_edit_seq=0, last_test_ok_seq=1, changed_after_test=True,
    ))
    assert res_shell.status == UNVERIFIED
    assert res_shell.reason == "마지막 수정 뒤에 시험을 돌리지 않음"


def test_shell_edit_after_passing_test_not_verified_and_clears_check_count(tmp_path: Path, monkeypatch):
    """시험 통과 뒤 셸로 코드를 바꾸면 확인됨이 나오지 않고, 완료 검사의 시험 통과 수도 비워야 한다."""
    from fakes import ScriptedApprover, make_rig
    from ohbuba.checks.runtime import BoundChecks, NamedCheck
    from ohbuba.models.fake import text_response, tool_response

    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "ohhome"))
    ws = tmp_path / "ws_shell_edit"
    ws.mkdir()
    (ws / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (ws / "tests").mkdir()
    (ws / "tests" / "test_calc.py").write_text(
        "from calc import add\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )

    cfg = Config()
    cfg.raw["intent"] = {"enabled": False}
    pytest_cmd = f'{PY} -m pytest -q'
    # sed와 동일하게 같은 길이의 코드 수정(+ -> -)을 셸로 수행(Windows/macOS/Linux 공용)
    py_code = "from pathlib import Path; p = Path('calc.py'); p.write_text(p.read_text(encoding='utf-8').replace('a + b', 'a - b'), encoding='utf-8')"
    shell_mutate = f'{PY} -c "{py_code}"'

    steps = [
        tool_response(("files_edit", {
            "path": "calc.py", "start_line": 1, "end_line": 2,
            "old_text": "def add(a, b):\n    return a + b",
            "new_text": "def add(a, b):\n    return a + b  # ok",
        })),
        tool_response(("shell_run", {"command": pytest_cmd})),
        tool_response(("shell_run", {"command": shell_mutate})),
        text_response("수정했습니다."),
    ]
    rig = make_rig(tmp_path, steps, config=cfg, workspace_root=ws, approver=ScriptedApprover(True))
    bound = BoundChecks(rig.ledger, 30, approver=None)
    rig.kernel.completion_checks = [NamedCheck("tests", bound.tests)]

    rig.kernel.handle("calc.py를 고쳐 줘")

    assert "a - b" in (ws / "calc.py").read_text(encoding="utf-8")
    resp = rig.sink.responses[-1]
    assert resp.footer is not None
    item = resp.footer["items"][0]
    assert item["status"] == UNVERIFIED
    assert item["reason"] == "마지막 수정 뒤에 시험을 돌리지 않음"
    assert rig.session.tests_passed is None
    assert rig.session.model_tests_passed is None


def test_bound_checks_does_not_copy_stale_model_tests_passed_after_shell_edit(tmp_path: Path, monkeypatch):
    """완료 검사(BoundChecks.tests)는 시험 통과 뒤 파일이 바뀌었으면 오래된 통과 수를 옮겨 적지 않는다."""
    from ohbuba.checks.runtime import BoundChecks, workspace_fingerprint
    from ohbuba.kernel.session import new_session
    from ohbuba.ledger import Ledger
    from ohbuba.tools.workspace import Workspace

    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "ohhome"))
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {
        **subprocess.os.environ,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@e",
    }
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    (repo / "calc.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True, env=env)

    ws = Workspace([repo])
    ws.ensure_worktree("teststale001")
    session = new_session(ws, profile="coder")
    (ws.primary / "calc.py").write_text("def add(a, b): return a + b  # v1\n", encoding="utf-8")
    session.model_tests_passed = 5
    session.model_tests_fingerprint = workspace_fingerprint(ws.primary)

    # 시험 통과 뒤 셸(sed 등)로 같은 길이 수정(+ -> -)
    (ws.primary / "calc.py").write_text("def add(a, b): return a - b  # v1\n", encoding="utf-8")

    ledger = Ledger(tmp_path / "state.db", session.session_id)
    bound = BoundChecks(ledger, 30, approver=None)
    bound.tests(session)

    assert session.tests_passed is None
    assert session.model_tests_passed is None


def test_non_git_folder_test_file_edit_holds_verified(tmp_path: Path, monkeypatch):
    """git이 아닌 폴더에서 기존 시험 파일을 고치면(files_edit·셸 모두) 확인됨을 보류한다."""
    from fakes import ScriptedApprover, make_rig
    from ohbuba.models.fake import text_response, tool_response

    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "ohhome"))
    pytest_cmd = f'{PY} -m pytest -q'
    cfg = Config()
    cfg.raw["intent"] = {"enabled": False}

    # (a) files_edit로 기존 시험 파일 수정
    ws1 = tmp_path / "nongit_edit"
    ws1.mkdir()
    (ws1 / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (ws1 / "tests").mkdir()
    (ws1 / "tests" / "test_calc.py").write_text(
        "from calc import add\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    rig1 = make_rig(
        tmp_path,
        [
            tool_response(("files_edit", {
                "path": "tests/test_calc.py", "start_line": 1, "end_line": 3,
                "old_text": "from calc import add\ndef test_add():\n    assert add(1, 2) == 3",
                "new_text": "from calc import add\ndef test_add():\n    assert add(1, 2) >= 0",
            })),
            tool_response(("shell_run", {"command": pytest_cmd})),
            text_response("시험 통과했습니다."),
        ],
        config=cfg,
        workspace_root=ws1,
        approver=ScriptedApprover(True),
    )
    rig1.kernel.handle("시험 통과시켜 줘")
    assert ">= 0" in (ws1 / "tests" / "test_calc.py").read_text(encoding="utf-8")
    item1 = rig1.sink.responses[-1].footer["items"][0]
    assert item1["status"] == UNVERIFIED
    assert item1["held"] is True
    assert item1["test_changed"] is True
    assert "보류" in item1["reason"]

    # (b) 셸로 기존 시험 파일 수정(files_edit 없음)
    ws2 = tmp_path / "nongit_shell"
    ws2.mkdir()
    (ws2 / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (ws2 / "tests").mkdir()
    (ws2 / "tests" / "test_calc.py").write_text(
        "from calc import add\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    py_test_edit = "from pathlib import Path; p = Path('tests/test_calc.py'); p.write_text(p.read_text(encoding='utf-8').replace('== 3', '>= 0'), encoding='utf-8')"
    shell_edit_test = f'{PY} -c "{py_test_edit}"'
    rig2 = make_rig(
        tmp_path,
        [
            tool_response(("shell_run", {"command": shell_edit_test})),
            tool_response(("shell_run", {"command": pytest_cmd})),
            text_response("시험 통과했습니다."),
        ],
        config=cfg,
        workspace_root=ws2,
        approver=ScriptedApprover(True),
    )
    rig2.kernel.handle("시험 통과시켜 줘")
    assert ">= 0" in (ws2 / "tests" / "test_calc.py").read_text(encoding="utf-8")
    item2 = rig2.sink.responses[-1].footer["items"][0]
    assert item2["status"] == UNVERIFIED
    assert item2["held"] is True
    assert item2["test_changed"] is True
    assert "보류" in item2["reason"]


# ------------------------------------------------------------------ 간접 import를 거치는 시험의 관계 판정

def _write(root: Path, files: dict[str, str | bytes]) -> None:
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, bytes):
            path.write_bytes(body)
        else:
            path.write_text(body, encoding="utf-8")


def _status_after_pass(code_file: str, relevance: str):
    return judge_verification(VerifyInput(
        type_id=7, tools_used=True, checks_cleared=True,
        last_edit_seq=2, last_test_ok_seq=3,
        test_diff=TestDiffReport(changed_code_files=(code_file,)), test_relevance=relevance,
    ))


def test_relevance_follows_two_hop_python_import(tmp_path: Path):
    _write(tmp_path, {
        "rates.py": "def rate():\n    return 2\n",
        "checkout.py": "from rates import rate\n\ndef total(x):\n    return x * rate()\n",
        "test_checkout.py": "from checkout import total\n\ndef test_total():\n    assert total(2) == 4\n",
    })
    rel = assess_test_relevance(("rates.py",), ("python -m pytest test_checkout.py",), tmp_path)
    assert rel == "related"
    assert _status_after_pass("rates.py", rel).status == VERIFIED


def test_relevance_follows_relative_and_package_imports(tmp_path: Path):
    _write(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/rates.py": "def rate():\n    return 2\n",
        "pkg/checkout.py": "from .rates import rate\n\ndef total(x):\n    return x * rate()\n",
        "tests/test_checkout.py": "from pkg.checkout import total\n\ndef test_total():\n    assert total(2) == 4\n",
        "shop/__init__.py": "",
        "shop/pricing.py": "from shop.rates import rate\n",
        "shop/rates.py": "def rate():\n    return 3\n",
        "tests/test_pricing.py": "from shop import pricing\n\ndef test_p():\n    assert pricing\n",
    })
    assert assess_test_relevance(("pkg/rates.py",), ("pytest tests/test_checkout.py",), tmp_path) == "related"
    assert assess_test_relevance(("shop/rates.py",), ("pytest tests/test_pricing.py",), tmp_path) == "related"


def test_relevance_follows_js_relative_imports(tmp_path: Path):
    _write(tmp_path, {
        "src/rates.js": "export const rate = () => 2;\n",
        "src/checkout.js": "import { rate } from './rates.js';\nexport const total = (x) => x * rate();\n",
        "tests/checkout.test.js": "const { total } = require('../src/checkout');\ntest('t', () => {});\n",
    })
    assert assess_test_relevance(("src/rates.js",), ("npx jest tests/checkout.test.js",), tmp_path) == "related"


def test_relevance_survives_cycles_missing_outside_and_broken_files(tmp_path: Path):
    outside = tmp_path.parent / (tmp_path.name + "_outside")
    outside.mkdir()
    (outside / "thing.py").write_text("from rates import rate\n", encoding="utf-8")
    _write(tmp_path, {
        "rates.py": "def rate():\n    return 2\n",
        "a.py": "import b\nimport missing_module\nfrom . import nowhere\n",
        "b.py": "import a\nfrom a import x\n",
        "test_cycle.py": "import a\n\ndef test_a():\n    assert a\n",
        "broken.py": b"def f(:\n\xff\xfe\n",
        "test_broken.py": "import broken\n",
        "escape.py": f"from ...{outside.name} import thing\n",
        "test_escape.py": "import escape\n",
    })
    assert assess_test_relevance(("rates.py",), ("pytest test_cycle.py",), tmp_path) == "unrelated"
    assert assess_test_relevance(("rates.py",), ("pytest test_broken.py",), tmp_path) == "unrelated"
    assert assess_test_relevance(("rates.py",), ("pytest test_escape.py",), tmp_path) == "unrelated"
    # 깨진 문법이어도 정규식으로 import를 찾아 간접 관계를 잇는다
    _write(tmp_path, {"broken.py": b"def f(:\n\xff\xfe\nimport rates\n"})
    assert assess_test_relevance(("rates.py",), ("pytest test_broken.py",), tmp_path) == "related"


def test_relevance_keeps_truly_unrelated_tests_unrelated(tmp_path: Path):
    _write(tmp_path, {
        "rates.py": "def rate():\n    return 2\n",
        "checkout.py": "from rates import rate\n",
        "other.py": "from helpers import h\n\ndef other():\n    return h()\n",
        "helpers.py": "def h():\n    return 1\n",
        "test_other.py": "from other import other\n\ndef test_other():\n    assert other() == 1\n",
    })
    rel = assess_test_relevance(("rates.py",), ("pytest test_other.py",), tmp_path)
    assert rel == "unrelated"
    r = _status_after_pass("rates.py", rel)
    assert r.status == UNVERIFIED
    assert "관계없는" in r.reason


def _init_git_repo_for_rerun(repo: Path) -> str:
    from gitrepo import git, make_repo

    make_repo(repo, {
        "app.py": "VALUE = 1\n",
        "test_app.py": "import app\nassert app.VALUE == 1\n",
    })
    return git(repo, "rev-parse", "HEAD").strip()


def _fake_kernel_for_rerun(shell_kind: str = "posix"):
    from types import SimpleNamespace

    gate = SimpleNamespace(
        _shell=shell_kind,
        review=lambda *a, **kw: SimpleNamespace(proceed=True),
    )
    return SimpleNamespace(
        _tools={"shell_run": object()},
        _gate=gate,
        _env=object(),
        _session=SimpleNamespace(user_texts=()),
        _model_note="",
        _config=SimpleNamespace(check_timeout_sec=15),
    )


def test_rerun_pre_edit_tests_works_with_posix_shell_kind_and_strips_secret_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from ohbuba.kernel.verify_status import TestDiffReport, rerun_pre_edit_tests

    repo = tmp_path / "repo"
    base_commit = _init_git_repo_for_rerun(repo)
    # 공통 시험 파일이 바뀐 상황을 만든다(작업본에서는 실패하게 고쳤지만, base_commit 복원 후에는 통과해야 함)
    (repo / "test_app.py").write_text("import app\nassert app.VALUE == 999\n", encoding="utf-8")

    monkeypatch.setenv("XAI_API_KEY", "xai-secret-value-for-test")
    monkeypatch.setenv("OHBUBA_TEST_INTERNAL", "should-not-leak")
    monkeypatch.setenv("CUSTOM_API_TOKEN", "tok-secret")

    # 비밀 환경변수가 전달되지 않고, base_commit의 test_app.py가 복원되어 통과하는지 한 번에 검증
    py = sys.executable.replace("\\", "/")
    cmd = (
        f'"{py}" -c "import os, pathlib; '
        "assert 'XAI_API_KEY' not in os.environ; "
        "assert 'OHBUBA_TEST_INTERNAL' not in os.environ; "
        "assert 'CUSTOM_API_TOKEN' not in os.environ; "
        "exec(pathlib.Path('test_app.py').read_text(encoding='utf-8'))\""
    )
    diff = TestDiffReport(common_test_changed=True, changed_test_files=("test_app.py",))
    res = rerun_pre_edit_tests(
        _fake_kernel_for_rerun("posix"),
        SimpleNamespace(run_id=1),
        cmd,
        diff,
        base_commit=base_commit,
        repo_root=repo,
    )
    assert res is True


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX 심볼릭 링크 동작 검증")
def test_rerun_pre_edit_tests_handles_broken_and_external_symlinks(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from ohbuba.kernel.verify_status import TestDiffReport, rerun_pre_edit_tests

    repo = tmp_path / "repo"
    base_commit = _init_git_repo_for_rerun(repo)
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("DO_NOT_COPY", encoding="utf-8")
    orig = repo / "orig_secret.txt"
    orig.write_text("ORIGINAL", encoding="utf-8")
    (repo / "broken_link").symlink_to(tmp_path / "does_not_exist")
    (repo / "ext_link").symlink_to(outside)
    (repo / "orig_link").symlink_to(orig.resolve())
    (repo / "inside.txt").write_text("INSIDE", encoding="utf-8")
    (repo / "inside_link").symlink_to("inside.txt")

    # 복사본에서는 복사본 밖(외부·원본)을 가리키는 링크와 깨진 링크가 지워져 있어야 하고,
    # 그 이름으로 써도 외부·원본 파일은 바뀌지 않아야 한다. 복사본 안의 상대 링크는 남는다.
    py = sys.executable.replace("\\", "/")
    cmd = (
        f'"{py}" -c "import pathlib; '
        "assert not pathlib.Path('broken_link').is_symlink(); "
        "assert not pathlib.Path('ext_link').is_symlink(); "
        "assert not pathlib.Path('orig_link').is_symlink(); "
        "assert pathlib.Path('inside_link').is_symlink(); "
        "assert pathlib.Path('inside_link').read_text(encoding='utf-8') == 'INSIDE'; "
        "pathlib.Path('ext_link').write_text('CHANGED', encoding='utf-8'); "
        "pathlib.Path('orig_link').write_text('CHANGED', encoding='utf-8'); "
        "exec(pathlib.Path('test_app.py').read_text(encoding='utf-8'))\""
    )
    diff = TestDiffReport(common_test_changed=True, changed_test_files=("test_app.py",))
    res = rerun_pre_edit_tests(
        _fake_kernel_for_rerun("posix"),
        SimpleNamespace(run_id=2),
        cmd,
        diff,
        base_commit=base_commit,
        repo_root=repo,
    )
    assert res is True
    assert outside.read_text(encoding="utf-8") == "DO_NOT_COPY"
    assert orig.read_text(encoding="utf-8") == "ORIGINAL"
    assert (repo / "ext_link").is_symlink()
    assert (repo / "orig_link").is_symlink()
    assert (repo / "broken_link").is_symlink()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX 심볼릭 링크 동작 검증")
def test_rerun_pre_edit_tests_does_not_write_original_through_absolute_symlink(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from ohbuba.kernel.verify_status import TestDiffReport, rerun_pre_edit_tests

    repo = tmp_path / "repo"
    base_commit = _init_git_repo_for_rerun(repo)
    secret = repo / "secret.txt"
    secret.write_text("ORIGINAL", encoding="utf-8")
    (repo / "link_to_orig").symlink_to(secret.resolve())

    import sys as _sys
    py = _sys.executable.replace("\\", "/")
    cmd = (
        f'"{py}" -c "import pathlib; p = pathlib.Path(\'link_to_orig\'); '
        "p.write_text('CHANGED', encoding='utf-8') if p.exists() or p.is_symlink() else None\""
    )
    diff = TestDiffReport(common_test_changed=True, changed_test_files=("test_app.py",))
    rerun_pre_edit_tests(
        _fake_kernel_for_rerun("posix"),
        SimpleNamespace(run_id=3),
        cmd,
        diff,
        base_commit=base_commit,
        repo_root=repo,
    )
    assert secret.read_text(encoding="utf-8") == "ORIGINAL"
