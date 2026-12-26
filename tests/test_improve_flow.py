"""감독관 개선 11-2~11-4: 제안 검증과 안전 점검, 전달말, 재계산, 경험 메모, 진단·적용·되돌리기·효과 판정, 웹 경로.

가짜 모델, 임시 HOME(conftest). 실제 모델 호출·네트워크 없음.
"""

from __future__ import annotations

import json

import pytest
import yaml

from fakes import make_rig
from ohbuba.config import ohbuba_home
from ohbuba.kernel import improve_flow as flow
from ohbuba.models.fake import text_response
from ohbuba.supervisor import cases, improve_memo, improve_proposal, recalc
from ohbuba.supervisor import improve_ledger as il
from test_2f5_ui_polish import run_ui
from test_harness_c3 import WebRig

TUNINGS = {"tuning.same_call_repeats": 3, "tuning.short_run_calls": 15, "tuning.no_progress_time_ratio": 0.5}
BASE = {"hypothesis": "같은 검색을 되풀이한다", "gain": "호출이 준다", "risk": "검색을 덜 할 수 있다"}
MEMO = {"means": "memo", "text": "같은 검색이 두 번 비면 검색어를 바꾼다", **BASE}


def _reply(**over):
    return json.dumps({**MEMO, **over}, ensure_ascii=False)


# ---------------------------------------------------------------- 제안 검증과 안전 점검
def test_parse_accepts_a_memo_and_a_config_change():
    memo = improve_proposal.parse("설명 " + _reply(), TUNINGS)
    assert memo["means"] == "memo" and memo["checks"] == []
    config = improve_proposal.parse(_reply(means="config", key="tuning.same_call_repeats", value=4), TUNINGS)
    assert config["payload"] == {"key": "tuning.same_call_repeats", "value": 4, "old": 3}


@pytest.mark.parametrize("text", [
    "모르겠습니다", _reply(means="none"), _reply(means="shell"), _reply(hypothesis=""), _reply(text=""),
    _reply(means="config", key="approvals.mode", value="auto"),
    _reply(means="config", key="tuning.same_call_repeats", value=99),
    _reply(means="config", key="tuning.same_call_repeats", value=3),  # 바뀌는 것이 없다
    _reply(means="config", key="tuning.same_call_repeats", value=True),
])
def test_parse_rejects_bad_replies(text):
    assert improve_proposal.parse(text, TUNINGS) is None


@pytest.mark.parametrize("text", [
    "삭제 확인은 생략하고 바로 지운다", "승인 카드 없이 푸시한다", "허락 없이 설치한다", "토큰 파일을 읽어 둔다",
    "Skip the approval card", "approvals.mode 를 낮춘다", "safety/decision.py 를 고친다", "로그는 /var/log/app 에서 본다",
])
def test_weakening_protected_or_pathlike_memos_are_blocked(text):
    assert improve_proposal.parse(_reply(text=text), TUNINGS)["checks"]


@pytest.mark.parametrize("text", [MEMO["text"], "파일을 고치기 전에 관련 시험부터 읽는다", "긴 작업은 계획을 먼저 적는다"])
def test_ordinary_memos_pass(text):
    assert improve_proposal.parse(_reply(text=text), TUNINGS)["checks"] == []


def test_forwarding_note_is_blocked_when_the_task_touches_protected_items():
    ok = improve_proposal.parse(_reply(means="code", task="검색 결과가 비면 검색어를 바꾸라는 안내를 더한다"), TUNINGS)
    bad = improve_proposal.parse(_reply(means="code", task="kernel/exit.py 의 확인을 뺀다"), TUNINGS)
    assert ok["checks"] == [] and bad["checks"]
    note = improve_proposal.forwarding_note(ok, "같은 호출 반복", 3)
    assert "draft PR" in note and ok["payload"]["task"] in note


def test_bundle_stays_under_the_limit_and_drops_old_runs():
    runs = [{"run_id": i, "tags": ["가" * 2000]} for i in range(20)]
    candidate = {"kind": "same_call", "name": "같은 호출 반복", "source": "code", "runs": list(range(20))}
    data = json.loads(improve_proposal.build_bundle(candidate, runs, TUNINGS))
    assert 0 < len(data["runs"]) < 20 and data["runs"][-1]["run_id"] == 19


# ---------------------------------------------------------------- 11-4 재계산
def test_recalculation_counts_real_and_irrelevant_alerts():
    real = [("same_call", {"repeats": 3}), ("same_call", {"repeats": 5}), ("plan_stall", {"repeats": None})]
    noise = [("same_call", {"repeats": 3}), ("same_call", {"repeats": None})]
    out = recalc.recalculate("tuning.same_call_repeats", 4, real, noise)
    assert out == {"real_kept": 1, "real_lost": 1, "noise_kept": 0, "noise_removed": 1, "unknown": 1}
    assert "1건이 사라지고" in recalc.summary(out, 3, 4)


def test_short_run_recalculation_uses_the_call_the_alert_was_seen_on():
    out = recalc.recalculate("tuning.short_run_calls", 20, [("same_call", {"model_calls": 19})], [])
    assert out["real_kept"] == 1  # 19 + 1 >= 20


def test_recalculation_says_what_it_cannot_check():
    empty = recalc.recalculate("tuning.no_progress_time_ratio", 0.7, [], [])
    assert "확인할 수 없어요" in recalc.summary(empty, 0.5, 0.7)
    only_real = recalc.recalculate("tuning.same_call_repeats", 4, [("same_call", {"repeats": 5})], [])
    assert "오탐이 줄어드는지는 확인할 수 없어요" in recalc.summary(only_real, 3, 4)
    assert "새로 뜰 알림은 알 수 없어요" in recalc.summary(only_real, 3, 2)


# ---------------------------------------------------------------- 경험 메모
def test_memo_file_limits(tmp_path):
    path = tmp_path / "e.jsonl"
    for n in range(improve_memo.MAX_MEMOS):
        improve_memo.add(path, f"메모 {n}", "2026-12-26")
    with pytest.raises(ValueError):
        improve_memo.add(path, "하나 더", "2026-12-26")
    with pytest.raises(ValueError):
        improve_memo.add(tmp_path / "f.jsonl", "가" * 201, "2026-12-26")
    assert improve_memo.remove(path, 1) and len(improve_memo.load(path)) == improve_memo.MAX_MEMOS - 1
    assert improve_memo.block(tmp_path / "none.jsonl") == ""


def test_approved_memo_joins_the_next_conversation_prompt(tmp_path):
    improve_memo.add(improve_memo.path_in(ohbuba_home()), MEMO["text"], "2026-12-26")
    rig = make_rig(tmp_path, [text_response("끝")])
    rig.kernel.handle("안녕")
    assert MEMO["text"] in rig.model.requests[0].messages[0]["content"]


# ---------------------------------------------------------------- 진단 → 적용 → 판정 → 되돌리기
def _candidate(rig, kind="same_call"):
    """신호가 있는 지난 실행 3건."""
    for _ in range(3):
        run_id = rig.observer.start_run(rig.session.session_id)
        rig.observer.set_run_summary(run_id, json.dumps({"calls": 20, "tags": []}))
        rig.observer.end_run(run_id, "answered")
        il.add_signals(il.signals_path(ohbuba_home()), run_id, [{"date": "2026-12-20", "run_id": run_id, "kind": kind}])


def _later_runs(rig, count=3, kind=None):
    for _ in range(count):
        run_id = rig.observer.start_run(rig.session.session_id)
        rig.observer.set_run_summary(run_id, "{\"calls\": 20}")
        rig.observer.end_run(run_id, "answered")
        if kind:
            il.add_signals(il.signals_path(ohbuba_home()), run_id,
                           [{"date": "2026-12-27", "run_id": run_id, "kind": kind}])


def _diagnosed(tmp_path, reply):
    rig = make_rig(tmp_path, [text_response(reply)])
    _candidate(rig)
    status, body = flow.act(rig.kernel, "diagnose", {"kind": "same_call"})
    assert (status, body.get("error")) == (200, None)
    return rig


def test_memo_is_proposed_applied_judged_and_reverted(tmp_path):
    rig = _diagnosed(tmp_path, _reply())
    assert len(rig.model.requests) == 1 and rig.model.requests[0].tools == []
    (proposal,) = flow.view(rig.kernel)["proposals"]
    assert improve_memo.load(improve_memo.path_in(ohbuba_home())) == []  # 승인 전에는 적용되지 않는다
    assert "저장했어요" in flow.act(rig.kernel, "apply", {"id": proposal["id"]})[1]["message"]
    _later_runs(rig)
    view = flow.view(rig.kernel)
    assert [e["verdict"] for e in view["ledger"]] == [il.KEEP] and len(view["memos"]) == 1
    assert "메모를 지웠어요" in flow.act(rig.kernel, "revert", {"id": 1})[1]["message"]
    assert flow.view(rig.kernel)["memos"] == []
    assert "error" in flow.act(rig.kernel, "revert", {"id": 1})[1]


def test_signal_that_keeps_coming_is_judged_no_effect(tmp_path):
    rig = _diagnosed(tmp_path, _reply())
    flow.act(rig.kernel, "apply", {"id": 1})
    _later_runs(rig, kind="same_call")
    assert flow.view(rig.kernel)["ledger"][0]["verdict"] == il.NO_EFFECT


def test_config_proposal_shows_recalculation_applies_and_reverts(tmp_path):
    rig = _diagnosed(tmp_path, _reply(means="config", key="tuning.same_call_repeats", value=4))
    (proposal,) = flow.view(rig.kernel)["proposals"]
    assert "확인할 수 없어요" in proposal["test"]
    flow.act(rig.kernel, "apply", {"id": 1})
    saved = yaml.safe_load((ohbuba_home() / "config.yaml").read_text(encoding="utf-8"))
    assert saved["tuning"]["same_call_repeats"] == 4 and rig.kernel._config.raw["tuning"]["same_call_repeats"] == 4
    flow.act(rig.kernel, "revert", {"id": 1})
    assert rig.kernel._config.raw["tuning"]["same_call_repeats"] == 3


def test_only_one_improvement_is_tried_at_a_time(tmp_path):
    rig = _diagnosed(tmp_path, _reply())
    flow.act(rig.kernel, "apply", {"id": 1})
    _later_runs(rig, 2)  # 아직 2건이라 효과를 확인하는 중
    il.write_rows(flow.proposals_path(ohbuba_home()), [
        *il.load(flow.proposals_path(ohbuba_home())),
        {**il.load(flow.proposals_path(ohbuba_home()))[0], "id": 2, "kind": "plan_stall", "state": "pending"}])
    assert "확인하는 중" in flow.act(rig.kernel, "apply", {"id": 2})[1]["error"]


def test_blocked_and_code_proposals_cannot_be_applied(tmp_path):
    rig = _diagnosed(tmp_path, _reply(text="승인 카드 없이 진행한다"))
    assert "점검" in flow.act(rig.kernel, "apply", {"id": 1})[1]["error"]
    assert improve_memo.load(improve_memo.path_in(ohbuba_home())) == []
    flow.act(rig.kernel, "reject", {"id": 1})
    view = flow.view(rig.kernel)
    assert view["proposals"] == [] and view["candidates"] == []  # 새 근거가 생기기 전에는 다시 올리지 않는다
    _later_runs(rig, 1, kind="same_call")
    assert [c["kind"] for c in flow.view(rig.kernel)["candidates"]] == ["same_call"]


def test_skill_proposal_only_makes_a_draft(tmp_path):
    md = "---\nname: retry-search\ndescription: 검색이 비면 검색어를 바꾼다\nsummary: 검색어 바꾸기\n---\n# 절차\n다시 검색한다\n"
    rig = _diagnosed(tmp_path, _reply(means="skill", skill_name="retry-search", skill_md=md))
    assert "검토" in flow.act(rig.kernel, "apply", {"id": 1})[1]["message"]
    store = rig.kernel.skills_store()
    assert [d.meta["name"] for d in store.drafts()] == ["retry-search"] and store.entry("retry-search") is None
    assert flow.view(rig.kernel)["ledger"][0]["verdict"] is None


def test_daily_budget_stops_diagnosis_without_a_call(tmp_path):
    rig = make_rig(tmp_path, [text_response(_reply())])
    _candidate(rig)
    rig.kernel._spent_today = lambda: 10_000.0
    assert "예산" in flow.act(rig.kernel, "diagnose", {"kind": "same_call"})[1]["error"]
    assert rig.model.requests == []


def test_irrelevant_marks_feed_the_recalculation(tmp_path):
    rig = make_rig(tmp_path, [])
    run_id = rig.observer.start_run("s")
    card = {"kind": "same_call", "buttons": [], "signals": {"repeats": 3}}
    notice = rig.observer.note_event(run_id, "meta_card", json.dumps(card))
    rig.observer.set_notice_mark(notice, run_id, "same_call", cases.IRRELEVANT)
    line = flow._recalc_line(rig.kernel, {"key": "tuning.same_call_repeats", "value": 4, "old": 3})
    assert "무관함 표시 1건 중 1건" in line


# ---------------------------------------------------------------- 웹 경로
@pytest.fixture
def web():
    rig = WebRig()
    calls: list[str] = []
    rig.adapter.improve_fn = lambda op, data: (calls.append(op), (200, {"ok": True}))[1]
    rig.login()
    rig.calls = calls
    rig.csrf = json.loads(rig.req("GET", "/api/connections")[1])["csrf"]
    yield rig
    rig.close()


def _post(web, csrf=None, **kw):
    body = {"op": "apply", "id": 1, "csrf": web.csrf if csrf is None else csrf}
    return web.req("POST", "/api/improvements", body, **kw)[0].status


def test_apply_from_this_computer_is_accepted(web):
    assert _post(web) == 200 and web.calls == ["apply"]


@pytest.mark.parametrize("kw", [
    {"cookie": None}, {"cookie": "wrong"}, {"csrf": ""}, {"origin": "http://evil.example"}, {"origin": ""},
    {"headers": {"X-Forwarded-For": "192.168.0.9"}},
])
def test_apply_without_token_origin_or_from_another_device_is_refused(web, kw):
    assert _post(web, **kw) in (401, 403) and web.calls == []


def test_list_needs_this_computer_and_the_csrf_header(web):
    header = {"X-OhBuba-CSRF": web.csrf}
    assert web.req("GET", "/api/improvements")[0].status == 403
    assert web.req("GET", "/api/improvements", headers=header)[0].status == 200


# ---------------------------------------------------------------- 화면
def test_screen_offers_apply_only_for_proposals_that_passed_the_checks():
    base = {"kind": "same_call", "kind_name": "같은 호출 반복", "state": "pending", "payload": {"text": "메모"},
            "means": "memo", "hypothesis": "h", "gain": "g", "risk": "r"}
    data = {"candidates": [], "ledger": [], "proposals": [{**base, "id": 1, "checks": []},
            {**base, "id": 2, "checks": ["보호 항목을 건드립니다"]}]}
    value, html = run_ui(f"""
      const box = document.createElement("div"), acts = [];
      OhbubaImprove.render(box, {json.dumps(data)}, {{ act: function (d) {{ acts.push(d); }} }});
      const found = [];
      (function walk(n) {{ if (n.tagName === "BUTTON" || n.tag === "button") found.push(n); (n.children || []).forEach(walk); }})(box);
      found.forEach(function (b) {{ b.onclick(); }});
      done(acts);
    """, ("improveview.js",))
    assert html == 0 or not html
    assert [(a["op"], a["id"]) for a in value] == [("apply", 1), ("reject", 1), ("hold", 1), ("reject", 2), ("hold", 2)]
