"""Rev 2.13 S3·S4 시험(U-3~U-6): 사이드바 항목, 승인 선택 세 가지, 모델·추론 강도 선택, 클립 첨부. 가짜 모델·격리 HOME."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from fakes import make_rig
from ohbuba.gateway.web import server as web_server
from ohbuba.gateway.web.run import model_api
from ohbuba.models import provider
from ohbuba.models.base import ModelRequest
from ohbuba.models.fake import text_response
from ohbuba.models.provider import ModelSpec
from ohbuba.models.xai import XaiModel
from ohbuba.safety.scope import is_protected_key

STATIC = Path(web_server.__file__).parent / "static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
APP_JS = (STATIC / "app.js").read_text(encoding="utf-8")

CATALOG = [ModelSpec("grok-4.7", "large", None, ("low", "high"), ""),
           ModelSpec("grok-mini", "small", None, (), "이 모델은 추론 강도를 고를 수 없습니다")]


@pytest.fixture()
def catalog(monkeypatch):
    monkeypatch.setattr(provider, "model_catalog", lambda name: list(CATALOG))


def _kernel(tmp_path, steps=()):
    rig = make_rig(tmp_path, list(steps) or [text_response("답")])
    return rig, rig.kernel


# ---------------------------------------------------------------- U-3 사이드바 항목
def test_sidebar_has_schedule_and_memory_and_the_right_tabs_are_gone():
    side = HTML[HTML.index('<aside id="sidebar"'):HTML.index('</aside>', HTML.index('<aside id="sidebar"'))]
    assert 'id="sb-schedule"' in side and 'id="sb-memory"' in side and 'id="sb-sch-badge"' in side
    assert side.index('id="sb-q"') < side.index('id="sb-schedule"') < side.index('id="sb-memory"')  # 검색창 아래, 예약작업 다음 기억
    assert 'id="btn-schedule"' not in HTML and 'id="btn-memory"' not in HTML  # 오른쪽 탭 버튼은 없다
    assert 'id="btn-settings"' in HTML and 'class="panel settings"' in HTML  # 설정은 그대로
    for panel in ("panel-schedule", "panel-memory"):  # 내용(기능·API)은 그대로 재사용
        assert f'id="{panel}"' in HTML
    for needle in ('id="sch-list"', 'id="mem-list"', 'id="sch-new"', 'id="mem-undo"'):
        assert needle in HTML
    assert 'btn-schedule' not in APP_JS and 'btn-memory' not in APP_JS


def test_sidebar_items_have_names_and_keyboard_focus_and_a_problem_badge():
    assert 'aria-controls="panel-schedule"' in HTML and "<button" in HTML[HTML.index('id="sb-schedule"') - 40:HTML.index('id="sb-schedule"')]
    assert "limit_stops > 0" in APP_JS and "failures > 0" in APP_JS  # 문제 있는 예약 = 실패 또는 한도 중지
    assert 'b.hidden = !problems' in APP_JS  # 0이면 숨김


# ---------------------------------------------------------------- U-4 승인 선택
def test_approval_select_has_exactly_three_options_with_descriptions_and_no_auto_button():
    select = HTML[HTML.index('<select id="approval-level"'):HTML.index("</select>", HTML.index('<select id="approval-level"'))]
    options = re.findall(r'<option value="([a-z_]+)">([^<]+)</option>', select)
    assert [v for v, _ in options] == ["high_only", "medium_up", "auto"]
    assert all(" · " in text for _, text in options)  # 항목마다 한 줄 설명
    assert 'id="btn-auto-on"' not in HTML and "btn-auto-on" not in APP_JS
    assert "window.confirm(AUTO_WARNING)" in APP_JS and "/api/approvals/auto" in APP_JS  # 자동 모드는 경고 화면을 거친다
    assert 'levelNow' in APP_JS and "취소하면 이전 선택" in APP_JS  # 취소하면 이전 값
    assert 'r.local === false' in APP_JS  # 원격이면 자동 모드 항목을 끈다(서버가 같은 규칙을 강제: tests/test_2c3_auto.py)


# ---------------------------------------------------------------- U-5 모델과 추론 강도
def test_kernel_refuses_values_outside_the_provider_list(tmp_path, catalog):
    _, kernel = _kernel(tmp_path)
    for model, effort in (("없는-모델", ""), ("grok-4.7", "ultra"), ("grok-mini", "high")):
        with pytest.raises(ValueError):
            kernel.choose_model(model, effort)
    assert (kernel.model_name, kernel.reasoning_effort) == ("grok-4.7", "")
    assert kernel.choose_model("grok-4.7", "high") == "applied" and kernel.reasoning_effort == "high"


def test_choice_goes_to_the_next_request_and_resets_on_a_new_conversation(tmp_path, catalog):
    rig, kernel = _kernel(tmp_path, [text_response("하나"), text_response("둘")])
    kernel.choose_model("grok-4.7", "low")
    kernel.handle("질문")
    assert rig.model.requests[0].reasoning_effort == "low" and rig.model.requests[0].model == "grok-4.7"
    kernel.new_conversation()  # 새 대화의 기본값은 설정의 기본 모델, 추론 강도는 공급자 기본
    assert (kernel.model_name, kernel.reasoning_effort) == ("grok-4.7", "")
    kernel.handle("다시")
    assert rig.model.requests[-1].reasoning_effort == ""


def test_choice_made_while_running_waits_for_the_next_task(tmp_path, catalog):
    rig, kernel = _kernel(tmp_path, [text_response("답")])
    kernel._run = object()  # 실행 중인 작업이 있는 것처럼
    assert kernel.choose_model("grok-4.7", "high") == "pending"
    assert kernel.reasoning_effort == "" and kernel.pending_model == ("grok-4.7", "high")  # 지금 작업에는 적용하지 않는다
    kernel._run = None
    kernel.handle("질문")
    assert rig.model.requests[0].reasoning_effort == "high" and kernel.pending_model is None


def test_model_api_rejects_remote_and_bad_values_and_lists_supported_efforts(tmp_path, catalog):
    _, kernel = _kernel(tmp_path)
    status, view = model_api(kernel, "get", {}, False)  # 보기는 어디서나
    assert status == 200 and [m["name"] for m in view["models"]] == ["grok-4.7", "grok-mini"]
    assert [e["value"] for e in view["models"][0]["reasoning"]] == ["low", "high"]
    assert [e["label"] for e in view["models"][0]["reasoning"]] == ["낮음", "높음"]  # 쉬운 한국어 이름, 내부 값은 공급자 이름
    assert view["models"][1]["reasoning"] == [] and view["models"][1]["reasoning_note"]  # 지원 안 하면 이유가 있다
    assert model_api(kernel, "set", {"model": "grok-4.7", "effort": "high"}, False)[0] == 403  # 원격은 바꾸지 못한다
    assert model_api(kernel, "set", {"model": "없는-모델"}, True)[0] == 400
    assert model_api(kernel, "set", {"model": "grok-mini", "effort": "high"}, True)[0] == 400
    assert model_api(kernel, "set", {"model": 3}, True)[0] == 400
    status, ok = model_api(kernel, "set", {"model": "grok-4.7", "effort": "high"}, True)
    assert status == 200 and ok["result"] == "applied" and ok["effort"] == "high" and "캐시" in ok["cache_note"]


def test_default_model_offers_efforts_and_the_screen_disables_the_select_without_them():
    """grok-4.7은 실측 뒤 강도를 열었다. 선언이 빈 모델이면 화면이 선택 상자를 끈다."""
    spec = provider.model_catalog("xai")[0]
    assert spec.name == "grok-4.7" and spec.reasoning == ("low", "medium", "high", "xhigh")
    assert "es.disabled = remote || !spec.reasoning.length" in APP_JS and "다음 작업부터 적용" in APP_JS


def test_request_body_carries_effort_only_when_chosen():
    model = XaiModel(lambda force: "t")
    base = dict(messages=[{"role": "user", "content": "안녕"}], tools=[], conv_id="c", model="grok-4.7")
    assert "reasoning" not in model._body(ModelRequest(**base))
    assert model._body(ModelRequest(**base, reasoning_effort="high"))["reasoning"] == {"effort": "high"}


def test_model_keys_are_protected_from_the_models_own_tools():
    assert is_protected_key("model.name") and is_protected_key("model.provider")


# ---------------------------------------------------------------- U-6 첨부
def test_attach_is_a_paperclip_icon_button_with_name_and_tooltip():
    start = HTML.index('id="btn-attach"')
    tag = HTML[HTML.rindex("<button", 0, start):HTML.index("</button>", start)]
    assert 'aria-label="첨부"' in tag and 'title="첨부"' in tag and "<svg" in tag and "aria-hidden" in tag
    assert ">첨부<" not in tag  # 글자 버튼이 아니다
    assert '$("btn-attach").onclick = function () { $("file-input").click(); }' in APP_JS  # 기능은 그대로
    assert 'id="file-input" multiple' in HTML and 'id="chips"' in HTML  # 첨부 표시도 그대로
    assert 'id="scope-help"' in HTML and "허용 범위" in HTML  # 범위 도움말 한 줄
