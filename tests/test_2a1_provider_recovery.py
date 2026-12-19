"""2A-1: 공급자 오류 분류, 재시도, 일시 정지, /재개, 실패 호출 비용."""

from __future__ import annotations

import httpx
import pytest

from fakes import FakeClock, make_rig
from ohbuba.commands import handle_command
from ohbuba.config import Config
from ohbuba.errors import ModelError
from ohbuba.models.base import ModelRequest
from ohbuba.models.fake import FakeModel, text_response, tool_response
from ohbuba.models.recovery import (
    AUTH,
    CONTENT,
    CONTEXT,
    QUOTA,
    RATE,
    SERVER,
    TIMEOUT,
    ProviderError,
    ProviderPause,
    RecoveringModel,
    RetryPolicy,
    classify_http,
)
from ohbuba.models.xai import XaiModel

REQ = ModelRequest(messages=[{"role": "user", "content": "hi"}], tools=[], conv_id="c", model="m")


def err(kind, retry_after=None):
    return ProviderError("오류", "이유", "다음", kind=kind, retry_after=retry_after)


def raiser(exc):
    def step(request):
        raise exc
    return step


def wrap(steps, **kw):
    sleeps: list[float] = []
    model = RecoveringModel(FakeModel(steps), kw.pop("policy", RetryPolicy()), sleep=sleeps.append,
                            jitter=lambda: 0.0, **kw)
    return model, sleeps


# ---- 분류 (가짜 HTTP 서버) ----
def xai_with(status, body="", headers=None, *, raises=None):
    def handler(request):
        if raises:
            raise raises
        return httpx.Response(status, text=body, headers=headers or {})
    return XaiModel(lambda force: "fake-token", client=httpx.Client(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("status,body,kind", [
    (401, "", AUTH), (402, '{"error":"balance exhausted"}', QUOTA), (429, "slow", RATE), (500, "x", SERVER),
    (503, "x", SERVER), (400, "maximum context length exceeded", CONTEXT), (400, "content policy violation", CONTENT),
])
def test_http_status_is_classified(status, body, kind):
    with pytest.raises(ProviderError) as info:
        xai_with(status, body).complete(REQ)
    assert info.value.kind == kind and info.value.status == status


def test_retry_after_header_is_read_and_timeouts_are_classified():
    with pytest.raises(ProviderError) as info:
        xai_with(429, "slow", {"Retry-After": "7"}).complete(REQ)
    assert info.value.retry_after == 7.0
    with pytest.raises(ProviderError) as info:
        xai_with(200, raises=httpx.ReadTimeout("t")).complete(REQ)
    assert info.value.kind == TIMEOUT
    with pytest.raises(ProviderError) as info:  # 완료 이벤트 없이 스트림이 닫힘 = 끊김
        xai_with(200, "data: {\"type\":\"response.created\"}\n\n").complete(REQ)
    assert info.value.kind == TIMEOUT
    assert classify_http(418, "teapot").kind == "other"


def test_403_refusal_is_content_not_login_problem():
    """실제 시험에서 공급자가 같은 요청을 간헐적으로 403으로 거절했다. 로그인 안내와 '소용없다'로 잘못 안내하지 않는다."""
    body = '{"code":"permission-denied","error":"I\'m sorry, I can\'t help with that request."}'
    err_ = classify_http(403, body)
    assert err_.kind == CONTENT and err_.status == 403
    assert "로그인이나 모델 이름 문제가 아닙니다" in err_.next_step  # 로그인 문제가 아니라고 알린다
    assert "소용없" not in err_.next_step  # 다시 보내면 통과하기도 한다
    # 진짜 권한 오류(모델 접근 권한 등)는 그대로 모델 이름·로그인 확인 안내
    real = classify_http(403, '{"code":"permission-denied","error":"You do not have access to this model."}')
    assert real.kind == "other" and "로그인 상태를 확인" in real.next_step


REFUSAL_BODY = '{"code":"permission-denied","error":"I\'m sorry, I can\'t help with that request."}'


def test_403_refusal_is_sent_once_more_and_can_pass():
    """간헐적인 거절(거절 문구가 있는 403)은 같은 요청을 한 번 더 보낸다. 기다리지 않고 알림 한 줄."""
    notices: list[str] = []
    model, sleeps = wrap([raiser(classify_http(403, REFUSAL_BODY)), text_response("ok")], notice=notices.append)
    assert model.complete(REQ).text == "ok"
    assert sleeps == [] and len(notices) == 1 and "한 번 다시 보냅니다" in notices[0]


def test_403_refusal_is_retried_only_once_then_tells_the_user():
    failed: list[int] = []
    model, _ = wrap([raiser(classify_http(403, REFUSAL_BODY))] * 3 + [text_response("never")],
                    on_failed_attempt=lambda req, e, attempt: failed.append(attempt))
    with pytest.raises(ProviderError) as info:
        model.complete(REQ)
    assert failed == [1, 2]  # 두 번 보내고 멈춘다(세 번째는 보내지 않음)
    assert info.value.kind == CONTENT and info.value.status == 403
    assert "다시 보냈지만 또 거절" in info.value.next_step


def test_content_policy_refusal_is_not_retried():
    """내용 정책 위반처럼 문구가 분명한 거절과 진짜 권한 오류는 지금처럼 바로 알린다."""
    for exc in (classify_http(400, "content policy violation"),
                classify_http(403, '{"error":"You do not have access to this model."}')):
        failed: list[int] = []
        model, _ = wrap([raiser(exc), text_response("never")],
                        on_failed_attempt=lambda req, e, attempt, seen=failed: seen.append(attempt))
        with pytest.raises(ProviderError):
            model.complete(REQ)
        assert failed == [1]


# ---- 재시도와 대기 ----
def test_429_backs_off_exponentially_then_succeeds():
    model, sleeps = wrap([raiser(err(RATE)), raiser(err(RATE)), raiser(err(RATE)), text_response("ok")])
    assert model.complete(REQ).text == "ok" and sleeps == [1.0, 2.0, 4.0]


def test_retry_after_overrides_the_backoff():
    model, sleeps = wrap([raiser(err(RATE, retry_after=3)), text_response("ok")])
    model.complete(REQ)
    assert sleeps == [3]


def test_attempt_limits_per_kind_then_pause():
    for kind, limit in ((RATE, 4), (SERVER, 3), (TIMEOUT, 1)):
        model, sleeps = wrap([raiser(err(kind))] * (limit + 1))
        with pytest.raises(ProviderPause) as info:
            model.complete(REQ)
        assert len(sleeps) == limit and info.value.kind == kind and "/재개" in info.value.next_step


def test_total_wait_over_the_cap_pauses_instead_of_waiting():
    model, sleeps = wrap([raiser(err(RATE, retry_after=40)), raiser(err(RATE, retry_after=40))])
    with pytest.raises(ProviderPause):
        model.complete(REQ)
    assert sleeps == [40]  # 두 번째 40초는 합계 60초를 넘어 기다리지 않는다


def test_quota_pauses_without_retry_and_stop_mode_raises():
    model, sleeps = wrap([raiser(err(QUOTA))])
    with pytest.raises(ProviderPause) as info:
        model.complete(REQ)
    assert sleeps == [] and info.value.kind == QUOTA
    model, _ = wrap([raiser(err(QUOTA))], policy=RetryPolicy(on_quota_exhausted="stop"))
    with pytest.raises(ProviderError):
        model.complete(REQ)


def test_auth_pauses_with_login_hint_and_content_is_not_retried():
    model, sleeps = wrap([raiser(classify_http(401, ""))])
    with pytest.raises(ProviderPause) as info:
        model.complete(REQ)
    assert "로그인" in info.value.next_step and sleeps == []
    model, sleeps = wrap([raiser(err(CONTENT))])
    with pytest.raises(ProviderError):
        model.complete(REQ)
    assert sleeps == []


def test_context_overflow_compacts_once():
    smaller = ModelRequest(messages=[], tools=[], conv_id="c", model="m")
    model, _ = wrap([raiser(err(CONTEXT)), text_response("ok")], compact=lambda r: smaller)
    assert model.complete(REQ).text == "ok"
    model, _ = wrap([raiser(err(CONTEXT)), raiser(err(CONTEXT))], compact=lambda r: smaller)
    with pytest.raises(ProviderError):
        model.complete(REQ)


def test_policy_floors_bad_numbers_to_defaults():
    p = RetryPolicy.from_raw({"provider": {"retry": {"max_attempts_429": 0, "base_delay_sec": -1}}})
    assert p.max_attempts_429 == 4 and p.base_delay_sec == 1.0


# ---- 커널: 일시 정지, /재개, 도구 이중 실행 없음, 비용 ----
def test_quota_pauses_the_run_and_resume_continues_without_rerunning_tools(tmp_path):
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "a.txt").write_text("hello\n", encoding="utf-8")
    clock = FakeClock()
    sleeps: list[float] = []
    state = {"n": 0}

    def flaky(request):
        state["n"] += 1
        if state["n"] <= 1:
            raise err(QUOTA)
        return text_response("끝")

    rig = make_rig(tmp_path, [tool_response(("files_read", {"path": "a.txt"})), flaky, text_response("끝")],
                   clock=clock, sleep=sleeps.append)
    rig.kernel.handle("읽어 줘")
    assert rig.sink.responses[-1].outcome == "paused" and "/재개" in rig.sink.responses[-1].text
    clock.advance(3600)  # 정지 시간은 25분 상한에서 빠진다
    assert handle_command("/재개", rig.kernel, rig.observer) == ""
    assert rig.sink.responses[-1].outcome == "answer" and rig.sink.responses[-1].text.startswith("끝")
    reads = [r for r in rig.audit.rows() if r["kind"] == "call" and r["tool"] == "files_read"]
    assert len(reads) == 1  # 도구는 다시 실행되지 않았다
    assert [m["role"] for m in rig.session.conversation].count("user") == 1  # 사용자 메시지는 다시 넣지 않았다
    assert (tmp_path / "ohbuba_home" / "paused" / f"{rig.session.session_id}.json").is_file()


def test_resume_without_pause_says_so(tmp_path):
    rig = make_rig(tmp_path, [text_response("x")])
    assert "일시 정지된 작업이 없습니다" in handle_command("/재개", rig.kernel, rig.observer)


def test_retries_inside_the_kernel_do_not_repeat_tools_and_failed_calls_cost_budget(tmp_path):
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "a.txt").write_text("hello\n", encoding="utf-8")
    sleeps: list[float] = []
    clock = FakeClock()
    rig = make_rig(tmp_path, [tool_response(("files_read", {"path": "a.txt"})), raiser(err(SERVER)),
                              raiser(err(SERVER)), text_response("끝")], clock=clock, sleep=sleeps.append)
    before = rig.observer.spend_usd_since(0)
    rig.kernel.handle("읽어 줘")
    assert rig.sink.responses[-1].outcome == "answer" and len(sleeps) == 2
    reads = [r for r in rig.audit.rows() if r["kind"] == "call" and r["tool"] == "files_read"]
    assert len(reads) == 1
    failed = rig.observer._db.execute("SELECT COUNT(*), SUM(cost_usd) FROM calls WHERE purpose='failed'").fetchone()
    assert failed[0] == 2 and failed[1] > 0 and rig.observer.spend_usd_since(0) > before


def test_quota_failures_are_not_billed_but_stop_mode_ends_with_an_error(tmp_path):
    cfg = Config()
    cfg.raw["provider"]["on_quota_exhausted"] = "stop"
    rig = make_rig(tmp_path, [raiser(err(QUOTA))], config=cfg)
    rig.kernel.handle("안녕")
    assert rig.sink.responses[-1].outcome == "error"
    assert rig.observer._db.execute("SELECT COUNT(*) FROM calls WHERE purpose='failed'").fetchone()[0] == 0


def test_content_refusal_is_reported_with_its_reason(tmp_path):
    rig = make_rig(tmp_path, [raiser(ProviderError("모델이 요청을 거부함", "정책 위반", "표현을 바꾸세요", kind=CONTENT))])
    rig.kernel.handle("안녕")
    assert rig.sink.responses[-1].outcome == "error" and "정책 위반" in rig.sink.responses[-1].text


def test_plain_model_errors_still_work_as_before(tmp_path):
    rig = make_rig(tmp_path, [raiser(ModelError("깨짐", "이유", "다음"))])
    rig.kernel.handle("안녕")
    assert rig.sink.responses[-1].outcome == "error"
