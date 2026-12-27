"""설계서 5단계 (다): 여러 항목, 파일 이동, 예약 종합 시험.

모든 판정 함수의 맞는 예시(positive)와 틀린 예시(negative), 통과 기준 4가지,
그리고 일반 요구사항(session.general_requirements)과 이해 기록(intent_items) 두 경우를 모두 검증한다.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from fakes import FakeClock, ScriptedApprover
from ohbuba.config import Config
from ohbuba.gateway.base import ApprovalView
from ohbuba.gateway.cards import Risk
from ohbuba.gateway.web.adapter import WebAdapter
from ohbuba.kernel import intent, intent_hooks, multi_item, step5c_hooks
from ohbuba.kernel.loop import Kernel
from ohbuba.kernel.session import new_session
from ohbuba.kernel.work_contract import Requirement
from ohbuba.ledger import Ledger
from ohbuba.models.fake import FakeModel, text_response, tool_response
from ohbuba.observe import Observer
from ohbuba.safety.actions import ActionClass
from ohbuba.safety.approval import Card
from ohbuba.safety.audit import AuditLog
from ohbuba.safety.card_reduce_suggest import find_frequent_card_candidates
from ohbuba.safety.rules import Rule, RuleStore
from ohbuba.safety.scope import Scope
from ohbuba.schedule.runner import UnattendedRunner
from ohbuba.schedule.step5c import (
    DRAFT_STATUS_NEEDS_REVIEW,
    build_resume_plan,
    decide_scheduled_question,
    detect_value_spike,
    save_needs_review_draft,
    validate_scheduled_input,
)
from ohbuba.schedule.store import Schedule, ScheduleStore, from_dict
from ohbuba.tools.files_move import (
    FilesMove,
    MoveStore,
    detect_bulk_shell_move,
    execute_move_batch,
    move_no_overwrite,
    request_stop,
    undo_move_batch,
)
from ohbuba.tools.registry import default_registry
from ohbuba.tools.workspace import Workspace


class _CaptureSink:
    def __init__(self) -> None:
        self.responses = []

    def deliver(self, response) -> None:
        self.responses.append(response)


def _make_kernel(tmp_path: Path, responses, *, raw_cfg: dict | None = None, approver=None):
    work = tmp_path / "work"
    work.mkdir(parents=True, exist_ok=True)
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    base_raw = Config().raw
    for k, v in (raw_cfg or {}).items():
        if isinstance(v, dict) and isinstance(base_raw.get(k), dict):
            base_raw[k] = {**base_raw[k], **v}
        else:
            base_raw[k] = v
    cfg = Config(raw=base_raw, warnings=())
    clock = FakeClock()
    obs = Observer(home / "observer.db", clock=clock)
    session = new_session(Workspace([work]), "coder")
    ledger = Ledger(home / "state.db", session.session_id, clock)
    audit = AuditLog(home / "state.db", session.session_id, clock)
    sink = _CaptureSink()
    model = FakeModel(list(responses))
    kernel = Kernel(
        config=cfg,
        model=model,
        tools=default_registry(),
        observer=obs,
        ledger=ledger,
        audit=audit,
        approver=approver or ScriptedApprover([True] * 20),
        sink=sink,
        session=session,
        clock=clock,
    )
    return kernel, sink, work, home, obs


# ================================================================== 1. 항목별 수행·미루기(경우 A/B) & 이어하기 DB
def test_plan_item_order_respects_user_order_and_defers_only_cards():
    items = [
        multi_item.PlannedItem(no=1, goal="파일 삭제", needs_card=True, user_rank=1),
        multi_item.PlannedItem(no=2, goal="문서 요약", needs_card=False, user_rank=2),
        multi_item.PlannedItem(no=3, goal="코드 조회", needs_card=False, user_rank=1),
    ]
    ordered = multi_item.plan_item_order(items)
    assert [i.no for i in ordered] == [3, 2, 1]


def test_should_defer_for_approval_positive_and_negative():
    assert multi_item.should_defer_for_approval(would_pop_card=True, has_independent_pending=True) is True
    # 지금 승인 방식에서 카드가 안 뜨면 미루지 않는다
    assert multi_item.should_defer_for_approval(would_pop_card=False, has_independent_pending=True) is False
    # 다른 남은 항목이 없으면 미루지 않는다
    assert multi_item.should_defer_for_approval(would_pop_card=True, has_independent_pending=False) is False


def test_item_tracker_isolates_blocked_item():
    tracker = multi_item.ItemTracker()
    tracker.register([1, 2, 3])
    tracker.mark(1, "blocked", "승인 거절")
    assert tracker.status_of(1) == "blocked"
    assert tracker.has_independent_pending(exclude_no=1) is True
    tracker.mark(2, "done")
    tracker.mark(3, "done")
    assert tracker.done_nos() == [2, 3]
    assert tracker.blocked_items() == {1: "승인 거절"}


def test_suggest_priority_for_many_threshold():
    five = [multi_item.PlannedItem(no=i, goal=f"작업 {i}") for i in range(1, 6)]
    six = [multi_item.PlannedItem(no=i, goal=f"작업 {i}") for i in range(1, 7)]
    assert multi_item.suggest_priority_for_many(five) is None
    msg = multi_item.suggest_priority_for_many(six)
    assert msg is not None and "6개" in msg


def test_collect_work_items_case_a_intent_only(tmp_path):
    """경우 (A): 일반 요구사항이 없고 이해 기록 항목으로 채워진 경우."""
    session = new_session(Workspace([tmp_path]), "coder")
    items = intent.Items()
    items.apply({
        "relation": "새 일",
        "items": [
            {"goal": "로그인 버그 고치기", "type": 6, "done_when": "테스트 통과", "done_source": "사용자"},
            {"goal": "노트 앱 비교하기", "type": 2, "done_when": "표 정리", "done_source": "사용자"},
        ],
        "guesses": [],
    })
    intent_hooks.sync_requirements(session, items)
    assert len(session.general_requirements) == 0
    assert len(session.requirements) == 2

    collected = multi_item.collect_work_items(session, items.active(), approval_needed_nos=frozenset({1}))
    ordered = multi_item.plan_item_order(collected)
    assert [i.no for i in ordered] == [2, 1]


def test_collect_work_items_case_b_mixed_with_general_requirements(tmp_path):
    """경우 (B): 섞인 요청이면서 일반 요구사항(코드 추출 또는 plan_set)이 이미 존재하는 경우.

    기존 session.general_requirements(재촉·상태 줄·대조표)를 건드리지 않고도
    항목별 수행·미루기·완료 구분이 맞게 동작한다.
    """
    session = new_session(Workspace([tmp_path]), "coder")
    session.requirements = (
        Requirement(id=1, text="원격 저장소 푸시하기", status="open", order=1, intent=False),
        Requirement(id=2, text="README 오타 고치기", status="done", order=2, intent=False),
        Requirement(id=3, text="테스트 결과 요약하기", status="open", order=3, intent=False),
    )
    items = intent.Items()
    items.apply({
        "relation": "새 일",
        "items": [
            {"goal": "원격 저장소 푸시하기", "type": 7, "done_when": "푸시 완료", "done_source": "사용자"},
            {"goal": "테스트 결과 요약하기", "type": 4, "done_when": "요약 전달", "done_source": "사용자"},
        ],
        "guesses": [],
    })
    # sync_requirements는 기존 general_requirements를 그대로 둔다
    intent_hooks.sync_requirements(session, items)
    assert len(session.general_requirements) == 3

    collected = multi_item.collect_work_items(session, items.active(), approval_needed_nos=frozenset({1}))
    assert [i.no for i in collected] == [1, 2, 3]
    assert [i.done for i in collected] == [False, True, False]
    pending = [i for i in collected if not i.done]
    ordered = multi_item.plan_item_order(pending)
    # 카드가 필요한 1번은 뒤로 밀리고 3번이 먼저 온다
    assert [i.no for i in ordered] == [3, 1]
    # 기존 general_requirements는 전혀 변경되지 않았다
    assert tuple(r.id for r in session.general_requirements) == (1, 2, 3)


def test_continuation_store_in_existing_observer_db(tmp_path):
    db = tmp_path / "observer.db"
    store = multi_item.ContinuationStore(db)
    f = tmp_path / "sample.py"
    f.write_text("x = 1\n", encoding="utf-8")
    snap = multi_item.workspace_file_snapshot(tmp_path, ["sample.py"])
    cid = store.save(
        run_id=7,
        conversation_id="conv-1",
        created_at=1000.0,
        reason="time_limit",
        done_items=[{"no": 1, "goal": "1번 끝"}],
        remaining_items=[{"no": 2, "goal": "2번 남음"}],
        intent_version=2,
        file_state=snap,
    )
    latest = store.latest("conv-1")
    assert latest is not None and latest["id"] == cid
    assert latest["run_id"] == 7
    assert latest["done_items"] == [{"no": 1, "goal": "1번 끝"}]
    assert latest["remaining_items"] == [{"no": 2, "goal": "2번 남음"}]
    assert "sample.py" in latest["file_state"]
    store.mark_resumed(cid, 8)
    assert store.latest("conv-1", only_open=True) is None


# ================================================================== 2. 카드 한 장씩 + 기다리는 수 표시
def test_web_adapter_single_card_queue_and_waiting_count():
    adapter = WebAdapter()
    c1 = Card(title="첫 번째 승인", command_text="cmd 1", impact="영향1", reversible="예",
              reasons=["이유1"], action_hash="h1", tool="shell_run", args={}, risk="warning")
    c2 = Card(title="두 번째 승인", command_text="cmd 2", impact="영향2", reversible="예",
              reasons=["이유2"], action_hash="h2", tool="shell_run", args={}, risk="warning")
    adapter.present_approval(ApprovalView(card_id="c1", card=c1, risk=Risk.WARNING, can_approve=True,
                                          blocked_reason="", confirm_chars=0, hash_prefix="h1", expires_at=9999999.0))
    adapter.present_approval(ApprovalView(card_id="c2", card=c2, risk=Risk.WARNING, can_approve=True,
                                          blocked_reason="", confirm_chars=0, hash_prefix="h2", expires_at=9999999.0))

    snap = adapter.history(local=True)["items"]
    cards = [i for i in snap if i.get("type") == "card"]
    assert len(cards) == 2
    assert cards[0]["waiting_cards"] == 1 and cards[0]["card_queued"] is False
    assert cards[1]["waiting_cards"] == 1 and cards[1]["card_queued"] is True

    # 첫 번째 카드를 처리하면 두 번째 카드가 앞으로 나온다
    adapter.close_approval("c1", "approved")
    snap2 = adapter.history(local=True)["items"]
    cards2 = [i for i in snap2 if i.get("type") == "card"]
    assert cards2[1]["waiting_cards"] == 0 and cards2[1]["card_queued"] is False


# ================================================================== 3. 요청에 없던 핵심 파일 알림(묻지는 않음)
def test_core_file_notice_positive_and_negative():
    # 요청에 없는 인증/설정/DB 파일 -> 알림
    n_auth = multi_item.detect_unrequested_core_file_change("src/app/auth.py", "버튼 색상을 파란색으로 바꿔 줘")
    n_cfg = multi_item.detect_unrequested_core_file_change("pyproject.toml", "버튼 색상을 파란색으로 바꿔 줘")
    n_db = multi_item.detect_unrequested_core_file_change("db/migrations/001_init.sql", "버튼 색상을 파란색으로 바꿔 줘")
    assert n_auth is not None and n_auth.category == "인증"
    assert n_cfg is not None and n_cfg.category == "설정"
    assert n_db is not None and n_db.category == "DB"

    # 요청에 직접 언급된 핵심 파일 -> 알림 없음
    assert multi_item.detect_unrequested_core_file_change("src/app/auth.py", "로그인 인증 버그 고쳐 줘") is None
    assert multi_item.detect_unrequested_core_file_change("pyproject.toml", "pyproject.toml 의존성 올려 줘") is None
    assert multi_item.detect_unrequested_core_file_change("db/schema.sql", "DB 스키마에 컬럼 추가해 줘") is None

    # 일반 파일 -> 알림 없음
    assert multi_item.detect_unrequested_core_file_change("src/app/button.py", "버튼 색상을 파란색으로 바꿔 줘") is None


# ================================================================== 4. 파일 이동 도구·이동 기록·무덮어쓰기·[중지]·[전체 되돌리기]
def test_files_move_never_overwrites_on_move_or_undo(tmp_path):
    """통과 기준 1: 파일을 옮기거나 되돌릴 때 절대 덮어쓰지 않는다."""
    store = MoveStore(tmp_path / "home")
    src1 = tmp_path / "a.txt"
    src2 = tmp_path / "b.txt"
    dst1 = tmp_path / "out" / "a.txt"
    dst2 = tmp_path / "out" / "b.txt"
    src1.write_text("alpha", encoding="utf-8")
    src2.write_text("beta", encoding="utf-8")
    dst2.parent.mkdir(parents=True, exist_ok=True)
    dst2.write_text("existing-keep", encoding="utf-8")

    batch = execute_move_batch([(src1, dst1), (src2, dst2)], store=store)
    assert batch.entries[0].status == "moved"
    assert batch.entries[1].status == "conflict"
    assert dst1.read_text(encoding="utf-8") == "alpha"
    # 덮어쓰지 않았다!
    assert dst2.read_text(encoding="utf-8") == "existing-keep"
    assert src2.read_text(encoding="utf-8") == "beta"

    # 되돌리기 전 원래 자리에 새 파일이 생기면 되돌릴 때도 덮어쓰지 않고 건너뛴다
    src1.write_text("new-file-at-origin", encoding="utf-8")
    res = undo_move_batch(batch.batch_id, store=store)
    assert res["ok"] is True
    assert len(res["undone"]) == 0
    assert len(res["skipped"]) == 1
    assert src1.read_text(encoding="utf-8") == "new-file-at-origin"
    assert dst1.read_text(encoding="utf-8") == "alpha"

    # 원래 자리가 비어 있으면 정상 되돌리기
    src1.unlink()
    batch2 = store.load(batch.batch_id)
    assert batch2 is not None
    batch2.entries[0].status = "moved"
    store.save(batch2)
    res2 = undo_move_batch(batch.batch_id, store=store)
    assert len(res2["undone"]) == 1
    assert src1.read_text(encoding="utf-8") == "alpha"
    assert not dst1.exists()


def test_files_move_skips_changed_source_but_allows_mtime_only_change(tmp_path):
    store = MoveStore(tmp_path / "home")
    s_changed = tmp_path / "changed.txt"
    s_mtime = tmp_path / "mtime.txt"
    d_changed = tmp_path / "out" / "changed.txt"
    d_mtime = tmp_path / "out" / "mtime.txt"
    s_changed.write_text("v1", encoding="utf-8")
    s_mtime.write_text("same-content", encoding="utf-8")

    def mutate_before(entry, _batch):
        if Path(entry.src) == s_changed:
            s_changed.write_text("v2-modified", encoding="utf-8")
        elif Path(entry.src) == s_mtime:
            now = time.time() + 120
            os.utime(s_mtime, (now, now))

    batch = execute_move_batch([(s_changed, d_changed), (s_mtime, d_mtime)], store=store, on_before_item=mutate_before)
    assert batch.entries[0].status == "source_changed"
    assert not d_changed.exists()
    assert batch.entries[1].status == "moved"
    assert d_mtime.read_text(encoding="utf-8") == "same-content"


def test_files_move_stop_button_halts_remaining(tmp_path):
    store = MoveStore(tmp_path / "home")
    pairs = []
    for i in range(4):
        s = tmp_path / f"f{i}.txt"
        s.write_text(f"body-{i}", encoding="utf-8")
        pairs.append((s, tmp_path / "dest" / f"f{i}.txt"))

    seen = 0

    def stop_after_first(_entry, batch):
        nonlocal seen
        seen += 1
        if seen == 2:
            request_stop(batch.batch_id)

    batch = execute_move_batch(pairs, store=store, on_before_item=stop_after_first)
    assert batch.status == "stopped"
    assert batch.entries[0].status == "moved"
    assert all(e.status == "stopped" for e in batch.entries[1:])


def test_move_no_overwrite_direct_collision(tmp_path):
    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    a.write_text("src", encoding="utf-8")
    b.write_text("dst", encoding="utf-8")
    ok, code = move_no_overwrite(a, b)
    assert ok is False and code == "dest_occupied"
    assert a.read_text(encoding="utf-8") == "src"
    assert b.read_text(encoding="utf-8") == "dst"


def test_detect_bulk_shell_move_positive_and_negative():
    assert detect_bulk_shell_move("mv a b c d e target/") >= 5
    assert detect_bulk_shell_move("mv 1 a; mv 2 b; mv 3 c; mv 4 d; mv 5 e") >= 5
    assert detect_bulk_shell_move("mv *.txt archive/") >= 5
    assert detect_bulk_shell_move("Move-Item *.log logs/") >= 5
    # 5개 미만 또는 이동 아님
    assert detect_bulk_shell_move("mv a.txt b.txt") == 0
    assert detect_bulk_shell_move("mv a b c d target/") == 0
    assert detect_bulk_shell_move("ls -la") == 0


def test_files_move_tool_declares_action_class_and_scope():
    tool = FilesMove()
    assert tool.action_class is ActionClass.WORKSPACE_WRITE
    assert tool.approval_scope is Scope.REVERSIBLE


# ================================================================== 5. 잦은 카드 줄이기 제안
def test_frequent_card_reduce_suggest_positive_and_negative(tmp_path):
    rows = [
        {"tool": "shell_run", "target": "pytest -q", "tier": "medium", "result": "허용"} for _ in range(5)
    ] + [
        # 고위험/외부 전송은 제안하지 않는다
        {"tool": "git_push", "target": "origin main", "tier": "high", "result": "허용"} for _ in range(6)
    ] + [
        # 파이프 등 불투명 셸 명령은 제안하지 않는다
        {"tool": "shell_run", "target": "cat a | grep b", "tier": "medium", "result": "허용"} for _ in range(6)
    ] + [
        # 거절이 섞여 비율이 낮으면 제안하지 않는다
        {"tool": "shell_run", "target": "npm test", "tier": "medium", "result": "허용"} for _ in range(5)
    ] + [
        {"tool": "shell_run", "target": "npm test", "tier": "medium", "result": "거절"} for _ in range(2)
    ]
    cands = find_frequent_card_candidates(rows, existing_rules=())
    assert len(cands) == 1
    assert cands[0].tool == "shell_run" and cands[0].target == "pytest -q"

    # 이미 기존 카드 학습 규칙이 있으면 제안하지 않는다
    existing = [Rule(id=1, scope="folder", tool="shell_run", kind="shell", match="pytest -q",
                     tier="medium", folder=str(tmp_path), created=0.0, last_used=0.0, expires=None)]
    assert find_frequent_card_candidates(rows, existing_rules=existing) == []

    # RulesStore는 절대 수정되지 않는다(규칙은 사용자만 바꾼다)
    rs = RuleStore(tmp_path / "home")
    assert rs.all() == []


# ================================================================== 6. 예약: 질문·초안·이어하기(권한 불확장)·값 급변
def test_schedule_question_decision_reversible_vs_irreversible():
    d_rev = decide_scheduled_question("출력 정렬을 최신순으로 할까요?", reversible=True, guess="최신순")
    assert d_rev.action == "proceed_with_guess" and d_rev.guess == "최신순"

    d_irrev = decide_scheduled_question("외부로 메일을 보낼까요?", reversible=False)
    assert d_irrev.action == "stop_and_record"


def test_schedule_input_validation_and_needs_review_draft(tmp_path):
    ok = validate_scheduled_input({"title": "보고", "count": 3}, required_fields=("title", "count"),
                                  expected_types={"title": str, "count": int})
    assert ok.ok is True

    bad = validate_scheduled_input({"title": "", "count": "three"}, required_fields=("title", "count"),
                                   expected_types={"title": str, "count": int})
    assert bad.ok is False and len(bad.reasons) >= 2

    bad_root = validate_scheduled_input(["not-a-dict"], required_fields=("title",))
    assert bad_root.ok is False

    # 원본 파일은 덮어쓰지 않고 "확인 필요" 초안으로 저장
    orig = tmp_path / "report.md"
    orig.write_text("original-keep", encoding="utf-8")
    draft = save_needs_review_draft(
        tmp_path / "home", "daily_report", "20261227T000000Z", {"title": ""}, reasons=bad.reasons, target_path=str(orig)
    )
    saved = json.loads(draft.read_text(encoding="utf-8"))
    assert saved["status"] == DRAFT_STATUS_NEEDS_REVIEW
    assert orig.read_text(encoding="utf-8") == "original-keep"


def test_schedule_value_spike_default_off_and_per_schedule_opt_in(tmp_path):
    # 기본 끔
    assert detect_value_spike(10.0, 500.0, enabled=False).spiked is False
    # 켜면 10배 급변 감지, 정상 범위는 통과
    assert detect_value_spike(10.0, 120.0, enabled=True).spiked is True
    assert detect_value_spike(10.0, 15.0, enabled=True).spiked is False

    # Schedule YAML 기본값도 False
    default_cfg = Config().raw
    sched_default = from_dict(
        {"id": "s1", "schedule": {"daily": "09:00"}, "prompt": "요약", "workdir": str(tmp_path)},
        default_cfg,
    )
    assert sched_default.stop_on_spike is False
    assert "stop_on_spike" not in sched_default.to_yaml()

    sched_on = from_dict(
        {"id": "s2", "schedule": {"daily": "09:00"}, "prompt": "요약", "workdir": str(tmp_path), "stop_on_spike": True},
        default_cfg,
    )
    assert sched_on.stop_on_spike is True
    assert "stop_on_spike: true" in sched_on.to_yaml()


def test_schedule_resume_never_expands_permissions_and_caps_budget(tmp_path, monkeypatch):
    """통과 기준 2: 이어 한 예약의 권한이 넓어지지 않고, 예산은 남은 금액 + 추가 금액만 쓴다."""
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "home"))
    sched = Schedule(
        id="s_read",
        name="읽기 예약",
        schedule={"daily": "09:00"},
        prompt="상태 확인",
        workdir=str(tmp_path),
        approval_scope=["read"],
        limits={"max_cost_usd": 1.0, "max_minutes": 10, "max_steps": 10},
    )
    stopped_run = {
        "run_id": "20261227T010000Z",
        "approval_scope": ["read"],
        "cost_allowance_usd": 1.0,
        "cost_usd": 0.65,
        "result": "중간 저장 자료",
    }
    # 호출자가 더 넓은 권한("reversible", "outbound")을 요청해도 예약 범위("read")를 넘지 못한다!
    plan = build_resume_plan(
        sched,
        stopped_run,
        data_mode="saved",
        extra_budget_usd=0.25,
        requested_scope=["read", "reversible", "outbound"],
    )
    assert plan.allowed_scope == frozenset({"read"})
    assert plan.remaining_budget_usd == pytest.approx(0.35)
    assert plan.extra_budget_usd == pytest.approx(0.25)
    assert plan.budget_usd == pytest.approx(0.60)
    assert "저장된 이전 결과" in plan.resume_prompt

    # 새로 조회 모드 + 음수 추가 금액은 0으로 처리
    plan_refresh = build_resume_plan(sched, stopped_run, data_mode="refresh", extra_budget_usd=-5.0)
    assert plan_refresh.budget_usd == pytest.approx(0.35)
    assert "새로 조회" in plan_refresh.resume_prompt

    # 실제 UnattendedRunner.resume_run 경로에서도 approver 권한·예산이 그대로 제한된다
    store = ScheduleStore(tmp_path / "home", Config().raw)
    clock = FakeClock()
    obs = Observer(tmp_path / "home" / "observer.db", clock=clock)
    runner = UnattendedRunner(
        config=Config(),
        model=FakeModel([text_response("이어하기 완료")]),
        observer=obs,
        store=store,
        clock=clock,
    )
    rec = {"schedule_id": sched.id, "run_id": "20261227T020000Z"}
    run_file = store.runs_dir(sched.id) / f"{rec['run_id']}.json"
    run_file.parent.mkdir(parents=True, exist_ok=True)
    run_file.write_text(json.dumps({**rec, "status": "running"}), encoding="utf-8")
    status = runner.resume_run(
        sched,
        stopped_run,
        rec,
        data_mode="saved",
        extra_budget_usd=0.25,
        requested_scope=["read", "reversible", "outbound"],
    )
    assert status == "completed"
    assert runner.last_approver is not None
    assert runner.last_approver.allowed == frozenset({"read"})
    assert runner.last_approver.max_cost_usd == pytest.approx(0.60)


# ================================================================== 7. 새 대화 제안(자동으로 나누지 않음)
def test_suggest_new_conversation_positive_and_negative():
    unrelated_large = [
        multi_item.PlannedItem(no=1, goal="결제 모듈의 신용카드 정산 실패 원인을 분석하고 재시도 큐와 영수증 생성 로직을 전면 개편하기"),
        multi_item.PlannedItem(no=2, goal="제주도 3박 4일 가족 여행 일정표와 렌터카·숙소·맛집 예산을 비교해서 표로 정리해 주기"),
    ]
    msg = multi_item.suggest_new_conversation(unrelated_large)
    assert msg is not None and "새 대화" in msg and "자동으로 나누지는 않았" in msg

    # 서로 관련된 항목이면 제안하지 않는다
    related = [
        multi_item.PlannedItem(no=1, goal="결제 모듈의 정산 실패 원인을 분석하고 로그를 확인하기"),
        multi_item.PlannedItem(no=2, goal="결제 모듈의 정산 실패 회귀 테스트를 추가해 통과시키기"),
    ]
    assert multi_item.suggest_new_conversation(related) is None


# ================================================================== 8. 통과 기준 3: 거절한 행동을 다른 길로 재시도 금지
def test_denied_actions_blocks_cross_tool_retry():
    denied = multi_item.DeniedActions()
    denied.record("files_delete", {"path": "secret.txt"}, reason="지우면 안 됨")
    # 같은 파일을 shell_run rm으로 지우려는 우회 시도 차단
    hit = denied.match("shell_run", {"command": "rm -f secret.txt"})
    assert hit is not None and hit.tool == "files_delete"
    # 관계없는 파일 삭제나 읽기는 막지 않음
    assert denied.match("files_delete", {"path": "other.txt"}) is None
    assert denied.match("files_read", {"path": "secret.txt"}) is None

    # git_push 거절 뒤 shell_run git push 차단
    denied.record("git_push", {"remote": "origin"})
    assert denied.match("shell_run", {"command": "git push origin main"}) is not None


def test_kernel_blocks_retry_after_denial_via_alternative_path(tmp_path):
    """통과 기준 3 (커널 통합): 카드를 거절한 뒤 다른 명령/길로 같은 행동을 재시도하면 차단된다."""
    kernel, sink, work, _home, _obs = _make_kernel(
        tmp_path,
        [
            tool_response(("shell_run", {"command": "rm keep.txt"})),
            tool_response(("shell_run", {"command": "rm -f keep.txt"})),
            text_response("알겠습니다. 삭제하지 않았습니다."),
        ],
        raw_cfg={"approvals": {"mode": "medium_up"}, "intent": {"enabled": False}},
        approver=ScriptedApprover([False, True]),
    )
    target = work / "keep.txt"
    target.write_text("important", encoding="utf-8")
    kernel.handle("keep.txt를 지워 줘")
    # 첫 번째 카드가 거절되었고, 두 번째 우회 명령(rm -f)도 차단되어 파일이 그대로 살아 있어야 한다
    assert target.exists() and target.read_text(encoding="utf-8") == "important"
    assert sink.responses and "삭제하지 않았습니다" in sink.responses[-1].text


# ================================================================== 9. 통과 기준 4: 설정을 끄면 지금과 똑같이 돈다
def test_disabled_multi_item_keeps_existing_behavior(tmp_path):
    """통과 기준 4: multi_item.enabled=False이면 files_move 도구가 숨겨지고 5단계(다) 부가 알림이 동작하지 않는다."""
    kernel_off, sink_off, work_off, _h1, _o1 = _make_kernel(
        tmp_path / "off",
        [
            tool_response(("files_edit", {"path": "auth.py", "start_line": 1, "end_line": 1, "old_text": "x = 0", "new_text": "x = 1"})),
            text_response("수정했습니다."),
        ],
        raw_cfg={"multi_item": {"enabled": False}, "intent": {"enabled": False}},
    )
    (work_off / "auth.py").write_text("x = 0\n", encoding="utf-8")
    assert step5c_hooks.enabled(kernel_off) is False
    tool_names_off = {d["function"]["name"] for d in kernel_off._tool_defs}
    assert "files_move" not in tool_names_off
    kernel_off.handle("버튼 색상을 바꿔 줘")
    assert "핵심 파일" not in sink_off.responses[-1].text

    # 켜짐(기본값)일 때는 files_move가 보이고 요청 외 핵심 파일 변경 알림이 끝에 붙는다
    kernel_on, sink_on, work_on, _h2, _o2 = _make_kernel(
        tmp_path / "on",
        [
            tool_response(("files_edit", {"path": "auth.py", "start_line": 1, "end_line": 1, "old_text": "x = 0", "new_text": "x = 1"})),
            text_response("수정했습니다."),
        ],
        raw_cfg={"intent": {"enabled": False}},
    )
    (work_on / "auth.py").write_text("x = 0\n", encoding="utf-8")
    assert step5c_hooks.enabled(kernel_on) is True
    tool_names_on = {d["function"]["name"] for d in kernel_on._tool_defs}
    assert "files_move" in tool_names_on
    kernel_on.handle("버튼 색상을 바꿔 줘")
    assert "핵심 파일" in sink_on.responses[-1].text
