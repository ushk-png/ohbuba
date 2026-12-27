"""작업 설계서 4단계(확인과 평가) 시험. 실모델 호출 0, 실네트워크 0."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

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
