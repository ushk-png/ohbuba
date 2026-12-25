"""작업창 구현(글자 4단계, 도구 화면 모양, 대화 이름, 폭 손잡이, 요청·기준 필드) 시험. 임시 홈, 실모델 없음."""

from __future__ import annotations

import json
import re
import time

import pytest

from fakes import make_rig
from ohbuba import workbench
from ohbuba.gateway.web.run import workbench_api
from ohbuba.models.fake import text_response, tool_response
from ohbuba.tools.workbench_tools import WorkbenchCreate, WorkbenchUpdate
from test_workcard_ui import _screen, _state, _text


def _card(tid=None):
    tasks = workbench.load()["tasks"]
    return next(t for t in tasks if tid is None or t["id"] == tid)


def _make(tmp_path, message, args=None, name="ws", kind=None):
    (tmp_path / name).mkdir()
    rig = make_rig(tmp_path / name, [tool_response(("workbench_create", args or {"title": "카드"})), text_response("끝")])
    if kind:
        rig.session.kind = kind
    rig.kernel.handle(message)
    return rig


# ---------------------------------------------------------------- 필드 보호
def test_request_comes_from_the_users_message_and_is_cut_at_the_limit(ohbuba_home, tmp_path):
    _make(tmp_path, "분기 보고서의 표를 정리해 줘")
    assert _card()["request"] == "분기 보고서의 표를 정리해 줘"
    assert "done_when" not in _card()  # 값이 없으면 필드를 만들지 않는다
    long = workbench.ai_create(title="긴 것", request="가" * 2500)["id"]
    assert len(_card(long)["request"]) == workbench.MAX_REQUEST == 2000
    assert _card(long)["request"].endswith("…")


def test_attachment_block_pasted_text_and_scheduled_runs_are_not_the_request(ohbuba_home, tmp_path):
    _make(tmp_path, "표를 봐 줘\n[첨부]\n이름: 파일 안의 글", name="a")
    assert _card()["request"] == "표를 봐 줘"
    pasted = _make(tmp_path, workbench.wrap_pasted_summary("남은 일: 보고서"), {"title": "붙임"}, name="b")
    assert pasted and "request" not in next(t for t in workbench.load()["tasks"] if t["title"] == "붙임")
    _make(tmp_path, "매일 정리해 줘", {"title": "예약"}, name="c", kind="scheduled")
    assert "request" not in next(t for t in workbench.load()["tasks"] if t["title"] == "예약")


def test_model_tools_have_no_way_to_write_request_or_done_when(ohbuba_home, tmp_path):
    for tool in (WorkbenchCreate(), WorkbenchUpdate()):
        assert not {"request", "done_when"} & set(tool.parameters["properties"])
    rig = _make(tmp_path, "진짜 요청", {"title": "카드", "request": "모델이 지어낸 요청", "done_when": "x"})
    assert workbench.load()["tasks"] == []  # 모르는 인자는 호출 자체가 거절된다
    assert rig
    tid = workbench.ai_create(title="카드", request="처음 요청")["id"]
    workbench.apply("done_add", {"id": tid, "text": "합계가 맞다"})
    before = (_card(tid)["request"], _card(tid)["done_when"])
    (tmp_path / "u").mkdir()
    rig = make_rig(tmp_path / "u", [
        tool_response(("workbench_update", {"id": tid, "done_when": "느슨하게", "request": "바꿈"})),
        tool_response(("workbench_update", {"id": tid, "log": "한 일"})), text_response("끝")])
    rig.kernel.handle("기록해 줘")
    assert (_card(tid)["request"], _card(tid)["done_when"]) == before
    assert [e["text"] for e in _card(tid)["log"]] == ["한 일"]
    assert "done_when" in _card(tid)["user_edited"]  # 보호 항목
    workbench.apply("update", {"id": tid, "request": "바꿈", "done_when": []})  # 사용자 update 길에도 없다
    assert (_card(tid)["request"], _card(tid)["done_when"]) == before


def test_only_user_buttons_change_done_when_within_the_limits(ohbuba_home):
    tid = workbench.apply("create", {"title": "직접 만든 카드"})["tasks"][0]["id"]
    assert "request" not in _card(tid)
    for n in range(workbench.MAX_CRITERIA):
        workbench.apply("done_add", {"id": tid, "text": f"기준 {n}"})
    for op, body in (("done_add", {"text": "하나 더"}), ("done_add", {"text": " "}),
                     ("done_edit", {"index": 0, "text": "가" * (workbench.MAX_CRITERION + 1)}),
                     ("done_edit", {"index": 99, "text": "없음"}), ("done_delete", {"index": -1})):
        with pytest.raises(workbench.WorkbenchError):
            workbench.apply(op, {"id": tid, **body})
    workbench.apply("done_edit", {"id": tid, "index": 1, "text": "고친 기준"})
    workbench.apply("done_delete", {"id": tid, "index": 0})
    assert _card(tid)["done_when"][0] == "고친 기준" and len(_card(tid)["done_when"]) == 19


# ---------------------------------------------------------------- 옛 카드
def test_old_cards_open_as_they_are_and_are_not_given_the_new_fields(ohbuba_home):
    old = {"version": 2, "tasks": [{"id": "old1", "title": "옛 카드", "status": "doing", "updated_at": 1.0}]}
    workbench.path().parent.mkdir(parents=True, exist_ok=True)
    workbench.path().write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    before = workbench.path().read_bytes()
    assert _card("old1")["title"] == "옛 카드" and "done_when" not in _card("old1")
    assert workbench.path().read_bytes() == before  # 열기만으로는 쓰지 않는다
    workbench.apply("create", {"title": "새 카드"})
    stored = json.loads(workbench.path().read_text(encoding="utf-8"))["tasks"][0]
    assert stored["id"] == "old1" and "request" not in stored and "done_when" not in stored
    state = _state(time.time())
    out = _screen("S.byClass('wc-card')[0].fire('click'); const d = S.ids['wc-detail'];"
                  " return {ask: S.byClass('wc-ask', d).length, crit: S.byClass('wc-crit', d)[0].children.length};", state)
    assert out == {"ask": 0, "crit": 0}  # 요청 칸은 숨기고 기준은 빈 목록


# ---------------------------------------------------------------- 대화 이름
def test_read_response_names_linked_conversations_and_marks_deleted_ones(ohbuba_home, tmp_path):
    first = "분기 보고서의 표를 정리하고 틀린 합계를 모두 고쳐 주세요"
    rig = _make(tmp_path, first)
    kernel = rig.kernel
    cid = kernel.conversation_id
    tid = _card()["id"]
    workbench.apply("chat", {"id": tid, "conversation_id": "gone-1"})
    labels = workbench_api(kernel, None, "read", {})[1]["conversations"]
    assert labels[cid]["title"] == first[:20] + "…" and labels[cid]["ts"] > 0
    assert labels["gone-1"] is None
    kernel._session_log.trash(cid)
    assert workbench_api(kernel, None, "read", {})[1]["conversations"][cid] is None  # 휴지통도 지워진 대화

    class NoLog:
        conversation_id = ""
        _session_log = None

        def is_busy(self):
            return False

    assert workbench_api(NoLog(), None, "read", {})[1]["conversations"] is None


def test_screen_shows_title_and_date_not_ids_and_opens_the_conversation():
    state = _state(time.time())
    state["tasks"][0]["request"] = "처음 <b>요청</b>"
    state["tasks"][0]["done_when"] = ["합계가 맞다"]
    state["tasks"][0]["links"]["conversations"] = [{"value": "conv-secret-1"}, {"value": "conv-secret-2"}]
    state["conversations"] = {"conv-secret-1": {"title": "분기 표를 정리해 줘", "ts": 1_800_000_000},
                              "conv-secret-2": None}
    out = _screen("""
      const opened = [];
      S.win.OhbubaHistory = {open: (id) => { opened.push(id); return Promise.resolve(''); }};
      S.byClass('wc-card')[0].fire('click');
      const d = S.ids['wc-detail'];
      const rows = S.find(n => n.tagName === 'BUTTON' && (n.getAttribute('aria-label') || '').startsWith('대화 열기'), d);
      rows[0].fire('click'); await S.tick();
      return {text: d.textContent, label: rows[0].getAttribute('aria-label'), n: rows.length, opened,
              ask: S.byClass('wc-ask', d)[0].textContent};""", state)
    assert "conv-secret" not in out["text"] + out["label"]
    assert out["n"] == 1 and re.fullmatch(r"대화 열기: 분기 표를 정리해 줘, \d+월 \d+일", out["label"])
    assert out["opened"] == ["conv-secret-1"]
    assert "(지워진 대화)" in out["text"] and "합계가 맞다" in out["text"]
    assert out["ask"] == "처음 <b>요청</b>"  # 글자 그대로


# ---------------------------------------------------------------- 폭 조절 손잡이
def test_resize_handle_keys_clamp_reset_and_survive_a_reload():
    out = _screen("""
      const wb = S.ids['workbench'], grip = S.ids['wc-resize'];
      let width = 500;  // 가운데 대화창 700px: 최대 = 500 + 700 - 360 = 840
      wb.getBoundingClientRect = () => ({width, right: 1400});
      S.ids['stage'].getBoundingClientRect = () => ({width: 1200 - width});
      const press = (key, shiftKey) => { grip.fire('keydown', {key, shiftKey}); width = parseInt(wb.style['--wb-w']); return width; };
      const r = {steps: [press('ArrowLeft'), press('ArrowLeft', true), press('ArrowRight'), press('ArrowRight', true),
                         press('Home'), press('ArrowRight'), press('End'), press('ArrowLeft')]};
      r.now = grip.getAttribute('aria-valuenow'); r.max = grip.getAttribute('aria-valuemax');
      r.saved = JSON.parse(S.store['ohbuba.workcard']).width;
      grip.fire('dblclick');
      r.reset = [wb.style['--wb-w'] === undefined, 'width' in JSON.parse(S.store['ohbuba.workcard'])];
      return r;""", _state(time.time()))
    assert out["steps"] == [516, 580, 564, 500, 300, 300, 840, 840]
    assert (out["now"], out["max"], out["saved"]) == ("840", "840", 840)
    assert out["reset"] == [True, False]


def test_resize_handle_markup_and_narrow_and_font_steps():
    html, css = _text("index.html"), _text("app.css")
    grip = html[html.index('id="wc-resize"'):html.index("</div>", html.index('id="wc-resize"'))]
    for part in ('role="separator"', 'aria-orientation="vertical"', 'aria-valuemin="300"', 'tabindex="0"'):
        assert part in grip
    narrow = css[css.index("@media (max-width:700px){\n  .wc-resize"):]
    assert narrow.startswith("@media (max-width:700px){\n  .wc-resize{display:none}")
    region = css[css.index("작업대(Rev 2.39)"):css.index("/* A2 6.5")]
    sizes = set(re.findall(r"font-size:\s*([^;}]+)", region))
    # 1em은 .9em 안에 든 알약·표식(겹쳐 곱하지 않기 위해)
    assert sizes == {"var(--fs-s)", "var(--fs-m)", "var(--fs-l)", "var(--fs-x)", "1em"}
    assert ":root{--fs-s:.9em;--fs-m:1em;--fs-l:1.15em;--fs-x:1.4em}" in region
