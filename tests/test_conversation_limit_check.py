"""2F-54 PR 7: 상한 2 확인 게이트. 가짜 공급자만 쓴다(실제 모델 호출 0회, 로그인 파일은 열지 않는다).

- 429 재시도: 대화 둘이 한 `RecoveringModel`을 같이 쓸 때 서로의 재시도를 흐트러뜨리지 않는가
- 토큰 갱신: 두 스레드가 동시에 불러도 갱신이 한 번에 하나씩, 새 갱신 토큰으로만 일어나는가
- 안내 횟수 값(`_approved_kinds` 등)이 허용 판정에 쓰이지 않는가(코드 근거와 판정 비교)
- 아직 대화별이 아닌 값: 풀리지 않은 것은 `xfail(strict)`로 못 박는다(진행 단계는 PR 8a-2). 고쳐지면 시험이 실패해
  표시를 지우게 된다. 풀린 것(요청 출처, 승인 대기 상한, 기억 한도)은 통과 시험이다(PR 8a-1).
"""

from __future__ import annotations

import ast
import threading
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from fakes import make_rig
from ohbuba import auth
from ohbuba.auth import Token
from ohbuba.gateway.hub import Gateway
from ohbuba.kernel.context import ConversationContext
from ohbuba.memory.manager import MemoryManager, MemorySettings
from ohbuba.memory.store import MemoryStore
from ohbuba.models.base import ModelRequest
from ohbuba.models.fake import text_response
from ohbuba.models.recovery import RATE, ProviderError, ProviderPause, RecoveringModel, RetryPolicy
from ohbuba.tools.files_read import FilesRead
from ohbuba.tools.shell_run import ShellRun


def request(conv: str) -> ModelRequest:
    return ModelRequest(messages=[{"role": "user", "content": "hi"}], tools=[], conv_id=conv, model="m")


class ScriptedModel:
    """대화 번호(`conv_id`)마다 정해 둔 순서대로 답하는 가짜 공급자. 429는 `ProviderError(kind=RATE)`로 올린다."""

    def __init__(self, scripts: dict[str, list[object]], barrier: threading.Barrier | None = None) -> None:
        self._scripts = {k: list(v) for k, v in scripts.items()}
        self._lock = threading.Lock()
        self._barrier = barrier
        self.calls: list[str] = []

    def complete(self, req: ModelRequest):
        with self._lock:
            self.calls.append(req.conv_id)
            step = self._scripts[req.conv_id].pop(0)
        if self._barrier is not None and len(self.calls) <= 2:
            try:  # 두 대화의 첫 호출이 같은 순간에 겹치도록 맞춘다(안 맞으면 1초 뒤 그냥 진행)
                self._barrier.wait(1)
            except threading.BrokenBarrierError:
                pass
        if isinstance(step, Exception):
            raise step
        return step


def rate(retry_after: float) -> ProviderError:
    return ProviderError("요청이 너무 많음", "429", "기다림", kind=RATE, status=429, retry_after=retry_after)


def run_pair(model, **kw):
    """대화 a, b가 한 RecoveringModel을 같이 부른다(커널이 대화들 사이에 모델 하나를 같이 쓰는 모양). 결과와 대기 기록을 돌려준다."""
    sleeps: dict[str, list[float]] = {"a": [], "b": []}
    failed: list[tuple[str, int]] = []
    shared = RecoveringModel(
        model, kw.pop("policy", RetryPolicy()),
        sleep=lambda s: sleeps[threading.current_thread().name].append(s), jitter=lambda: 0.0,
        on_failed_attempt=lambda req, exc, attempt: failed.append((req.conv_id, attempt)))
    out: dict[str, object] = {}

    def work(conv: str) -> None:
        try:
            out[conv] = shared.complete(request(conv))
        except Exception as exc:  # noqa: BLE001 - 어떤 오류든 대화별로 모은다
            out[conv] = exc

    threads = [threading.Thread(target=work, args=(c,), name=c) for c in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert not any(t.is_alive() for t in threads)
    return out, sleeps, failed


# ---------------------------------------------------------------- 429 재시도
def test_two_conversations_hitting_429_together_retry_independently_and_both_succeed():
    ok_a, ok_b = text_response("가"), text_response("나")
    model = ScriptedModel({"a": [rate(1.0), rate(1.0), ok_a], "b": [rate(3.0), ok_b]}, threading.Barrier(2))
    out, sleeps, failed = run_pair(model)
    assert out == {"a": ok_a, "b": ok_b}  # 둘 다 결국 성공
    assert sleeps == {"a": [1.0, 1.0], "b": [3.0]}  # 각자 자기 Retry-After만큼, 서로의 횟수는 세지 않는다
    assert sorted(failed) == [("a", 1), ("a", 2), ("b", 1)]  # 실패 기록에는 그 요청의 대화 번호가 붙는다


def test_one_conversation_running_out_of_429_retries_pauses_only_itself():
    ok_b = text_response("나")
    policy = RetryPolicy(max_attempts_429=2)
    model = ScriptedModel({"a": [rate(0.1)] * 3, "b": [rate(0.1), ok_b]}, threading.Barrier(2))
    out, _sleeps, _failed = run_pair(model, policy=policy)
    assert isinstance(out["a"], ProviderPause) and out["b"] == ok_b  # a만 멈추고 b는 영향 없음


# ---------------------------------------------------------------- 토큰 갱신
def _refresh_server(delay: float = 0.05):
    """갱신 요청을 한 번에 하나씩만 받아야 하는 가짜 서버. 갱신 토큰을 돌려가며(ref-N) 바꾼다."""
    state = {"inflight": 0, "max_inflight": 0, "seen": [], "n": 0}
    lock = threading.Lock()

    def handler(req: httpx.Request) -> httpx.Response:
        sent = parse_qs(req.content.decode())["refresh_token"][0]
        with lock:
            state["inflight"] += 1
            state["max_inflight"] = max(state["max_inflight"], state["inflight"])
            state["seen"].append(sent)
            state["n"] += 1
            n = state["n"]
            current_ok = sent == f"ref-{n}"  # 가장 최근에 받은 갱신 토큰으로만 갱신된다(옛 것은 무효)
        threading.Event().wait(delay)
        with lock:
            state["inflight"] -= 1
        if not current_ok:
            return httpx.Response(400, json={"error": "invalid_grant"})
        return httpx.Response(200, json={"access_token": f"acc-{n + 1}", "refresh_token": f"ref-{n + 1}",
                                         "expires_in": 3600})

    return handler, state


def _call_together(force: bool, handler) -> list[object]:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    results: list[object] = [None, None]
    start = threading.Barrier(2)

    def work(i: int) -> None:
        start.wait(2)
        try:
            results[i] = auth.get_access_token(force_refresh=force, http=client)
        except Exception as exc:  # noqa: BLE001
            results[i] = exc

    threads = [threading.Thread(target=work, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    client.close()
    return results


def test_two_threads_with_an_expiring_token_refresh_only_once():
    auth.save_token(Token("acc-1", "ref-1", auth.now_ms() + 1000, "me"))
    handler, state = _refresh_server()
    results = _call_together(False, handler)
    assert results == ["acc-2", "acc-2"]  # 둘 다 같은 새 토큰을 받는다
    assert state["seen"] == ["ref-1"] and state["max_inflight"] == 1  # 갱신 요청은 한 번뿐


def test_two_threads_forcing_refresh_do_it_one_after_another_with_the_newest_refresh_token():
    auth.save_token(Token("acc-1", "ref-1", auth.now_ms() + 3_600_000, "me"))
    handler, state = _refresh_server()
    results = _call_together(True, handler)
    assert sorted(results) == ["acc-2", "acc-3"]  # 둘 다 성공(옛 갱신 토큰으로 두 번 보내 거절당하지 않음)
    assert state["seen"] == ["ref-1", "ref-2"] and state["max_inflight"] == 1
    assert auth.load_token().refresh == "ref-3"


# ---------------------------------------------------------------- 안내 횟수 값은 허용 판정에 쓰이지 않는다
COUNTERS = ("_approved_kinds", "_learn_offered", "_mode_hint_shown", "_nongit_new_noted", "_shell_note_shown")
GATE_PY = Path(auth.__file__).parent / "safety" / "gate.py"


def _functions_using(attr: str) -> set[str]:
    tree = ast.parse(GATE_PY.read_text(encoding="utf-8"))
    found: set[str] = set()
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef):
            for node in ast.walk(fn):
                if isinstance(node, ast.Attribute) and node.attr == attr and isinstance(node.value, ast.Name) \
                        and node.value.id == "self":
                    found.add(fn.name)
    return found


def test_counter_values_are_read_only_where_notes_and_buttons_are_made():
    """코드 근거: 이 값들을 읽는 함수가 안내·버튼·카운트를 만드는 곳뿐이다(허용 판정 함수가 아니다)."""
    allowed_users = {
        "_approved_kinds": {"__init__", "learning_suggestions", "_remember_options", "_after_approval"},
        "_learn_offered": {"__init__", "learning_suggestions"},
        "_mode_hint_shown": {"__init__", "mode_hint"},
        "_nongit_new_noted": {"__init__", "review"},
        "_shell_note_shown": {"__init__", "review"},
    }
    got = {attr: _functions_using(attr) for attr in COUNTERS}
    # 함수 이름은 코드가 바뀌면 달라질 수 있으니, 모르는 함수가 끼면 이 시험이 알려 준다(허용 판정 쪽이면 막아야 한다)
    for attr, names in got.items():
        assert names <= allowed_users[attr], (attr, names)
    decision = (GATE_PY.parent / "decision.py").read_text(encoding="utf-8")
    approval = (GATE_PY.parent / "approval.py").read_text(encoding="utf-8")
    for attr in COUNTERS:
        assert attr not in decision and attr not in approval  # 판정 엔진과 카드 승인부는 이 값을 모른다


def _verdicts(k) -> list[tuple]:
    work = Path(k._env.workspace.original_root)
    (work / "a.txt").write_text("x", encoding="utf-8")
    out = []
    for tool, args in ((FilesRead(), {"path": str(work / "a.txt")}), (ShellRun(), {"command": "ls"}),
                       (ShellRun(), {"command": "rm -rf ./nothing-here"}), (ShellRun(), {"command": "curl http://x.invalid"})):
        v = k._gate.review(tool, args, k._env, run_id=1, user_texts=[])
        out.append((tool.name, v.proceed, v.carded, v.scope, v.protected))
    return out


def test_pre_filled_counters_do_not_change_any_verdict(tmp_path):
    (tmp_path / "f").mkdir()
    (tmp_path / "p").mkdir()
    fresh = make_rig(tmp_path / "f", [text_response("x")]).kernel
    poked = make_rig(tmp_path / "p", [text_response("x")]).kernel
    g = poked._gate
    g._approved_kinds = {("shell_run", c, "", str(poked._env.workspace.original_root.as_posix())): 99
                         for c in ("ls", "rm -rf ./nothing-here", "curl http://x.invalid")}
    g._learn_offered = set(g._approved_kinds)
    g._mode_hint_shown = g._nongit_new_noted = g._shell_note_shown = True
    assert _verdicts(poked) == _verdicts(fresh)  # 같은 호출은 같은 판정(허용 횟수를 99번으로 채워도 카드가 사라지지 않는다)


# ---------------------------------------------------------------- 아직 대화별이 아닌 값(PR 8a가 풀 것)
def _two_threads(fn_a, fn_b):
    """a와 b가 각자 값을 정한 뒤 서로 만난 다음 읽는다. 값이 대화별이면 각자 자기 것이 읽힌다."""
    meet = threading.Barrier(2)
    out: dict[str, object] = {}

    def run(name: str, fn) -> None:
        out[name] = fn(meet)

    threads = [threading.Thread(target=run, args=(n, f)) for n, f in (("a", fn_a), ("b", fn_b))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    return out


def test_turn_origin_is_per_conversation(tmp_path):
    k = make_rig(tmp_path, [text_response("x")]).kernel
    ca, cb = ConversationContext(session=None), ConversationContext(session=None)  # 두 대화의 컨텍스트(PR 8a-1)

    def remote(meet):
        with k.use_context(ca):
            k.turn_origin = ("telegram", "u1")
            meet.wait(2)
            return k._turn_remote()

    def local(meet):
        with k.use_context(cb):
            k.turn_origin = ("web", None)
            meet.wait(2)
            return k._turn_remote()

    assert _two_threads(remote, local) == {"a": True, "b": False}


def _hub_with_two_conversations():
    gw = Gateway()
    gw.register_conversation("a")
    gw.register_conversation("b")
    return gw


def test_hub_limit_survives_another_conversations_task_start():
    gw = _hub_with_two_conversations()
    sa, sb = gw._state_for("a"), gw._state_for("b")
    bound = gw.__dict__.setdefault("_bound", threading.local())

    def a_side(meet):
        bound.st = sa
        gw.limit_reached = "승인 대기 상한"
        gw.waited_sec = 90.0
        meet.wait(2)
        meet.wait(2)  # b가 새 작업을 시작한 다음
        return gw.limit_reached, gw.waited_sec

    def b_side(meet):
        bound.st = sb
        meet.wait(2)
        gw.begin_task()
        meet.wait(2)
        return None

    assert _two_threads(a_side, b_side)["a"] == ("승인 대기 상한", 90.0)  # b의 새 작업이 a의 상한 표시와 대기 시간을 지우지 않는다


@pytest.mark.xfail(strict=True, reason="PR 8a-2: 진행 단계(progress_steps)는 아직 허브에 하나뿐이라 새 작업이 지운다")
def test_hub_progress_steps_survive_another_conversations_task_start():
    gw = _hub_with_two_conversations()
    sa, sb = gw._state_for("a"), gw._state_for("b")
    bound = gw.__dict__.setdefault("_bound", threading.local())

    def a_side(meet):
        bound.st = sa
        gw.progress_event("tool", "a가 한 일")
        gw.progress_event("tool", "a가 한 일 둘")
        meet.wait(2)
        meet.wait(2)
        return len(gw.progress_steps)  # b의 시작이 a의 단계를 지우면 b의 시작 줄 하나만 남는다

    def b_side(meet):
        bound.st = sb
        meet.wait(2)
        gw.begin_task()
        meet.wait(2)
        return None

    assert _two_threads(a_side, b_side)["a"] == 2


@pytest.mark.xfail(strict=True, reason="PR 8a-1 세 번째 커밋: 기억 저장의 한도 검사와 쓰기가 한 잠금 안에 없다")
def test_memory_limit_holds_when_two_conversations_save_at_the_same_time(tmp_path):
    settings = MemorySettings(max_entries=1, max_saves_per_day=10, require_evidence=False, save_mode="auto")
    manager = MemoryManager(MemoryStore(tmp_path, "proj"), settings, "s")
    meet = threading.Barrier(2)
    real_active = manager.store.active

    def active_then_meet():
        entries = real_active()  # 한도 검사가 읽은 값을 쥔 채 서로 만난다
        try:
            meet.wait(1)
        except threading.BrokenBarrierError:
            pass
        return entries

    manager.store.active = active_then_meet
    errors: list[Exception] = []

    def save(text: str) -> None:
        try:
            manager.save(text, scope="user", evidence="", observed=False, user_texts=[])
        except Exception as exc:  # noqa: BLE001 - 한도에 막힌 쪽
            errors.append(exc)

    threads = [threading.Thread(target=save, args=(f"기억 {i}",)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    manager.store.active = real_active
    assert len(real_active()) == 1 and len(errors) == 1  # 하나만 저장되고 하나는 한도에 막혀야 한다
