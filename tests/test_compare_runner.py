"""8단계 비교 실행: 가짜 모델이 진짜 작업 프로세스를 거쳐 문제를 푼다. 임시 HOME·OHBUBA_HOME, 실제 모델 호출 없음."""

import sys
import threading

import pytest

from fakes import make_rig
from ohbuba.compare import method_lines, runner
from ohbuba.compare.store import Store
from ohbuba.config import DEFAULTS, Config, _merge, ohbuba_home
from ohbuba.models.base import ModelResponse, Usage

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="작업 프로세스 격리가 Windows에서는 안 된다")

ON = {"compare": {"enabled": True, "run_limit_usd": 5, "month_limit_usd": 30}}
FIX = 7  # 고치기
MARK = "표시를 남긴다"


class Solver:
    """방법표에 MARK가 있으면 '성공'이라고 답하는 가짜 모델. 호출마다 요청을 적는다."""

    def __init__(self, reply=None, usage=None):
        self.requests = []
        self.lock = threading.Lock()
        self.reply = reply or (lambda request: "성공" if MARK in request.messages[0]["content"] else "모름")
        self.usage = usage or Usage(input_tokens=100, output_tokens=10, cached_tokens=0)

    def complete(self, request):
        with self.lock:
            self.requests.append(request)
        out = self.reply(request)
        if isinstance(out, ModelResponse):
            return out
        return ModelResponse(text=out, usage=self.usage, finish_reason="stop")


@pytest.fixture(autouse=True)
def as_mac(monkeypatch):
    """비교 실행은 macOS에서만 된다. Linux CI에서도 시험하게 값을 바꿔 끼운다."""
    monkeypatch.setattr(runner, "PLATFORM", "darwin")


def _kernel(tmp_path, model, config=ON):
    tmp_path.mkdir(exist_ok=True)
    rig = make_rig(tmp_path, [], config=Config(_merge(DEFAULTS, config)))
    rig.kernel._model = model
    return rig


def _problem(number, type_id=FIX, checks=None, files=None, text="", **extra):
    store = Store(ohbuba_home())
    row = {"type_id": type_id, "title": f"문제 {number}", "text": text or f"문제 {number}을 풀어 줘",
           "checks": checks or [{"kind": "answer_has", "any": ["성공"]}], "web": False, "source_run": number,
           "project": "", **extra}
    return store.add(row, files or {}, {})


def _proposal():
    return method_lines.propose(ohbuba_home(), FIX, ["재현한다. " + MARK, "통과하는가", "다시 적는다"])


def _compare(rig, version, stop=None):
    plan = runner.plan(rig.kernel, "method", version["id"])
    return runner.Comparison(rig.kernel, plan, stop or threading.Event()).run()


def test_needs_five_problems_of_the_method(tmp_path):
    rig = _kernel(tmp_path, Solver())
    version = _proposal()
    for n in range(4):
        _problem(n)
    with pytest.raises(runner.Refused, match="5개"):
        runner.plan(rig.kernel, "method", version["id"])


def test_nothing_is_called_until_run(tmp_path):
    model = Solver()
    rig = _kernel(tmp_path, model)
    version = _proposal()
    for n in range(5):
        _problem(n)
    shown = runner.preview(rig.kernel, "method", version["id"])
    assert shown["problems"] == 5 and shown["run_limit_usd"] == 5 and not shown["blocked"]
    assert model.requests == []


def reply_by_problem(request):
    """"고칠"이 든 문제는 고친 방법표(MARK)에서만 성공한다. 나머지는 늘 성공한다."""
    asked = "\n".join(str(m.get("content")) for m in request.messages if m.get("role") == "user")
    return "모름" if "고칠" in asked and MARK not in request.messages[0]["content"] else "성공"


def _set(rig):
    version = _proposal()
    _problem(0, text="고칠 문제")
    for n in range(1, 5):
        _problem(n)
    _problem(5, type_id=1)
    _problem(6, type_id=2, checks=[{"kind": "answer_has", "any": ["없는말"]}])  # 늘 실패: 이번에는 쓰지 않는다
    return version


def test_before_after_counts_verdict_cost_and_reuse(tmp_path):
    model = Solver(reply_by_problem)
    rig = _kernel(tmp_path, model)
    version = _set(rig)
    kept = {p["id"] for p in Store(ohbuba_home()).problems()}
    result = _compare(rig, version)
    assert result["state"] == "done", result["note"]
    first = result["problems"][0]
    assert first["before"] == [False] * 3 and first["after"] == [True] * 6  # 새로 통과해 보여 3번 더
    assert all(p["before"] == [True] * 3 and p["after"] == [True] * 3 for p in result["problems"][1:])
    one, two = result["others"]
    assert one["after"] == [True] * 3 and two["skipped"] and two["after"] == []
    assert result["verdict"]["result"] == "지켜보는 중" and result["verdict"]["fixed"] == [0]
    assert result["config"]["before"] != result["config"]["after"]  # 방법표가 다르면 설정 번호가 다르다
    assert {p["id"] for p in Store(ohbuba_home()).problems()} == kept  # 문제는 버리지 않는다
    calls = rig.kernel._observer.db.execute("SELECT purpose, cost_usd FROM calls").fetchall()
    assert len(calls) == len(model.requests) and {c["purpose"] for c in calls} == {"compare"}
    assert result["cost_usd"] == pytest.approx(sum(c["cost_usd"] for c in calls), abs=1e-3) and result["cost_usd"] > 0

    used = len(model.requests)
    again = _compare(rig, version)
    assert all(p["reused"] for p in again["problems"])
    assert len(model.requests) - used < used / 2 + 6


def test_run_limit_stops_before_passing_and_holds(tmp_path):
    model = Solver(reply_by_problem)
    limit = {"compare": {"enabled": True, "run_limit_usd": 0.05, "month_limit_usd": 30}}
    rig = _kernel(tmp_path, model, limit)
    version = _set(rig)
    result = _compare(rig, version)
    assert result["state"] == "held" and result["verdict"]["result"] == "비교 보류"
    assert "1회 비교 상한" in result["note"]
    assert runner.month_spent(rig.kernel) <= 0.05


def test_month_limit_and_daily_budget_stop_before_the_first_call(tmp_path):
    for n, config in enumerate(({"compare": {"enabled": True, "month_limit_usd": 0.001}},
                                {**ON, "budget": {"daily_usd": 0.001}})):
        model = Solver()
        rig = _kernel(tmp_path / str(n), model, config)
        version = _proposal() if n == 0 else method_lines.versions(ohbuba_home())[-1]
        if n == 0:
            _set_problems = [_problem(i) for i in range(5)]
        result = _compare(rig, version)
        assert result["state"] == "held" and model.requests == [], result["note"]


def test_stop_leaves_it_unjudged_and_keeps_the_cost(tmp_path):
    stop = threading.Event()

    def reply(request):
        stop.set()
        return "성공"

    model = Solver(reply)
    rig = _kernel(tmp_path, model)
    version = _set(rig)
    result = _compare(rig, version, stop)
    assert result["state"] == "stopped" and result["verdict"]["result"] == "비교 보류"
    assert len(model.requests) == 1 and runner.month_spent(rig.kernel) > 0


def test_a_call_left_behind_by_a_forced_quit_is_counted(tmp_path):
    rig = _kernel(tmp_path, Solver())
    store = Store(ohbuba_home())
    store.append(store.spend_path, {"id": "x", "estimate": 0.25, "model": "m", "ts": rig.kernel._clock.time()})
    runner.settle_leftovers(rig.kernel)
    assert runner.month_spent(rig.kernel) == 0.25 and not store.spend_path.exists()


def test_second_press_is_refused_while_running(tmp_path):
    gate = threading.Event()

    def reply(request):
        gate.wait(30)
        return "성공"

    rig = _kernel(tmp_path, Solver(reply))
    version = _set(rig)
    one = runner.Runner()
    one.start(rig.kernel, "method", version["id"])
    with pytest.raises(runner.Refused, match="이미"):
        one.start(rig.kernel, "method", version["id"])
    one.stop()
    gate.set()
    one.wait(60)
    assert not one.running()


def test_a_new_looking_failure_in_another_method_is_run_three_more_times(tmp_path):
    def reply(request):
        asked = "\n".join(str(m.get("content")) for m in request.messages if m.get("role") == "user")
        if "깨질" in asked and MARK in request.messages[0]["content"]:
            return "모름"
        return reply_by_problem(request)

    rig = _kernel(tmp_path, Solver(reply))
    version = _proposal()
    _problem(0, text="고칠 문제")
    for n in range(1, 5):
        _problem(n)
    _problem(5, type_id=1, text="깨질 문제")
    assert runner.preview(rig.kernel, "method", version["id"])["max_runs"] == (5 + 1) * 3 * 3
    result = _compare(rig, version)
    assert result["state"] == "done", result["note"]
    other, = result["others"]
    assert other["before"] == [True] * 3 and other["after"] == [False] * 6
    assert result["verdict"]["others_drop"] == 3  # 통과 감소는 처음 3번으로만
