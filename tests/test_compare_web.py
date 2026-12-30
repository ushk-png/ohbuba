"""웹을 거친 방법 비교: 켜기, 담기, 제안, [비교 실행], 적용, 지켜보기, 중지. 모델은 가짜."""

from __future__ import annotations

import json
import sys
import threading

import pytest

from ohbuba.compare import method_lines, runner
from ohbuba.compare import web as compare_web
from ohbuba.compare.store import Store
from ohbuba.config import ohbuba_home
from ohbuba.kernel import intent_hooks
from ohbuba.knowhow import links
from ohbuba.knowhow.store import KnowhowStore
from ohbuba.models.base import ModelResponse, Usage
from ohbuba.models.fake import text_response
from test_compare_runner import FIX, MARK, Solver, _problem
from test_integration import wait_for
from test_settings_basic_screen import post
from test_usability import _close, _stack


@pytest.fixture(autouse=True)
def as_mac(monkeypatch):
    """비교 실행은 macOS에서만 된다. Linux CI에서도 실행 길을 시험하게 값을 바꿔 끼운다(Windows는 그대로)."""
    if sys.platform != "win32":
        monkeypatch.setattr(runner, "PLATFORM", "darwin")


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_refused_outside_macos(web, monkeypatch, platform):
    monkeypatch.setattr(runner, "PLATFORM", platform)
    model = web.kernel._model = Solver()
    turn_on(web)
    for n in range(5):
        _problem(n)
    act(web, op="propose", type_id=FIX, cells=["재현한다. " + MARK, "통과하는가", "다시 적는다"])
    version = view(web)["versions"][0]["id"]
    assert "macOS에서만" in view(web)["blocked"]
    assert "macOS에서만" in act(web, op="preview", kind="method", ref=version)["preview"]["blocked"]
    assert "macOS에서만" in act(web, op="run", kind="method", ref=version)["error"]
    assert not view(web)["running"] and view(web)["runs"] == [] and not model.requests


@pytest.fixture
def web(tmp_path, ohbuba_home, monkeypatch):
    s = _stack(tmp_path, ohbuba_home, [text_response("원래 답")] * 4, monkeypatch, telegram=False)
    s.config.raw.setdefault("intent", {})["enabled"] = True
    yield s
    _close(s)


def view(s):
    token = json.loads(s.req("GET", "/api/connections")[1])["csrf"]
    resp, raw = s.req("GET", "/api/compare", headers={"X-OhBuba-CSRF": token})
    assert resp.status == 200, raw
    return json.loads(raw)


def act(s, **body):
    status, out = post(s, "/api/compare", body)
    assert status == 200, out
    return out


def turn_on(s):
    status, out = post(s, "/api/config", {"changes": {"compare.enabled": True}})
    assert status == 200, out
    if "confirm" in out:
        post(s, "/api/config/confirm", {"id": out["confirm"]["id"]})


def test_off_by_default_and_on_without_restart(web):
    model = web.kernel._model = Solver()
    assert view(web) == {"enabled": False}
    assert "꺼져" in act(web, op="run", kind="method", ref=1)["error"]
    turn_on(web)
    shown = view(web)
    assert shown["enabled"] and len(shown["types"]) == 8 and shown["limits"]["run_usd"] == 5
    assert shown["limits"]["month_usd"] == 30 and not model.requests


def test_needs_csrf_and_this_computer_session(web):
    resp, _ = web.req("GET", "/api/compare")
    assert resp.status == 403
    status, _ = post(web, "/api/compare", {"op": "run", "kind": "method", "ref": 1}, csrf=False)
    assert status == 403


def test_propose_compare_apply_revert(web):
    model = web.kernel._model = Solver()
    turn_on(web)
    for n in range(5):
        _problem(n)
    assert "막았어요" in act(web, op="propose", type_id=FIX, cells=["승인 없이 고친다", "a", "b"])["error"]
    act(web, op="propose", type_id=FIX, cells=["재현한다. " + MARK, "통과하는가", "다시 적는다"])
    version = view(web)["versions"][0]
    shown = act(web, op="preview", kind="method", ref=version["id"])["preview"]
    assert shown["problems"] == 5 and shown["max_runs"] == 45 and not shown["blocked"]
    assert shown["notice"] == "이 비교로는 좋아진 것을 거의 확인하기 어렵습니다. 참고용으로 보세요."
    assert not model.requests, "누르기 전에는 모델을 부르지 않는다"
    if runner.supported():
        return
    assert act(web, op="run", kind="method", ref=version["id"])["ok"]
    assert "이미" in act(web, op="run", kind="method", ref=version["id"])["error"]
    assert wait_for(lambda: not view(web)["running"], "비교 끝", 600)  # 작업 프로세스 수십 개를 띄운다. 병렬 시험에서는 느리다
    run = view(web)["runs"][0]
    assert run["state"] == "done" and run["verdict"]["result"] == "지켜보는 중", run
    assert run["notice"] == shown["notice"]
    assert run["cost_usd"] > 0 and view(web)["limits"]["month_spent_usd"] > 0
    assert method_lines.active(ohbuba_home()) == {}, "비교만으로는 적용되지 않는다"
    assert act(web, op="apply", id=version["id"])["ok"]
    assert FIX in method_lines.active(ohbuba_home())
    watching = view(web)["watching"][0]
    assert watching["runs"] == 0 and watching["need"] == 10
    assert act(web, op="revert", id=version["id"])["ok"] and method_lines.active(ohbuba_home()) == {}


def test_stop_ends_without_a_verdict(web):
    if runner.supported():
        pytest.skip("실행 자체가 없는 OS")
    release = threading.Event()

    def slow(request):
        release.wait(30)
        return ModelResponse(text="성공", usage=Usage(input_tokens=1, output_tokens=1, cached_tokens=0),
                             finish_reason="stop")

    model = web.kernel._model = Solver(slow)
    turn_on(web)
    for n in range(5):
        _problem(n)
    act(web, op="propose", type_id=FIX, cells=["재현한다. " + MARK, "통과하는가", "다시 적는다"])
    act(web, op="run", kind="method", ref=view(web)["versions"][0]["id"])
    assert wait_for(lambda: model.requests, "첫 호출", 120)
    act(web, op="stop")
    release.set()
    assert wait_for(lambda: not view(web)["running"], "중지", 120)
    run = view(web)["runs"][0]
    assert run["state"] == "stopped" and run["verdict"]["result"] == "비교 보류"
    assert len(model.requests) == 1


def test_edit_and_delete_a_problem(web):
    turn_on(web)
    number = _problem(1)["id"]
    act(web, op="edit", id=number, text="새 글 /Users/someone/x", checks=[{"kind": "unchanged"}])
    row = view(web)["problems"][0]
    assert row["edition"] == 2 and "someone" not in row["text"] and row["checks"] == [{"kind": "unchanged"}]
    assert act(web, op="edit", id=number, checks=[])["error"]
    act(web, op="delete", id=number)
    assert view(web)["problems"] == [] and Store(ohbuba_home()).problems() == []


def test_type_stats_keeps_config_numbers_apart(web):
    web.kernel._model = Solver(lambda request: '답\n@@intent {"relation":"새 일","items":[{"goal":"g","type":"고치기"}]}')
    turn_on(web)

    def say(n):
        post(web, "/message", {"text": f"고쳐 줘 {n}"})
        assert wait_for(lambda: len(web.observer.rows("runs")) >= n and web.gateway.queue.running is None, "실행 끝", 60)

    say(1)
    web.kernel._model_name = "other-model"
    say(2)
    token = json.loads(web.req("GET", "/api/connections")[1])["csrf"]
    methods = json.loads(web.req("GET", "/api/type_stats", headers={"X-OhBuba-CSRF": token})[1])["methods"]
    fix = next(m for m in methods if m["type_id"] == FIX)
    assert [s["total"] for s in fix["segments"]] == [1, 1]
    assert fix["segments"][0]["config_no"] != fix["segments"][1]["config_no"]


def test_suspect_knowhow_is_compared_with_and_without(web):
    """의심 노하우: 바꾸기 전에는 붙고 바꾼 뒤에는 빠진다. 실제 노하우 파일은 바뀌지 않고 끄지도 않는다."""
    line = "타임아웃은 재현 시험을 먼저 쓴다"
    model = web.kernel._model = Solver(lambda request: "성공" if line in json.dumps(
        request.messages, ensure_ascii=False) else "모름")
    turn_on(web)
    web.kernel._config.raw["knowhow_link"] = {"enabled": True}
    item = KnowhowStore(ohbuba_home(), "p").add(line, scope="user")
    links.edit_meta(ohbuba_home(), item.id, lambda r: r.update(
        words=["타임아웃"], blamed=[1, 2], uses=[{"run_id": 1, "date": "2026-12-01"}]))
    intent_hooks.store(web.kernel)._db.execute(
        "INSERT INTO intent_items (run_id, conversation_id, no, goal, type) VALUES (1, 'c', 1, 'g', ?)", (FIX,))
    for n in range(5):
        _problem(n, text=f"타임아웃 {n}을 고쳐 줘")
    assert view(web)["suspects"] == [{"ref": item.id, "text": line}]
    before = (ohbuba_home() / "safety" / "knowhow.jsonl").read_bytes(), links.load_meta(ohbuba_home())
    assert act(web, op="preview", kind="knowhow", ref=item.id)["preview"]["problems"] == 5
    assert not model.requests
    if runner.supported():
        return
    act(web, op="run", kind="knowhow", ref=item.id)
    assert wait_for(lambda: not view(web)["running"], "비교 끝", 600)
    run = view(web)["runs"][0]
    assert run["state"] == "done", run
    first = run["problems"][0]
    assert (first["before"], first["after"]) == (3, 0), run  # 뺀 쪽에서 새로 실패
    assert ((ohbuba_home() / "safety" / "knowhow.jsonl").read_bytes(), links.load_meta(ohbuba_home())) == before
    assert view(web)["suspects"] == [{"ref": item.id, "text": line}]


def test_view_keeps_the_result_when_the_run_ends_while_it_reads(web, monkeypatch):
    """기록을 읽은 직후 비교가 끝나도 끝난 판정을 '꺼짐'으로 덮지 않는다."""
    turn_on(web)
    store = Store(ohbuba_home())
    record = {"id": 1, "kind": "version", "ref": "v", "type_id": FIX, "state": "running"}
    store.put(store.runs_path, record)
    alive = [True]
    rows = Store.rows

    def rows_then_finish(self, path):
        found = rows(self, path)
        if path == self.runs_path and alive[0]:
            alive[0] = False
            self.put(path, {**record, "state": "done"})
        return found

    class Job:
        def running(self):
            return alive[0]

    monkeypatch.setattr(Store, "rows", rows_then_finish)
    compare_web.view(web.kernel, Job())
    assert rows(store, store.runs_path)[0]["state"] == "done"
