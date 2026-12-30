"""2F-14: 크기 기준 자동 압축, 캐시 헤더, files_edit 위치 보정, 도구 시간 분리. 가짜 모델·HTTP·시계만 쓴다."""

from __future__ import annotations

import copy
import json
import re

import httpx
import pytest

from fakes import FakeClock, ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.config import DEFAULTS, Config
from ohbuba.kernel.compact import SUMMARY_HEAD, effective_threshold, shrink_tool_results
from ohbuba.kernel.loop import _RunState
from ohbuba.kernel.session import new_session
from ohbuba.models.base import ModelRequest
from ohbuba.models.fake import text_response, tool_response
from ohbuba.models.xai import CONV_ID_HEADER, XaiModel
from ohbuba.pricing import parse_price_table
from ohbuba.tools.base import ToolEnv, ToolRegistry
from ohbuba.tools.files_edit import FilesEdit
from ohbuba.tools.files_read import FilesRead
from ohbuba.tools.workspace import Workspace


def _config(**context):
    raw = copy.deepcopy(DEFAULTS)
    raw["context"].update(context)
    return Config(raw)


@pytest.fixture
def rigs(tmp_path):
    made = []

    def factory(steps, **kw):
        rig = make_rig(tmp_path, steps, **kw)
        made.append(rig)
        return rig

    yield factory
    for rig in made:
        rig.audit.close()
        rig.ledger.close()
        rig.observer.close()


# ---- 압축
def test_threshold_uses_75_percent_of_price_boundary():
    table = parse_price_table(DEFAULTS["budget"]["prices_usd_per_mtok"])  # 경계 200,000
    assert effective_threshold(180_000, table) == 150_000
    assert effective_threshold(60_000, table) == 60_000
    assert effective_threshold(180_000, None) == 180_000


def _tool_turn(n: int, size: int, web_index: int | None = None) -> list[dict]:
    calls = [{"id": f"c{i}", "type": "function",
              "function": {"name": "web_fetch" if i == web_index else "files_read", "arguments": "{}"}}
             for i in range(n)]
    conv = [{"role": "user", "content": "요청 원문 ABC"}, {"role": "assistant", "content": "", "tool_calls": calls}]
    conv += [{"role": "tool", "tool_call_id": f"c{i}", "content": "x" * size} for i in range(n)]
    return conv


def test_shrink_keeps_last_six_and_clips_web_fetch():
    conv = _tool_turn(9, 5000, web_index=0)
    assert shrink_tool_results(conv) == 3
    tools = [m["content"] for m in conv if m["role"] == "tool"]
    assert tools[0].startswith("x" * 2048) and "이하 생략" in tools[0] and len(tools[0]) < 2200
    assert tools[1] == "[이전 도구 결과 생략: files_read, 원래 5,000바이트. 필요하면 다시 읽으세요]"
    assert all(t == "x" * 5000 for t in tools[3:])


def _run(calls: int = 1):
    return _RunState(run_id=1, started=0.0, calls=calls)


def test_stage1_only_when_shrinking_is_enough(rigs):
    rig = rigs([], config=_config(auto_compact_tokens=20_000))
    rig.session.conversation[:] = _tool_turn(20, 10_000)
    rig.session.last_input_tokens = 21_000
    rig.kernel._compactor.maybe_compact(rig.kernel, _run())
    assert rig.model.requests == []  # 요약 호출 없음
    event = [r for r in rig.observer.rows("events") if r["kind"] == "auto_compact"][0]
    assert json.loads(event["detail"])["stage1_only"] is True


def test_summary_keeps_request_and_last_user_message_and_no_back_to_back(rigs):
    rig = rigs([text_response("요약: 파일을 읽었음", input_tokens=50, output_tokens=5),
                text_response("요약 2", input_tokens=50, output_tokens=5)],
               config=_config(auto_compact_tokens=20_000))
    rig.session.turn_message = "요청 원문 ABC"
    rig.session.written_paths.append("src/a.py")
    rig.session.conversation[:] = [{"role": "user", "content": "앞 질문"}, {"role": "assistant", "content": "앞 답"},
                                   *_tool_turn(2, 100)]
    rig.session.user_texts[:] = ["앞 질문", "요청 원문 ABC"]
    rig.session.last_input_tokens = 300_000
    rig.kernel._compactor.maybe_compact(rig.kernel, _run(1))
    assert [r.purpose for r in rig.model.requests] == ["compact"]
    conv = rig.session.conversation
    head = conv[0]["content"]
    assert head.startswith(SUMMARY_HEAD) and "요청 원문 ABC" in head and "src/a.py" in head
    assert [m["role"] for m in conv] == ["user", "assistant", "tool", "tool"]  # 마지막 도구 호출·결과는 원문
    assert rig.session.user_texts == ["앞 질문", "요청 원문 ABC"]  # 요약은 사용자 글이 아니다
    assert [r["purpose"] for r in rig.observer.rows("calls")] == ["compact"]
    # 압축 뒤에도 임계값 이상(2F-16): 기록을 남기고 대기 없이 한 번만 더 압축한다. 그 이상은 하지 않는다
    rig.session.last_input_tokens = 300_000
    assert rig.kernel._compactor.maybe_compact(rig.kernel, _run(2)) is True
    rig.session.last_input_tokens = 300_000
    assert rig.kernel._compactor.maybe_compact(rig.kernel, _run(3)) is False
    assert len(rig.model.requests) == 2
    kinds = [r["kind"] for r in rig.observer.rows("events")]
    assert kinds.count("auto_compact") == 2 and kinds.count("auto_compact_still_over") == 2


def test_loop_compacts_before_next_call(rigs):
    rig = rigs([tool_response(("files_read", {"path": "a.txt"}), input_tokens=100_000),
                text_response("요약"), text_response("완료")], config=_config(auto_compact_tokens=20_000))
    (rig.workspace_root / "a.txt").write_text("하나\n", encoding="utf-8")
    rig.kernel.handle("파일 요약해 줘")
    assert [r.purpose for r in rig.model.requests] == ["chat", "compact", "chat"]
    last = rig.model.requests[2].messages
    assert last[1]["content"].startswith(SUMMARY_HEAD) and "파일 요약해 줘" in last[1]["content"]


# ---- 캐시 헤더
def _sse(_request: httpx.Request) -> httpx.Response:
    body = 'data: {"type":"response.completed","response":{"status":"completed","output":[],"usage":{}}}\n\n'
    return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


def test_conv_id_header_same_in_session_and_random(tmp_path):
    seen: list[str] = []

    def handler(request):
        seen.append(request.headers[CONV_ID_HEADER])
        return _sse(request)

    model = XaiModel(lambda force: "t", client=httpx.Client(transport=httpx.MockTransport(handler)))
    one, two = new_session(Workspace([tmp_path])), new_session(Workspace([tmp_path]))
    for session in (one, one, two):
        model.complete(ModelRequest(messages=[{"role": "user", "content": "q"}], tools=[], conv_id=session.conv_id,
                                    model="m"))
    assert seen[0] == seen[1] != seen[2]
    assert all(re.fullmatch(r"[0-9a-f]{32}", v) for v in seen)  # 무작위 값만(계정·경로·시각 없음)


# ---- files_edit 위치 보정
@pytest.fixture
def repo(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    return make_repo(tmp_path / "repo", {"a.py": "a\nb\nc\nd\ne\n", "dup.py": "x\ny\nx\n"})


def _edit(env, **args):
    return ToolRegistry([FilesEdit(), FilesRead()]).execute("files_edit", json.dumps(args), env)


def _text(env, rel):
    return (env.workspace.primary / rel).read_text(encoding="utf-8")


def test_shifted_range_is_corrected_when_old_text_is_unique(repo):
    env = ToolEnv(Workspace([repo]), session_id="s" * 32)
    r = _edit(env, path="a.py", start_line=2, end_line=2, old_text="d", new_text="D")
    assert r.ok and "위치 보정: 요청 L2-L2 → 실제 L4-L4" in r.text
    assert _text(env, "a.py") == "a\nb\nc\nD\ne\n"
    r = _edit(env, path="a.py", start_line=1, end_line=1, old_text="b\nc", new_text="BC")  # 줄 수 1줄 차이
    assert r.ok and "실제 L2-L3" in r.text and _text(env, "a.py") == "a\nBC\nD\ne\n"


def test_ambiguous_and_missing_are_refused_with_reason(repo):
    env = ToolEnv(Workspace([repo]), session_id="s" * 32)
    r = _edit(env, path="dup.py", start_line=2, end_line=2, old_text="x", new_text="z")
    assert not r.ok and r.meta["fail_reason"] == "ambiguous" and "L1-1, L3-3" in r.text
    r = _edit(env, path="a.py", start_line=2, end_line=2, old_text="old", new_text="z")
    assert not r.ok and r.meta["fail_reason"] == "not_found" and "이미 바뀌었을 수 있습니다" in r.text
    assert "2\tb" in r.text  # 지정 범위 근처의 현재 내용
    r = _edit(env, path="none.py", start_line=2, end_line=2, old_text="a", new_text="b")
    assert r.meta["fail_reason"] == "file_missing"
    assert _text(env, "dup.py") == "x\ny\nx\n" and _text(env, "a.py") == "a\nb\nc\nd\ne\n"


def test_protected_path_blocked_before_correction(rigs, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("a\nb\nc\n", encoding="utf-8")
    rig = rigs([tool_response(("files_edit", {"path": str(outside), "start_line": 1, "end_line": 1,
                                              "old_text": "c", "new_text": "C"})), text_response("못 함")])
    rig.kernel.handle("고쳐 줘")
    assert outside.read_text(encoding="utf-8") == "a\nb\nc\n"
    tool_msg = [m for m in rig.session.conversation if m["role"] == "tool"][0]["content"]
    assert "위치 보정" not in tool_msg


def test_edit_failure_reason_is_recorded_without_content(rigs):
    rig = rigs([tool_response(("files_edit", {"path": "a.txt", "start_line": 1, "end_line": 1,
                                              "old_text": "없는줄", "new_text": "새"})), text_response("끝")],
               approver=ScriptedApprover(True))  # 수정 카드가 뜨면 승인한다(거절과 구분)
    (rig.workspace_root / "a.txt").write_text("하나\n", encoding="utf-8")
    rig.kernel.handle("고쳐 줘")
    row = rig.observer.rows("tool_calls")[0]
    assert row["fail_reason"] == "not_found" and "없는줄" not in json.dumps(dict(row), ensure_ascii=False)


# ---- 도구 시간 분리
class _WaitingApprover(ScriptedApprover):
    def __init__(self, clock):
        super().__init__(True)
        self.clock, self.waited_sec = clock, 0.0

    def ask(self, card):
        self.clock.advance(30)
        self.waited_sec += 30
        return super().ask(card)


def test_approval_wait_and_exec_time_are_recorded_apart(rigs, monkeypatch, tmp_path):
    clock = FakeClock()
    original = FilesRead.run

    def slow_run(self, args, env):
        clock.advance(2)
        return original(self, args, env)

    monkeypatch.setattr(FilesRead, "run", slow_run)
    outside = tmp_path / "outside.txt"  # 작업 공간 밖 읽기는 승인 카드를 띄운다
    outside.write_text("바깥\n", encoding="utf-8")
    approver = _WaitingApprover(clock)
    rig = rigs([tool_response(("files_read", {"path": str(outside)})), text_response("읽음")],
               clock=clock, approver=approver)
    rig.kernel.handle("읽어 줘")
    row = rig.observer.rows("tool_calls")[0]
    assert len(approver.cards) == 1 and row["ok"] == 1
    assert row["approval_wait_sec"] == 30 and row["exec_sec"] == 2 and row["latency_sec"] == 32


# ---- 사용자 결정(2F-14 보고서 10절): 압축 기준 기본값, 가림 표시 거절
def test_default_compact_threshold_is_below_context_cap():
    config = Config()
    assert config.auto_compact_tokens == 100_000 < config.context_max_tokens


def test_edit_refuses_to_write_redaction_mark(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "r", {"conf.py": 'password = "hunter2hunter2"\nname = "ok"\n',
                                      "mask.py": 'MARK = "[비밀]"\n'})
    env = ToolEnv(Workspace([repo]), session_id="s" * 32)
    r = _edit(env, path="conf.py", start_line=3, end_line=2, old_text="", new_text='password = "[비밀]"')
    assert not r.ok and r.meta["fail_reason"] == "redaction_mark"
    r = _edit(env, path="conf.py", start_line=2, end_line=2, old_text='name = "ok"', new_text='k = "[비밀:sk키]"')
    assert not r.ok and r.meta["fail_reason"] == "redaction_mark"
    r = _edit(env, path="new.py", start_line=1, end_line=0, old_text="", new_text='x = "[비밀]"')
    assert not r.ok and r.meta["fail_reason"] == "redaction_mark"
    assert _text(env, "conf.py") == 'password = "hunter2hunter2"\nname = "ok"\n'
    # 파일에 표시가 원래 글자로 있으면(가림 규칙 자신의 소스 등) 막지 않는다
    r = _edit(env, path="mask.py", start_line=2, end_line=1, old_text="", new_text='OTHER = "[비밀]"')
    assert r.ok, r.text


# ---- 2F-13 알림 글은 사용자 메시지가 아니다(압축·맥락 초과 재시도)
def test_system_notices_are_not_taken_as_the_last_user_message(rigs):
    from ohbuba.kernel.loop import Kernel
    from ohbuba.kernel.work_contract import SCOPE_NUDGE_TEXT, open_requirements_notice

    rig = rigs([text_response("요약: 진행 중", input_tokens=50, output_tokens=5)],
               config=_config(auto_compact_tokens=20_000))
    rig.session.turn_message = "진짜 요청 XYZ"
    notices = [{"role": "user", "content": SCOPE_NUDGE_TEXT}, {"role": "user", "content": open_requirements_notice(2)}]
    rig.session.conversation[:] = [{"role": "user", "content": "진짜 요청 XYZ"}, {"role": "assistant", "content": "답"},
                                   *notices, *_tool_turn(1, 100)[1:]]
    rig.session.last_input_tokens = 300_000
    assert rig.kernel._compactor.maybe_compact(rig.kernel, _run(1))
    head = rig.session.conversation[0]["content"]
    added = head.split("[코드가 원문에서 덧붙인 항목]")[1]
    assert "마지막 사용자 메시지: 진짜 요청 XYZ" in added and SCOPE_NUDGE_TEXT not in added
    # 맥락 초과 재시도도 알림이 아니라 진짜 사용자 메시지부터 남긴다
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "옛 질문"},
            {"role": "user", "content": "진짜 요청 XYZ"}, *notices]
    kept = Kernel._compact_request(ModelRequest(messages=msgs, tools=[], conv_id="c", model="m")).messages
    assert [m["content"] for m in kept][1] == "진짜 요청 XYZ"


# ---- 2F-16 묶음 C: 압축 보정
def _estimates(monkeypatch, rig, values):
    seq = iter(values)
    monkeypatch.setattr(rig.kernel._compactor, "_estimate", lambda kernel, conv: next(seq))


def test_stage1_needs_margin_below_threshold(rigs, monkeypatch):
    rig = rigs([text_response("요약", input_tokens=50, output_tokens=5)], config=_config(auto_compact_tokens=20_000))
    rig.session.conversation[:] = _tool_turn(8, 10_000)
    rig.session.last_input_tokens = 22_000
    _estimates(monkeypatch, rig, [22_000, 19_000, 5_000])  # 1단계 뒤 추정 19,000: 임계값(20,000)의 90%(18,000) 이상
    rig.kernel._compactor._compact(rig.kernel, _run(), 22_000, 20_000)
    assert [r.purpose for r in rig.model.requests] == ["compact"]
    event = [r for r in rig.observer.rows("events") if r["kind"] == "auto_compact"][0]
    assert json.loads(event["detail"])["stage1_only"] is False


def test_small_stage1_reduction_goes_to_summary(rigs, monkeypatch):
    rig = rigs([text_response("요약", input_tokens=50, output_tokens=5)], config=_config(auto_compact_tokens=20_000))
    rig.session.conversation[:] = _tool_turn(8, 10_000)
    rig.kernel._config.raw["context"]["auto_compact_stage1_min_share"] = 0.3
    _estimates(monkeypatch, rig, [22_000, 17_000, 5_000])  # 17,000은 임계값의 90% 아래지만 22,000에서 23% 줄었을 뿐(기준 30%)
    rig.kernel._compactor._compact(rig.kernel, _run(), 22_000, 20_000)
    assert [r.purpose for r in rig.model.requests] == ["compact"]


def _summarize_with(rigs, reply):
    rig = rigs([text_response(reply, input_tokens=50, output_tokens=5)], config=_config(auto_compact_tokens=20_000))
    rig.session.turn_message = "요청 원문 ABC"
    rig.session.conversation[:] = [{"role": "user", "content": "요청 원문 ABC"}, {"role": "assistant", "content": "앞 답"},
                                   *_tool_turn(2, 100)]
    rig.session.user_texts[:] = ["요청 원문 ABC"]
    rig.session.last_input_tokens = 300_000
    rig.kernel._compactor.maybe_compact(rig.kernel, _run(1))
    return rig


def test_summary_ask_is_labeled_as_code_note_not_user_words(rigs):
    from ohbuba.kernel.compact import SUMMARY_ASK
    rig = _summarize_with(rigs, "요약 본문")
    last = rig.model.requests[0].messages[-1]
    assert last["content"] == SUMMARY_ASK and SUMMARY_ASK.startswith("[코드 안내, 사용자 말 아님]")
    assert "@@intent" in SUMMARY_ASK and "마지막 사용자 메시지" in SUMMARY_ASK


def test_summary_drops_copied_ask_and_intent_line(rigs):
    from ohbuba.kernel.compact import SUMMARY_ASK
    reply = ("요구사항과 계획 상태:\n- 조사 중\n\n마지막 사용자 메시지(그대로):\n" + SUMMARY_ASK + "\n\n"
             '@@intent {"relation":"이어가기","items":[{"goal":"요약","type":"글 가공"}],"guesses":[]}')
    body = _summarize_with(rigs, reply).session.conversation[0]["content"]
    assert SUMMARY_ASK not in body and "@@intent" not in body and "코드 안내" not in body
    assert "- 조사 중" in body and "요청 원문 ABC" in body  # 본문은 남고, 빠진 요청 원문은 코드가 덧붙인다


def test_summary_without_copy_is_unchanged(rigs):
    body = _summarize_with(rigs, "요구사항과 계획 상태:\n- 조사 중 요청 원문 ABC").session.conversation[0]["content"]
    assert body == f"{SUMMARY_HEAD}\n요구사항과 계획 상태:\n- 조사 중 요청 원문 ABC"
