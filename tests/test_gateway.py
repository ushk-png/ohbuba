"""C1 공통 기반: 가짜 채널 둘로 확인하는 통과 기준."""

from __future__ import annotations

import threading

import pytest

from fakes import FakeClock
from ohbuba import config_schema
from ohbuba.config import Config, load_config
from ohbuba.errors import ConfigError
from ohbuba.gateway.base import ApprovalReply, ApprovalView, ChannelAdapter
from ohbuba.gateway.cards import ApprovalPolicy, Risk
from ohbuba.gateway.events import (
    AGENT_RESPONSE,
    APPROVAL_RESPONSE,
    USER_MESSAGE,
    Event,
    new_session_id,
    valid_session_id,
)
from ohbuba.gateway.hub import Gateway
from ohbuba.gateway.output import render_for_channel, split_text
from ohbuba.gateway.queue import TaskQueue
from ohbuba.gateway.registry import STRICTEST, Capabilities, Registry, SecurityDecl
from ohbuba.kernel.exit import Response
from ohbuba.models.provider import PROVIDERS
from ohbuba.safety.approval import Card, action_hash
from ohbuba.safety.secrets import redact

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

HIGH = SecurityDecl("high", "low", True)
LOW = SecurityDecl("low", "high", False)
SCAN = "find /usr/local/ohbuba-test-nonexistent -name x"  # 읽기 전용이고 경고 카드가 뜨는 무해한 명령
KEY = "xai-" + "Qw3Er4Ty" * 5


class FakeChannel(ChannelAdapter):
    """기록하는 가짜 채널. replies가 있으면 승인 카드를 받는 즉시 그 답을 돌려준다(없으면 나중에 respond)."""

    def __init__(self, replies=None, fail_send=False) -> None:
        self.sent: list[Event] = []
        self.views: list[ApprovalView] = []
        self.closed: list[tuple[str, str]] = []
        self.replies = list(replies or [])
        self.fail_send = fail_send

    def send(self, event: Event) -> None:
        if self.fail_send:
            raise RuntimeError("연결 끊김")
        self.sent.append(event)

    def present_approval(self, view):
        self.views.append(view)
        return self.replies.pop(0)(view) if self.replies else None

    def close_approval(self, card_id, outcome):
        self.closed.append((card_id, outcome))

    def texts(self, kind=AGENT_RESPONSE):
        return [e.payload.get("text") for e in self.sent if e.kind == kind]


def card_for(tool="shell_run", args=None, risk="warning") -> Card:
    args = args or {"command": "ls"}
    return Card(title="t", tool=tool, command_text="ls", impact="x", reversible="y", reasons=["r"],
                action_hash=action_hash(tool, args), args=args, risk=risk)


def make(clock=None, policy=None, **kw):
    clock = clock or FakeClock()
    gw = Gateway(clock=clock, policy=policy or ApprovalPolicy(), **kw)
    return gw, clock


def two_channels(gw, a_trust=HIGH, b_trust=LOW, **kw):
    a, b = FakeChannel(**kw), FakeChannel()
    gw.connect("a", a, security=a_trust, capabilities=Capabilities(approval_buttons=True))
    gw.connect("b", b, security=b_trust, capabilities=Capabilities(approval_buttons=True,
                                                                  max_message_chars=40))
    return a, b


def msg(channel, text="hi", user="u1", ts=None, **payload):
    return Event(USER_MESSAGE, "s", channel, user, {"text": text, **payload}, ts)


# ------------------------------------------------------------------ 응답은 요청 채널로만
def test_response_goes_only_to_the_requesting_channel():
    gw, _ = make()
    a, b = two_channels(gw)
    assert gw.submit(msg("b")) == TaskQueue.RUN
    gw.run_pending(lambda task: gw.deliver(Response("answer", "답입니다", "상태")))
    assert b.texts() == ["답입니다"] and a.texts() == []
    assert gw.submit(msg("a")) == TaskQueue.RUN
    gw.run_pending(lambda task: gw.deliver(Response("answer", "두번째", "상태")))
    assert a.texts() == ["두번째"] and b.texts() == ["답입니다"]


# ------------------------------------------------------------------ 승인 카드는 둘 다에게, 먼저 응답한 쪽만 유효
def test_approval_card_goes_to_both_and_first_response_wins():
    gw, _ = make()
    a, b = two_channels(gw)
    box = {}

    def answer_from_b(view):  # b가 먼저 승인한다
        box["reply"] = gw.respond("b", ApprovalReply(view.card_id, True, "u1"))
        return None

    b.replies = [answer_from_b]
    assert gw.ask(card_for()) is True
    assert len(a.views) == 1 and len(b.views) == 1 and a.views[0].card_id == b.views[0].card_id
    assert box["reply"].result == "approved"
    assert a.closed == [(a.views[0].card_id, "approved")]  # 다른 채널의 카드는 "처리됨"으로 닫힌다
    assert gw.respond("a", ApprovalReply(a.views[0].card_id, True, "u1")).result == "used"


def test_blocking_channel_is_asked_last_and_can_approve_inline():
    gw, _ = make()
    sync = FakeChannel(replies=[lambda v: ApprovalReply(v.card_id, False, "local")])
    other = FakeChannel()
    seen = []
    sync.present_approval = lambda v, f=sync.present_approval: (seen.append("sync"), f(v))[1]
    other.present_approval = lambda v: (seen.append("async"), None)[1]
    gw.connect("sync", sync, security=HIGH, capabilities=Capabilities(blocking_approval=True))
    gw.connect("async", other, security=HIGH, capabilities=Capabilities(approval_buttons=True))
    assert gw.ask(card_for()) is False  # CLI처럼 그 자리에서 거절
    assert seen == ["async", "sync"]


# ------------------------------------------------------------------ 만료·재사용·다른 사용자·해시 불일치
def test_expired_card_is_refused_and_origin_channel_is_told_to_retry():
    gw, clock = make()
    a, b = two_channels(gw)
    gw.submit(msg("b"))
    b.replies = [lambda v: clock.advance(901) or None]  # 15분 지남(2F-28 기본값)
    assert gw.ask(card_for()) is False
    assert b.texts("error") and "다시 보내세요" in b.texts("error")[0]
    assert a.texts("error") == []  # 요청한 채널에만 알린다
    assert gw.respond("a", ApprovalReply(b.views[0].card_id, True, "u1")).result in ("expired", "used")


def test_expired_card_cannot_be_approved_late():
    gw, clock = make()
    a, _ = two_channels(gw)
    record = gw.broker.create("shell_run", "h", Risk.WARNING, ("a",))
    clock.advance(901)  # 기본 만료 15분(2F-28)
    assert gw.respond("a", ApprovalReply(record.card_id, True, "u1")).result == "expired"


def test_used_card_unknown_card_and_unlisted_user_are_refused():
    gw, _ = make()
    a, _ = two_channels(gw)
    gw.set_allowed_users("a", {"u1"})
    rec = gw.broker.create("shell_run", "h", Risk.WARNING, ("a",))
    assert gw.respond("a", ApprovalReply(rec.card_id, True, "intruder")).result == "not_allowed"
    assert gw.respond("a", ApprovalReply("nope", True, "u1")).result == "unknown"
    assert gw.respond("a", ApprovalReply(rec.card_id, True, "u1")).result == "approved"
    assert gw.respond("a", ApprovalReply(rec.card_id, True, "u1")).result == "used"
    rec2 = gw.broker.create("shell_run", "h", Risk.WARNING, ("a",))
    assert gw.respond("a", ApprovalReply(rec2.card_id, False, "u1")).result == "denied"
    assert gw.respond("a", ApprovalReply(rec2.card_id, True, "u1")).result == "used"  # 거절된 카드는 다시 못 씀


def test_tampered_content_after_approval_is_refused():
    gw, _ = make()
    a, _ = two_channels(gw)
    card = card_for(args={"command": "ls"})
    a.replies = [lambda v: ApprovalReply(v.card_id, True, "u1")]
    card.args["command"] = "rm -rf ~"  # 승인 대상 인자가 승인 뒤에 바뀜(해시 불일치)
    assert gw.ask(card) is False


def test_server_side_hash_verification_matches_only_same_content():
    gw, _ = make()
    rec = gw.broker.create("shell_run", action_hash("shell_run", {"command": "ls"}), Risk.WARNING, ("a",))
    gw.broker.respond(rec.card_id, True, channel="a", trust="high")
    assert gw.broker.verify_before_run(rec.card_id, action_hash("shell_run", {"command": "ls"}))
    assert not gw.broker.verify_before_run(rec.card_id, action_hash("shell_run", {"command": "ls -a"}))


# ------------------------------------------------------------------ 위험도별 원격 정책
@pytest.mark.parametrize("trust,risk,ok", [
    ("high", Risk.HIGH, True), ("high", Risk.EXTERNAL, True), ("high", Risk.WARNING, True),
    ("medium", Risk.HIGH, False), ("low", Risk.HIGH, False),
    ("medium", Risk.WARNING, True), ("low", Risk.WARNING, True), ("low", Risk.EXTERNAL, True),
])
def test_policy_by_trust_and_risk(trust, risk, ok):
    assert ApprovalPolicy().decide(risk, trust)[0] is ok


def test_high_risk_cannot_be_approved_remotely_by_default_but_can_locally():
    gw, _ = make()
    a, b = FakeChannel(), FakeChannel()
    gw.connect("a", a, security=HIGH, capabilities=Capabilities(blocking_approval=True))  # 로컬은 마지막에 묻는다
    gw.connect("b", b, security=LOW, capabilities=Capabilities(approval_buttons=True))
    card = card_for(risk="high")
    b.replies = [lambda v: gw.respond("b", ApprovalReply(v.card_id, True, "u1")) and None]
    a.replies = [lambda v: ApprovalReply(v.card_id, True, "local")]
    assert gw.ask(card) is True  # b의 승인은 거부되고 a(로컬)의 승인으로 진행
    assert b.views[0].can_approve is False and "컴퓨터에서 확인해 주세요" in b.views[0].blocked_reason
    assert a.views[0].can_approve is True
    rec = gw.broker.create("shell_run", "h", Risk.HIGH, ("b",))
    assert gw.respond("b", ApprovalReply(rec.card_id, True, "u1")).result == "high_risk_remote"


def test_high_risk_remote_can_be_enabled_by_setting():
    gw, _ = make(policy=ApprovalPolicy(approve_high_risk_remote=True))
    _, _ = two_channels(gw)
    rec = gw.broker.create("shell_run", "h", Risk.HIGH, ("b",))
    assert gw.respond("b", ApprovalReply(rec.card_id, True, "u1")).result == "approved"


def test_confirm_hash_chars_for_remote_external_actions():
    gw, _ = make(policy=ApprovalPolicy(confirm_hash_chars=4))
    two_channels(gw)
    rec = gw.broker.create("git_push", "abcd1234ef", Risk.EXTERNAL, ("b",))
    assert gw.respond("b", ApprovalReply(rec.card_id, True, "u1")).result == "confirm_required"
    assert gw.respond("b", ApprovalReply(rec.card_id, True, "u1", "zzzz")).result == "confirm_wrong"
    assert gw.respond("b", ApprovalReply(rec.card_id, True, "u1", "ABCD")).result == "approved"
    local = gw.broker.create("git_push", "abcd1234ef", Risk.EXTERNAL, ("a",))  # 로컬(높음)은 입력 없음
    assert gw.respond("a", ApprovalReply(local.card_id, True, "u1")).result == "approved"


def test_unknown_card_risk_is_treated_as_high():
    from ohbuba.gateway.cards import risk_of
    assert risk_of("something-new") is Risk.HIGH and risk_of(None) is Risk.WARNING


# ------------------------------------------------------------------ 승인 대기 상한
def test_approval_wait_is_tracked_and_total_wait_limit_stops_the_task():
    gw, clock = make(policy=ApprovalPolicy(max_total_wait_min=1, max_approvals_per_task=5))
    a, _ = two_channels(gw)
    a.replies = [lambda v: (clock.advance(90), ApprovalReply(v.card_id, True, "u1"))[1]]
    assert gw.ask(card_for()) is True
    assert gw.waited_sec == pytest.approx(90) and gw.limit_reached and "분" in gw.limit_reached
    gw.begin_task()
    assert gw.limit_reached is None  # 다음 작업은 새로 센다


def test_approval_count_limit_stops_the_task():
    gw, _ = make(policy=ApprovalPolicy(max_approvals_per_task=2))
    a, _ = two_channels(gw)
    a.replies = [lambda v: ApprovalReply(v.card_id, True, "u1")] * 3
    assert gw.ask(card_for()) is True and gw.ask(card_for()) is True
    assert gw.ask(card_for()) is False and "2건" in gw.limit_reached
    assert "묶어" in gw.limit_reached and "max_approvals_per_task" in gw.limit_reached  # Rev 1.4: 안내


# ------------------------------------------------------------------ 큐
def test_queue_runs_one_at_a_time_holds_three_and_rejects_the_fourth_waiting():
    gw, _ = make()
    a, b = two_channels(gw)
    results = [gw.submit(msg("a", f"m{i}")) for i in range(5)]
    assert results == ["run", "queued", "queued", "queued", "busy"]
    assert "작업 중" in b.texts("error")[0] if b.texts("error") else "작업 중" in a.texts("error")[0]
    handled = []
    gw.run_pending(lambda task: handled.append(task.text))
    assert handled == ["m0", "m1", "m2", "m3"]  # 순서대로, 거절된 m4는 실행되지 않음


def test_queue_is_shared_across_channels_and_each_reply_returns_to_its_channel():
    gw, _ = make()
    a, b = two_channels(gw)
    gw.submit(msg("a", "first"))
    gw.submit(msg("b", "second"))
    gw.run_pending(lambda task: gw.deliver(Response("answer", "re:" + task.text, "")))
    assert a.texts() == ["re:first"] and b.texts() == ["re:second"]


def test_messages_older_than_start_are_discarded_and_start_is_announced():
    gw, clock = make()
    a, _ = two_channels(gw)
    clock.advance(100)
    gw.start()
    assert gw.submit(msg("a", ts=clock.time() - 50)) == "stale"
    assert gw.submit(msg("a", ts=clock.time() + 1)) == "run"
    assert "지금 시작됨" in a.texts("progress")


def test_adapter_error_does_not_stop_the_kernel_side():
    gw, _ = make()
    bad, good = FakeChannel(fail_send=True), FakeChannel()
    gw.connect("bad", bad, security=HIGH)
    gw.connect("good", good, security=HIGH)
    gw.submit(msg("bad"))
    gw.run_pending(lambda task: gw.deliver(Response("answer", "x", "")))  # 예외 없이 끝난다
    assert gw.status["bad"] == "error" and gw.errors == [("bad", "RuntimeError")]
    gw.broadcast("progress", {"text": "알림"})
    assert good.texts("progress") == ["알림"]


def test_channel_recovers_after_a_later_send_succeeds():
    """보내기가 한 번 실패해 오류가 된 채널은, 다음 보내기가 성공하면 다시 알림을 받는다(점검A 4)."""
    gw, _ = make()
    phone = FakeChannel(fail_send=True)
    gw.connect("phone", phone, security=HIGH)
    gw.notify("첫 알림", "phone")
    assert gw.status["phone"] == "error" and gw.reachable_channels() == []
    phone.fail_send = False
    gw.notify("둘째 알림", "phone")
    assert gw.status["phone"] == "connected"
    assert gw.reachable_channels() == [("phone", False)]
    assert phone.texts("progress") == ["둘째 알림"]


def test_failed_start_is_not_cleared_by_an_unrelated_successful_call():
    """시작 실패처럼 보내기 밖의 실패는 다른 호출이 성공해도 오류로 남는다(잘못 '연결됨'으로 보이지 않게)."""
    gw, _ = make()
    phone = FakeChannel()
    gw.connect("phone", phone, security=HIGH)

    def broken_start():
        raise RuntimeError("시작 실패")

    gw._safe("phone", broken_start)
    gw._safe("phone", lambda: True)
    assert gw.status["phone"] == "error"


# ------------------------------------------------------------------ 비밀 가리기와 분할
def test_secret_straddling_the_split_boundary_is_masked():
    gw, _ = make()
    a, b = two_channels(gw)  # b는 한 메시지 40자
    text = "가" * 30 + "\n" + KEY + " 끝"
    assert KEY not in redact(text)
    gw.submit(msg("b"))
    gw.run_pending(lambda task: gw.deliver(Response("answer", text, "")))
    parts = b.texts()
    assert len(parts) >= 2 and all(KEY not in p for p in parts) and KEY[:20] not in "".join(parts)
    assert KEY[:12] not in "".join(parts) and all(len(p) <= 40 for p in parts)


def test_redaction_happens_before_splitting_not_after():
    # 비밀 값(60자 안팎)을 20자 한도로 나누면 조각마다 비밀 모양이 아니라서 나눈 뒤에는 못 가린다
    assert any(KEY in p for p in split_text("x " + KEY, 20)) is False  # 나눈 뒤에는 어느 조각도 비밀 모양이 아니다
    assert redact(" ".join(split_text("x " + KEY, 20))) != "[비밀:xai키]"
    assert all("Qw3Er4Ty" not in p for p in render_for_channel("x " + KEY, 20))  # 먼저 가리고 나누면 안전
    assert "[비밀:xai키]" in "".join(render_for_channel("가나다" + KEY, 20))  # 한글 바로 뒤의 비밀도 가린다
    assert render_for_channel("짧은 글", None) == ["짧은 글"]


def test_split_text_keeps_everything_and_respects_limit():
    text = ("줄 하나\n" * 30).strip()
    parts = split_text(text, 25)
    assert all(len(p) <= 25 for p in parts) and "".join(parts).replace("\n", "") == text.replace("\n", "")


# ------------------------------------------------------------------ 이벤트·신뢰·등록부
def test_unknown_or_newer_events_are_ignored_without_error():
    gw, _ = make()
    two_channels(gw)
    assert gw.submit({"kind": "hologram", "v": 1}) == "ignored"
    assert gw.submit({"kind": USER_MESSAGE, "v": 99, "channel": "a"}) == "ignored"
    assert gw.submit({"kind": USER_MESSAGE, "v": "x"}) == "ignored"
    assert gw.submit("garbage") == "ignored" and gw.ignored == 4
    ev = Event.from_dict({"kind": USER_MESSAGE, "v": 1, "channel": "a", "user_id": 7,
                          "payload": {"text": "hi"}, "future_field": True})
    assert ev is not None and ev.user_id == "7" and Event.from_dict(ev.to_dict()) == ev


def test_approval_response_event_is_routed_to_the_broker():
    gw, _ = make()
    two_channels(gw)
    rec = gw.broker.create("shell_run", "h", Risk.WARNING, ("a",))
    out = gw.submit({"kind": APPROVAL_RESPONSE, "v": 1, "channel": "a", "user_id": "u",
                     "payload": {"card_id": rec.card_id, "approved": True}})
    assert out == "approved"


def test_undeclared_security_is_registered_with_the_strictest_grade():
    gw, _ = make()
    gw.connect("mystery", FakeChannel())
    entry = gw.channels.get("mystery")
    assert entry.security == STRICTEST and entry.declared is False
    assert gw.trust_of("mystery") == "low" and gw.channels.warnings
    risk_ok = ApprovalPolicy().decide(Risk.HIGH, gw.trust_of("mystery"))
    assert risk_ok[0] is False


def test_fake_channel_registers_in_one_line_and_branches_on_capabilities_only():
    reg = Registry("channel")
    reg.register("f", FakeChannel(), security=HIGH, capabilities=Capabilities(file_receive=True, extra={"voice": True}))
    reg.register("g", FakeChannel(), security=LOW)
    assert [e.name for e in reg.with_capability("file_receive")] == ["f"]
    assert [e.name for e in reg.with_capability("voice")] == ["f"]
    with pytest.raises(ConfigError):
        reg.register("f", FakeChannel())  # 중복
    with pytest.raises(ConfigError):
        SecurityDecl("super", "low", True)  # 모르는 등급


def test_trust_grades_local_remote_and_claimed():
    web = SecurityDecl("high", "medium", True, remote_trust="medium")
    gw, _ = make()
    gw.connect("local", FakeChannel(), security=web, remote=False)
    gw.connect("remote", FakeChannel(), security=web, remote=True)
    gw.connect("tg", FakeChannel(), security=SecurityDecl("low", "high", False))
    assert [gw.trust_of(n) for n in ("local", "remote", "tg")] == ["high", "medium", "low"]
    assert gw.trust_of("tg", claimed="high") == "low"  # 이벤트가 더 높은 등급을 주장해도 선언을 넘지 못함
    assert gw.trust_of("local", claimed="low") == "low"


def test_session_id_rule():
    sid = new_session_id()
    assert valid_session_id(sid) and not valid_session_id("abc") and not valid_session_id(None)
    gw, _ = make()
    assert valid_session_id(gw.session_id)


# ------------------------------------------------------------------ 공급자 인터페이스
def test_grok_is_registered_with_declared_capabilities_and_model_switch_is_blocked():
    spec = PROVIDERS.get("xai").obj
    assert spec.auth == "oauth" and spec.builtin_search and "text" in spec.input_kinds
    assert spec.data_destination and spec.price_table == "budget.prices_usd_per_mtok"
    assert any(m.name == "grok-4.7" for m in spec.models)
    import tempfile
    from pathlib import Path

    from ohbuba.kernel.session import new_session
    from ohbuba.tools.workspace import Workspace
    with tempfile.TemporaryDirectory() as d:
        s = new_session(Workspace([Path(d)]))
    s.bind_model("xai", "grok-4.7")
    s.bind_model("xai", "grok-4.7")  # 같은 값은 괜찮다
    with pytest.raises(ConfigError):
        s.bind_model("xai", "other-model")
    with pytest.raises(ConfigError):
        s.bind_model("other", "grok-4.7")


# ------------------------------------------------------------------ 설정 스키마
def test_schema_declares_remote_changeability_and_checks():
    assert config_schema.remote_changeable("ui.theme") is True
    assert config_schema.remote_changeable("approvals.confirm_hash_chars") is False
    assert config_schema.remote_changeable("channels.web.port") is False
    assert config_schema.remote_changeable("not.declared") is False  # 선언이 없으면 로컬 전용
    assert {s.path for s in config_schema.checks_for("port")} == {"channels.web.port"}
    assert config_schema.BY_PATH["approvals.card_ttl_min"].default == 15


def test_unknown_config_keys_warn_and_are_kept(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text("config_version: 1\nmystery: 3\nchannels:\n  web:\n    port: 9000\n    bogus: 1\n"
                    "approvals:\n  card_ttl_min: 5\n  weird: 1\n", encoding="utf-8")
    cfg = load_config(path)
    joined = "\n".join(cfg.warnings)
    assert "mystery" in joined and "channels.web.bogus" in joined and "approvals.weird" in joined
    assert cfg.raw["mystery"] == 3 and cfg.raw["channels"]["web"]["bogus"] == 1  # 유지
    assert cfg.raw["channels"]["web"]["port"] == 9000 and cfg.raw["approvals"]["card_ttl_min"] == 5
    assert cfg.raw["channels"]["web"]["host"] == "127.0.0.1"  # 나머지는 기본값
    assert Config().warnings == ()


def test_newer_config_version_warns_and_bad_values_fail(tmp_path):
    path = tmp_path / "c.yaml"
    path.write_text("config_version: 14\n", encoding="utf-8")
    assert any("새롭" in w for w in load_config(path).warnings)
    for bad in ("channels:\n  web:\n    port: 99999\n", "approvals:\n  card_ttl_min: yes\n",
                "ui:\n  theme: neon\n", "queue:\n  max_waiting: -1\n"):
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config(path)


def test_config_defaults_feed_the_gateway_policy():
    cfg = Config()
    p = cfg.approval_policy()
    assert (p.card_ttl_min, p.confirm_hash_chars, p.approve_high_risk_remote) == (15, 0, False)
    assert (p.max_total_wait_min, p.max_approvals_per_task, cfg.queue_max_waiting) == (30, 30, 5)  # 규칙 변경(2-C): 한 작업의 승인 요청 상한 기본값 5 → 30
    assert cfg.raw["config_version"] == 13


# ------------------------------------------------------------------ 커널과의 연결
def test_kernel_excludes_approval_wait_from_run_time_limit(tmp_path):
    from fakes import make_rig
    from ohbuba.models.fake import text_response, tool_response

    clock = FakeClock()
    gw = Gateway(clock=clock)
    ch = FakeChannel(replies=[lambda v: (clock.advance(20 * 60), ApprovalReply(v.card_id, True, "u"))[1]])
    gw.connect("cli", ch, security=HIGH, capabilities=Capabilities(approval_buttons=True))
    rig = make_rig(tmp_path, [tool_response(("shell_run", {"command": SCAN})),
                              text_response("끝")], clock=clock, approver=gw)
    rig.kernel.handle("푸시")
    # 승인 대기 20분이 25분 상한을 소모하지 않으므로 시간 상한으로 끝나지 않는다
    assert rig.sink.responses and rig.sink.responses[0].outcome != "time_limit"


@pytest.mark.usefixtures("confirm_medium")
def test_kernel_stops_the_task_when_approval_limit_is_reached(tmp_path):
    from fakes import make_rig
    from ohbuba.models.fake import text_response, tool_response

    gw = Gateway(clock=FakeClock(), policy=ApprovalPolicy(max_approvals_per_task=1))
    ch = FakeChannel(replies=[lambda v: ApprovalReply(v.card_id, True, "u")] * 3)
    gw.connect("cli", ch, security=HIGH)
    gw.approval_mode = "medium_up"  # 규칙 변경(2-C): 기본 모드(고위험만 확인)에서는 이 경고 카드가 뜨지 않는다
    clock = gw._clock
    steps = [tool_response(("shell_run", {"command": SCAN})),
             tool_response(("shell_run", {"command": SCAN + " -type f"})),
             text_response("끝")]
    rig = make_rig(tmp_path, steps, clock=clock, approver=gw)
    gw.begin_task()
    rig.kernel.handle("푸시 두 번")
    reply = rig.sink.responses[0]
    assert reply.outcome == "error" and "승인 대기 상한" in reply.text


def test_gate_classifies_card_risk_for_remote_policy(tmp_path):
    from fakes import ScriptedApprover, make_rig
    from ohbuba.models.fake import text_response, tool_response

    approver = ScriptedApprover(False)
    rig = make_rig(tmp_path, [tool_response(("shell_run", {"command": "sudo ls"})),
                              tool_response(("shell_run", {"command": "find /usr/local -name x"})),
                              text_response("끝")], approver=approver)
    rig.kernel.handle("x")
    assert [c.risk for c in approver.cards] == ["high", "warning"]


def test_threaded_remote_response_unblocks_ask():
    gw, _ = make()
    a, b = two_channels(gw)
    done = {}

    def run():
        done["ok"] = gw.ask(card_for())

    t = threading.Thread(target=run)
    t.start()
    for _ in range(200):
        if b.views:
            break
        threading.Event().wait(0.01)
    gw.respond("b", ApprovalReply(b.views[0].card_id, True, "u1"))
    t.join(5)
    assert done["ok"] is True


def test_gateway_code_never_branches_on_channel_names():
    """이름으로 분기하지 않고 선언한 능력으로 분기한다(지시서 규칙 13)."""
    import re
    from pathlib import Path

    import ohbuba

    root = Path(ohbuba.__file__).parent / "gateway"
    pattern = re.compile(r"""(==|!=|\bin\b)\s*[("']?\s*["'](telegram|web|cli)["']""")
    offenders = [p.name for p in root.glob("*.py") if p.name != "cli.py" and pattern.search(p.read_text("utf-8"))]
    assert offenders == []
