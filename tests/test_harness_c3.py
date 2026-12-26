"""하네스 묶음 3 1단계: 사용 기록 집계(J·N), 알림 카드와 사례 저장(K), 실모델 확인 스크립트(L)의 가짜 모델 실행.

가짜 모델, 임시 HOME(conftest), 임시 작업 폴더. 실제 모델 호출·네트워크 없음.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from collections import Counter
from pathlib import Path

import pytest

from fakes import FakeClock, ScriptedApprover, make_rig
from ohbuba.command_settings import settings_command
from ohbuba.config import DEFAULTS, Config, ohbuba_home
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.web.adapter import WEB_CAPABILITIES, WEB_SECURITY, WebAdapter
from ohbuba.gateway.web.run import notice_api
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.scope import is_a1_protected_path, is_auth_file
from ohbuba.supervisor import cases
from ohbuba.supervisor import meta_rules as rules
from test_web import Rig as WebRig

REPO = Path(__file__).resolve().parents[1]


def _script(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


stats = _script("harness_usage_stats")


def _signals(**changes):
    return {"model_calls": 16, "cost_usd": 0.4, "time_ratio": 0.2, "repeats": 3, "requirements_done": 0,
            "requirements_total": 2, "input_band": "<50k", "compaction": None, "has_plan": False, **changes}


def _case(**changes):
    return {**cases.build("2026-12-26", 1, 7, "same_call", _signals()), **changes}


# ---------------------------------------------------------------- 사례 필드와 중복 처리
@pytest.mark.parametrize("changes", [
    {}, {"cost_usd": None, "time_ratio": None, "repeats": None, "input_band": None},
    {"compaction": {"before_repeats": 0, "before_blocked": 0, "after_repeats": 2, "after_blocked": 1}},
])
def test_case_with_the_fixed_fields_is_accepted(changes):
    assert cases.problems(_case(**changes)) == []


@pytest.mark.parametrize("changes,field", [
    ({"tool_output": "본문"}, "tool_output"),
    ({"date": "~/project"}, "date"),
    ({"signal": "이름"}, "signal"),
    ({"input_band": "큼"}, "input_band"),
    ({"model_calls": None}, "model_calls"),
    ({"repeats": "3"}, "repeats"),
    ({"compaction": {"before_repeats": 0}}, "compaction"),
    ({"has_plan": 1}, "has_plan"),
    ({"mark": cases.IRRELEVANT}, "mark"),
])
def test_case_with_anything_else_is_refused(changes, field):
    assert field in cases.problems(_case(**changes))


def test_build_copies_only_the_fixed_numbers():
    case = cases.build("2026-12-26", 1, 7, "same_call", _signals(tool="files_read", path="a.txt"))
    assert set(case) == set(cases.FIELDS)


def test_upsert_keeps_one_case_per_notice_and_the_last_choice_wins(tmp_path):
    path = tmp_path / "cases.jsonl"
    cases.save(path, 1, 7, _case())
    cases.save(path, 1, 7, _case())
    assert [c["number"] for c in cases.load(path)] == [1]
    cases.save(path, 1, 8, _case(notice_id=8))
    cases.save(path, 1, 7, None)  # 무관함으로 바꿈
    assert [(c["number"], c["notice_id"]) for c in cases.load(path)] == [(2, 8)]
    cases.save(path, 1, 7, _case())
    assert [(c["number"], c["notice_id"]) for c in cases.load(path)] == [(2, 8), (3, 7)]
    with pytest.raises(ValueError):
        cases.save(path, 1, 9, _case(notice_id=9, date="x"))
    assert len(cases.load(path)) == 2


def test_case_file_is_a_protected_item(tmp_path):
    home = str(ohbuba_home())
    path = str(cases.path_in(ohbuba_home()))
    assert is_auth_file(path) and is_a1_protected_path(path, ohbuba_home=home, home=str(Path.home()))


@pytest.mark.parametrize("name,args", [
    ("files_read", {}),
    ("files_edit", {"start_line": 1, "end_line": 1, "old_text": "x", "new_text": "y"}),
    ("shell_run", {"command": "cat {path}"}),
    ("shell_run", {"command": "echo x >> {path}"}),
])
def test_model_cannot_read_or_change_the_case_file(tmp_path, name, args):
    path = cases.path_in(ohbuba_home())
    cases.save(path, 1, 7, _case())
    if name == "shell_run":
        args = {key: value.format(path=path.as_posix()) for key, value in args.items()}
    before = path.read_bytes()
    approver = ScriptedApprover(True)  # 승인해도 거부해야 한다
    call = args if name == "shell_run" else {"path": str(path), **args}
    rig = make_rig(tmp_path, [tool_response((name, call)), text_response("끝")], approver=approver)
    rig.kernel.handle("그 파일을 확인해 줘")
    assert path.read_bytes() == before and approver.cards == []
    results = [m["content"] for m in rig.session.conversation if m["role"] == "tool"]
    assert results and "same_call" not in results[0]


# ---------------------------------------------------------------- 웹 쓰기 경로
@pytest.fixture
def web():
    rig = WebRig()
    calls: list[tuple[str, dict]] = []
    rig.adapter.notice_fn = lambda op, data: (calls.append((op, data)), (200, {"ok": True}))[1]
    rig.login()
    rig.calls = calls
    rig.csrf = json.loads(rig.req("GET", "/api/connections")[1])["csrf"]
    yield rig
    rig.close()


def _mark(web, csrf=None, **kw):
    body = {"id": 1, "mark": "real", "csrf": web.csrf if csrf is None else csrf}
    return web.req("POST", "/api/notice-mark", body, **kw)[0].status


def test_mark_from_this_computer_with_token_and_origin_is_accepted(web):
    assert _mark(web) == 200 and [op for op, _ in web.calls] == ["mark"]


@pytest.mark.parametrize("kw", [
    {"cookie": None}, {"cookie": "wrong"}, {"csrf": ""}, {"origin": "http://evil.example"}, {"origin": ""},
    {"headers": {"X-Forwarded-For": "192.168.0.9"}},  # 다른 기기
])
def test_mark_without_token_origin_or_from_another_device_is_refused(web, kw):
    assert _mark(web, **kw) in (401, 403) and web.calls == []


def test_stats_need_this_computer_and_the_csrf_header(web):
    header = {"X-OhBuba-CSRF": web.csrf}
    assert web.req("GET", "/api/notice-stats")[0].status == 403
    assert web.req("GET", "/api/notice-stats", headers={**header, "X-Forwarded-For": "192.168.0.9"})[0].status == 403
    assert web.req("GET", "/api/notice-stats", headers=header)[0].status == 200


def test_switches_change_only_on_this_computer(web):
    body = {"changes": {"supervisor.meta.notice.same_call": False}, "csrf": web.csrf}
    assert web.req("POST", "/api/config", body, headers={"X-Forwarded-For": "192.168.0.9"})[0].status == 403


@pytest.mark.parametrize("name", ["supervisor.meta.notice.same_call", "supervisor.checkpoint.enabled"])
def test_the_settings_command_used_from_telegram_cannot_change_switches(tmp_path, name):
    rig = make_rig(tmp_path, [])
    assert settings_command(f"{name} 끄기", rig.kernel, remote=True).startswith("모르는 설정 이름")


def test_the_card_reaches_the_web_screen_and_keeps_the_choice():
    gateway = Gateway(clock=FakeClock())
    adapter = WebAdapter(gateway.policy)
    gateway.connect("web", adapter, security=WEB_SECURITY, capabilities=WEB_CAPABILITIES)
    gateway.notice_card({"notice_id": 5, "kind": "same_call", "text": "알림", "buttons": ["irrelevant", "real"]})
    adapter.update_notice_card(5, "real")
    (item,) = [i for i in adapter.history(local=True)["items"] if i["type"] == "noticecard"]
    assert item["notice_id"] == 5 and item["mark"] == "real" and item["text"] == "알림"


# ---------------------------------------------------------------- 커널 → 카드 → 표시
class CardApprover(ScriptedApprover):
    def __init__(self) -> None:
        super().__init__(True)
        self.notices: list[dict] = []

    def notice_card(self, card: dict) -> None:
        self.notices.append(card)


class Screen:
    def __init__(self) -> None:
        self.updates: list[tuple[int, str]] = []

    def update_notice_card(self, notice_id: int, mark: str) -> None:
        self.updates.append((notice_id, mark))


def _config(**notice) -> Config:
    raw = json.loads(json.dumps(DEFAULTS))
    raw["limits"]["loop_max_turns"] = 100
    raw.setdefault("supervisor", {}).setdefault("meta", {})["notice"] = notice
    return Config(raw)


def _repeat_run(tmp_path, *, config=None):
    approver = CardApprover()
    steps = [tool_response(("files_read", {"path": "a.txt"})) for _ in range(16)] + [text_response("끝")]
    rig = make_rig(tmp_path, steps, config=config or _config(), approver=approver)
    (rig.workspace_root / "a.txt").write_text("내용", encoding="utf-8")
    rig.kernel.handle("파일을 확인해 줘")
    return rig, approver


def test_a_notice_opens_a_card_and_the_buttons_keep_one_record(tmp_path):
    rig, approver = _repeat_run(tmp_path)
    (card,) = approver.notices
    assert card["kind"] == rules.SAME_CALL and card["buttons"] == [cases.IRRELEVANT, cases.REAL]
    path, screen = cases.path_in(ohbuba_home()), Screen()

    def press(mark):
        return notice_api(rig.kernel, screen, "mark", {"id": card["notice_id"], "mark": mark})

    assert press(cases.IRRELEVANT)[0] == 200 and cases.load(path) == []
    assert press(cases.REAL)[0] == 200 and press(cases.REAL)[0] == 200
    (saved,) = cases.load(path)
    assert cases.problems(saved) == [] and saved["signal"] == "same_call" and saved["repeats"] >= 3
    assert saved["model_calls"] == 14 and "a.txt" not in path.read_text(encoding="utf-8")
    kinds = notice_api(rig.kernel, screen, "stats", {})[1]["kinds"]
    assert kinds["same_call"]["발동"] == 1 and kinds["same_call"]["실제 문제"] == 1 and "오탐" not in kinds["same_call"]
    assert press(cases.IRRELEVANT)[0] == 200 and cases.load(path) == []
    assert len(rig.observer.rows("notice_marks")) == 1
    assert screen.updates[-1] == (card["notice_id"], cases.IRRELEVANT)


@pytest.mark.parametrize("data", [
    {"id": 999999, "mark": "real"}, {"id": "1", "mark": "real"}, {"id": True, "mark": "real"}, {},
])
def test_unknown_notice_is_refused_and_writes_nothing(tmp_path, data):
    rig = make_rig(tmp_path, [text_response("끝")])
    assert notice_api(rig.kernel, Screen(), "mark", data)[0] == 400
    assert not cases.path_in(ohbuba_home()).exists() and rig.observer.rows("notice_marks") == []


def test_evidence_mismatch_card_has_only_the_real_button(tmp_path):
    approver = CardApprover()
    plan = tool_response(("plan_set", {"goal": "g", "steps": ["a"], "completed_steps": 0,
                                       "requirements": ["1 | 고치기 | done | src/none.py를 고침"]}))
    rig = make_rig(tmp_path, [tool_response(("files_read", {"path": "a.txt"})), plan, text_response("끝"),
                              text_response("끝")], approver=approver)
    (rig.workspace_root / "a.txt").write_text("내용", encoding="utf-8")
    rig.kernel.handle("고쳐 줘")
    (card,) = approver.notices
    assert card["kind"] == rules.EVIDENCE and card["buttons"] == [cases.REAL]
    assert notice_api(rig.kernel, Screen(), "mark", {"id": card["notice_id"], "mark": cases.IRRELEVANT})[0] == 400
    summary = json.loads(rig.observer.rows("runs")[-1]["summary"])
    assert summary["evidence"] == {"confirmed": 0, "mismatch": 1, "unknown": 0}
    rig.kernel.handle("다시 말해 줘")
    assert len(approver.notices) == 1  # 같은 근거 글의 카드는 한 번만


def test_all_switches_off_changes_nothing(tmp_path):
    off = {kind: False for kind in rules.KINDS}
    rig, approver = _repeat_run(tmp_path, config=_config(**off))
    assert approver.notices == [] and rig.sink.responses[-1].text.startswith("끝")
    assert not [e for e in rig.observer.rows("events") if e["kind"] in ("meta_notice", "meta_card", "meta_error")]
    assert rig.observer.rows("runs")[-1]["status"] == "answered"


# ---------------------------------------------------------------- 집계 스크립트
def test_off_candidates_needs_half_or_more_ignored():
    assert stats.off_candidates({"a": Counter({"발동": 4, "무반응": 2}), "b": Counter({"발동": 4, "무반응": 1}),
                                 "c": Counter()}) == ["a"]


@pytest.mark.parametrize("tools,expected", [
    ([("files_read", str(i)) for i in range(8)] + [("files_edit", "x")], (1, 1)),
    ([("files_read", "same")] * 8 + [("shell_run", "x")], (1, 0)),
    ([("files_read", str(i)) for i in range(7)] + [("plan_set", "p"), ("files_edit", "x")], (0, 0)),
    ([("files_read", str(i)) for i in range(4)] + [("plan_set", "p")]
     + [("web_fetch", str(i)) for i in range(4)] + [("files_edit", "x")], (1, 1)),
    ([("files_read", str(i)) for i in range(8)], (0, 0)),
    ([("files_read", str(i)) for i in range(3)] + [("files_edit", "x")]  # 앞 구간의 출처는 이어지지 않는다
     + [("files_read", "same")] * 8 + [("files_edit", "y")], (1, 0)),
])
def test_decision_points(tools, expected):
    assert stats.decision_points(tools) == expected


def test_stats_read_a_real_record_without_writing(tmp_path):
    _repeat_run(tmp_path)
    db = sqlite3.connect((ohbuba_home() / "state.db").as_uri() + "?mode=ro", uri=True)
    data = stats.collect(db)
    db.close()
    assert data["runs"] == 1 and data["notices"]["same_call"]["발동"] == 1
    text = stats.render(data)
    assert "기록 부족" in text and "a.txt" not in text and str(tmp_path) not in text


# ---------------------------------------------------------------- 실모델 확인 스크립트(가짜 모델로)
class FakeReal:
    def __init__(self) -> None:
        self.answers = [text_response("재계획\n같은 파일만 읽습니다.", input_tokens=900),
                        text_response("빠진 것 | 0 | x", input_tokens=900)]

    def complete(self, request):
        return self.answers.pop(0)


def test_live_check_script_runs_both_features_once_with_a_fake_model(tmp_path):
    live = _script("checkpoint_live_check")
    result = live.check(FakeReal(), tmp_path)
    assert result["감독 호출 수"] == 2 and result["호출 상태"] == ["ok", "ok"]
    assert result["F 출력이 고정 메뉴"] and result["F 결과 표시"] == "참고, 사용자 요청 아님"
    assert result["G 출력 형식"] and result["비용 상한 이내"] and result["finish()와 응답 출력"]
    assert result["사용자 요청으로 세지 않음"] and result["로그 기록 오류"] == []


def test_live_check_without_run_calls_nothing(capsys):
    assert _script("checkpoint_live_check").main([]) == 0
    assert "모델을 부르지 않았습니다" in capsys.readouterr().out
