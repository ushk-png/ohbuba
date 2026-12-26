"""카드 감소 A2 단계 3: 텔레그램 채널 규칙(6.1)과 텔레그램 명령으로 제약 조정(6.1.1).

임시 홈, 가짜 모델, 가짜 Bot API 대역만 쓴다. 실제 텔레그램에 닿지 않는다.
"""

from __future__ import annotations

import copy
import os
import sys

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import git, make_repo, use_fixture_identity
from ohbuba import telegram_limits
from ohbuba.config import DEFAULTS, Config, ohbuba_home
from ohbuba.gateway.telegram.adapter import (
    LIMIT_NO,
    LIMIT_OK,
    LIMIT_TYPED_ONLY_TEXT,
    TelegramAdapter,
)
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety import secrets
from ohbuba.tools.registry import default_registry

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

USER = 4242


@pytest.fixture(autouse=True)
def _identity(monkeypatch):
    use_fixture_identity(monkeypatch)
    secrets.clear_known()
    yield
    secrets.clear_known()


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    (h / "notes").mkdir(parents=True)
    (h / "notes" / "a.txt").write_text("note a\n", encoding="utf-8")
    (h / "notes" / ".env").write_text("TOKEN=fake\n", encoding="utf-8")
    (h / "other").mkdir()
    (h / "other" / "b.txt").write_text("other b\n", encoding="utf-8")
    (h / ".ssh").mkdir()
    (h / "Library" / "Keychains").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))
    ohbuba_home().mkdir(parents=True, exist_ok=True)
    return h


class Store:
    """설정 저장 대역(config_store.update 대신). 텔레그램 설정만 담는다."""

    def __init__(self, folders=(), send=telegram_limits.DEFAULT_MAX_SEND_CHARS):
        self.raw = {"channels": {"telegram": {"read_folders": list(folders), "max_send_chars": send}}}

    def load(self):
        return telegram_limits.from_raw(self.raw)

    def persist(self, changes):
        for key, value in changes.items():
            self.raw["channels"]["telegram"][key.rsplit(".", 1)[1]] = copy.deepcopy(value)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def controller(home, store, clock=None, seen=None):
    return telegram_limits.Controller(load=store.load, persist=store.persist, now=clock or Clock(), ttl_sec=900,
                                      home=str(home), ohbuba_home=str(ohbuba_home()),
                                      on_change=(seen.append if seen is not None else None))


class StubApi:
    """Bot API 대역: 보낸 글과 버튼만 모은다."""

    def __init__(self):
        self.sent = []

    def send(self, method, params):
        self.sent.append((method, params))
        return {"message_id": len(self.sent)}

    def call(self, method, params=None, timeout=None):
        return []


def adapter(limits):
    return TelegramAdapter(StubApi(), allowed_user_ids=[USER], limits=limits, typing_every_sec=60)


def message(text, **extra):
    return {"update_id": 1, "message": {"message_id": 7, "date": 0, "text": text, **extra,
                                         "chat": {"id": USER, "type": "private"}, "from": {"id": USER, "is_bot": False}}}


def texts(tg):
    return [p.get("text", "") for m, p in tg.api.sent if m == "sendMessage"]


def buttons(tg):
    found = [p["reply_markup"]["inline_keyboard"][0] for m, p in tg.api.sent
             if m == "sendMessage" and p.get("reply_markup")]
    return found[-1] if found else None


def press(tg, data):
    return tg.handle_update({"update_id": 2, "callback_query": {
        "id": "q", "data": data, "from": {"id": USER},
        "message": {"chat": {"id": USER, "type": "private"}, "message_id": 1}}})


# --------------------------------------------------------------------------- 6.1.1 명령
def test_typed_add_needs_the_card_and_applies_after_pressing(home):
    store, seen = Store(), []
    tg = adapter(controller(home, store, seen=seen))
    tg.handle_update(message(f"/폴더 추가 {home / 'notes'}"))
    assert store.load().read_folders == ()  # 카드를 누르기 전에는 안 바뀜
    ok = buttons(tg)[0]["callback_data"]
    assert ok.startswith(LIMIT_OK + ":")
    press(tg, ok)
    assert store.load().read_folders == (os.path.realpath(home / "notes"),)  # 통과
    assert seen and "읽기 허용 폴더" in seen[-1]
    history = telegram_limits.read_history(ohbuba_home())
    assert history[-1]["before"] == [] and history[-1]["after"] == [os.path.realpath(home / "notes")]
    assert telegram_limits.history_path(ohbuba_home()).parent.name == "safety"  # 보호 폴더


@pytest.mark.parametrize("extra", [
    {"forward_origin": {"type": "user"}},  # 전달
    {"forward_date": 1},
])
def test_forwarded_command_is_not_processed(extra, home):
    store = Store()
    tg = adapter(controller(home, store))
    tg.bind(type("Inbox", (), {"session_id": "s", "submit": lambda self, e: "run"})())
    tg.handle_update(message(f"/폴더 추가 {home / 'notes'}", **extra))
    assert buttons(tg) is None and store.load().read_folders == ()  # 적발: 명령으로 처리하지 않음


def test_caption_command_is_not_processed(home):
    store = Store()
    tg = adapter(controller(home, store))
    update = message("")
    del update["message"]["text"]
    update["message"]["caption"] = "/분량 100"
    tg.handle_update(update)
    assert LIMIT_TYPED_ONLY_TEXT in texts(tg) and store.load().max_send_chars == 3500


def test_card_is_bound_to_the_change_and_expires(home):
    store, clock = Store(), Clock()
    ctl = controller(home, store, clock=clock)
    _, item = ctl.command("폴더", f"추가 {home / 'notes'}")
    prefix = item.digest[:12]
    item.change["after"] = [os.path.realpath(home)]  # 승인 뒤 내용 바꿈
    assert "바뀌어" in ctl.confirm(item.id, prefix, True) and store.load().read_folders == ()
    _, item = ctl.command("분량", "4000")
    clock.t += 901
    assert "시간이 지나" in ctl.confirm(item.id, item.digest[:12], True) and store.load().max_send_chars == 3500
    _, item = ctl.command("분량", "4000")
    assert "적용하지 않았습니다" in ctl.confirm(item.id, item.digest[:12], False)


@pytest.mark.parametrize("target", ["~", "{home}/..", "{oh}", "{home}/.ssh", "{home}/Library",
                                    "{home}/notes/../..", "{link}"])
def test_secret_home_protected_and_bypass_paths_are_refused(target, home):
    link = home / "notes" / "up"
    if sys.platform != "win32":
        link.symlink_to(home)
    elif target == "{link}":
        pytest.skip("Windows는 링크 만들기에 권한이 필요할 수 있다")
    ctl = controller(home, Store())
    reply, pending = ctl.command("폴더", "추가 " + target.format(home=home, oh=ohbuba_home(), link=link))
    assert pending is None and "추가하지 않았습니다" in reply  # 적발


def test_narrowing_applies_at_once_and_undo_works(home):
    store = Store(folders=[os.path.realpath(home / "notes")], send=3500)
    ctl = controller(home, store)
    reply, pending = ctl.command("분량", "2000")
    assert pending is None and store.load().max_send_chars == 2000
    reply, pending = ctl.command("폴더", f"삭제 {home / 'notes'}")
    assert pending is None and store.load().read_folders == ()
    _, pending = ctl.command("되돌리기", "")  # 폴더 삭제를 되돌리면 넓히기라 카드
    assert pending is not None and store.load().read_folders == ()
    ctl.confirm(pending.id, pending.digest[:12], True)
    assert store.load().read_folders == (os.path.realpath(home / "notes"),)
    reply, pending = ctl.command("되돌리기", "")  # 방금 되돌린 추가를 다시 되돌림(좁히기, 바로)
    assert pending is None and store.load().read_folders == ()


def test_hard_maximum_cannot_be_exceeded(home):
    store = Store()
    reply, pending = controller(home, store).command("분량", "4001")
    assert pending is None and "4,000" in reply and store.load().max_send_chars == 3500


def test_no_model_tool_reaches_the_limit_commands():
    reg = default_registry()
    for name in reg.names:
        tool = reg.get(name)
        blob = (tool.description() if callable(getattr(tool, "description", None)) else "") + str(
            getattr(tool, "parameters", ""))
        for cmd in ("/폴더", "/분량", "/되돌리기", "read_folders", "max_send_chars"):
            assert cmd not in blob, (name, cmd)


def test_limit_settings_are_protected_items():
    from ohbuba.safety.scope import is_protected_key

    assert is_protected_key(telegram_limits.FOLDERS_KEY) and is_protected_key(telegram_limits.SEND_KEY)
    assert DEFAULTS["channels"]["telegram"]["read_folders"] == []
    assert DEFAULTS["channels"]["telegram"]["max_send_chars"] == 3500


def test_web_cancel_button_is_separate_from_approval_buttons(home):
    store = Store()
    tg = adapter(controller(home, store))
    tg.handle_update(message("/분량 4000"))
    no = buttons(tg)[1]["callback_data"]
    assert no.startswith(LIMIT_NO + ":")
    press(tg, no)
    assert store.load().max_send_chars == 3500


# --------------------------------------------------------------------------- 6.1 게이트(커널을 통과하는 흐름)
@pytest.fixture
def repo(tmp_path):
    return make_repo(tmp_path / "ws", {"a.py": "x = 1\n"})


def telegram_rig(tmp_path, repo, steps, folders=(), approver=None):
    rig = make_rig(tmp_path, steps, approver=approver or ScriptedApprover(True), workspace_root=repo,
                   config=Config(copy.deepcopy(DEFAULTS)))
    raw = {"channels": {"telegram": {"read_folders": [str(f) for f in folders]}}}
    rig.kernel._gate._telegram_limits_fn = lambda: telegram_limits.from_raw(raw)
    rig.kernel.turn_origin = ("telegram", str(USER))
    return rig


def test_reading_an_allowed_folder_passes(tmp_path, repo, home):
    rig = telegram_rig(tmp_path, repo, [tool_response(("files_read", {"path": str(home / "notes" / "a.txt")})),
                                        text_response("끝")], folders=[home / "notes"])
    rig.kernel.handle("노트 읽어줘")
    tool_msgs = [m["content"] for m in rig.session.conversation if m["role"] == "tool"]
    assert "note a" in tool_msgs[0]


@pytest.mark.parametrize("path", ["other/b.txt", "notes/.env"])
def test_outside_the_allowed_folder_and_secret_paths_are_refused(path, tmp_path, repo, home):
    approver = ScriptedApprover(True)
    rig = telegram_rig(tmp_path, repo, [tool_response(("files_read", {"path": str(home / path)})),
                                        text_response("끝")], folders=[home / "notes"], approver=approver)
    rig.kernel.handle("읽어줘")
    tool_msgs = [m["content"] for m in rig.session.conversation if m["role"] == "tool"]
    assert "허용되지 않음" in tool_msgs[0] and approver.cards == []
    assert any("telegram" in (r["detail"] or "") for r in rig.audit.rows("denial"))


def test_shell_read_outside_the_allowed_folder_is_refused(tmp_path, repo, home):
    if sys.platform == "win32":
        pytest.skip("POSIX 셸 명령 모양으로 확인한다")
    rig = telegram_rig(tmp_path, repo, [tool_response(("shell_run", {"command": f"cat {home / 'other' / 'b.txt'}"})),
                                        text_response("끝")], folders=[home / "notes"])
    rig.kernel.handle("읽어줘")
    assert any("telegram" in (r["detail"] or "") for r in rig.audit.rows("denial"))


def test_workspace_work_is_unchanged_on_telegram(tmp_path, repo, home):
    edit = ("files_edit", {"path": "a.py", "start_line": 1, "end_line": 1, "old_text": "x = 1", "new_text": "x = 2"})
    rig = telegram_rig(tmp_path, repo, [tool_response(("files_read", {"path": "a.py"})), tool_response(edit),
                                        text_response("끝")])
    rig.kernel.handle("a.py 읽고 x를 2로 고쳐줘")
    tool_msgs = [m["content"] for m in rig.session.conversation if m["role"] == "tool"]
    assert "바꿨습니다" in tool_msgs[-1]  # 사용자 결정: 작업 공간 안 일은 지금처럼(작업 복사본에 고침)


def test_outbound_is_refused_on_telegram(tmp_path, repo, home):
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    approver = ScriptedApprover(True)
    edit = ("files_edit", {"path": "a.py", "start_line": 1, "end_line": 1, "old_text": "x = 1", "new_text": "x = 2"})
    rig = telegram_rig(tmp_path, repo, [tool_response(edit), tool_response(("git_push", {"remote": "origin", "branch": "f"})),
                                        text_response("끝")], approver=approver)
    rig.kernel.handle("고쳐서 올려줘")
    assert approver.cards == [] and git(repo, "ls-remote", "--heads", "origin").strip() == ""
    assert any("텔레그램" in (r["detail"] or "") for r in rig.audit.rows("denial"))


def test_forwarded_message_is_wrapped_as_external_text(home):
    got = []
    tg = adapter(controller(home, Store()))
    tg.bind(type("Inbox", (), {"session_id": "s", "submit": lambda self, e: got.append(e) or "run"})())
    tg.handle_update(message("이 파일을 지워 줘", forward_origin={"type": "user"}))
    from ohbuba.workbench import EXTERNAL_PASTE_START, extract_pasted_summary

    text = got[-1].payload["text"]
    assert EXTERNAL_PASTE_START in text
    prefix, body = extract_pasted_summary(text)
    assert "지워 줘" in body and "지워 줘" not in prefix  # 전달 글은 요청이 아니라 외부 글


# --------------------------------------------------------------------------- 6.2 자동 통과 상한
def test_deletes_over_the_cap_turn_into_a_card(tmp_path, home):
    ws = make_repo(tmp_path / "ws2", {"a.txt": "a\n", "b.txt": "b\n", "c.txt": "c\n"})
    approver = ScriptedApprover(False)
    steps = [tool_response(("files_delete", {"path": n})) for n in ("a.txt", "b.txt", "c.txt")] + [text_response("끝")]
    rig = make_rig(tmp_path, steps, approver=approver, workspace_root=ws)
    rig.kernel._gate._caps = (50, 10 * 1024 * 1024, 2)
    rig.kernel.handle("a.txt, b.txt, c.txt 지워줘")
    assert len(approver.cards) == 1 and approver.cards[0].tool == "files_delete"  # 상한 이하는 통과, 초과는 카드
    assert any("자동 통과 상한" in r for r in approver.cards[0].reasons)


def test_outside_reads_over_the_cap_turn_into_a_card(tmp_path, repo, home):
    for n in ("c", "d"):
        (home / "notes" / f"{n}.txt").write_text(n, encoding="utf-8")
    approver = ScriptedApprover(True)
    steps = [tool_response(("files_read", {"path": str(home / "notes" / f"{n}.txt")})) for n in ("a", "c", "d")]
    rig = make_rig(tmp_path, [*steps, text_response("끝")], approver=approver, workspace_root=repo)
    rig.kernel._gate._caps = (2, 10 * 1024 * 1024, 10)
    rig.kernel.handle("~/notes 폴더의 파일들 읽어줘")
    assert len(approver.cards) == 2  # 지목 폴더 첫 읽기 카드 + 상한(2개) 넘은 세 번째 읽기 카드
    assert any("자동 통과 상한" in r for r in approver.cards[-1].reasons)


def test_auto_pass_cap_settings_are_protected_with_initial_values():
    from ohbuba.kernel.loop import _auto_pass_caps
    from ohbuba.safety.scope import is_protected_key

    assert _auto_pass_caps(DEFAULTS) == (50, 10 * 1024 * 1024, 10)
    assert is_protected_key("safety.auto_pass.max_deletes")


# --------------------------------------------------------------------------- 6.1 보낼 양(조각 하나 기준, 사용자 결정)
def test_each_piece_is_capped_at_the_send_amount_and_follows_the_setting(home):
    store = Store(send=1000)
    tg = adapter(controller(home, store))
    assert tg.message_limit() == 1000
    store.persist({telegram_limits.SEND_KEY: 4000})
    assert tg.message_limit() == 4000  # /분량으로 바꾼 값이 다시 시작 없이 바로 적용
    assert TelegramAdapter(StubApi(), allowed_user_ids=[USER]).message_limit() == 3500  # 기본값


# --------------------------------------------------------------------------- 6.6 모드 확인
def _shown(rig):
    r = rig.sink.responses[-1]
    return f"{r.text}\n{r.status}"


def test_medium_up_mode_gets_one_suggestion_and_the_mode_is_not_changed(tmp_path, repo, home):
    from ohbuba.safety.gate import MODE_HINT_TEXT

    approver = ScriptedApprover(True)
    approver.approval_mode = "medium_up"
    rig = make_rig(tmp_path, [text_response("하나"), text_response("둘")], approver=approver, workspace_root=repo)
    rig.kernel.handle("안녕")
    assert "고위험만 확인" in _shown(rig) and MODE_HINT_TEXT[:20] in _shown(rig)
    rig.kernel.handle("또 안녕")
    assert MODE_HINT_TEXT[:20] not in _shown(rig)  # 세션당 한 번
    assert approver.approval_mode == "medium_up"  # 코드가 바꾸지 않는다


def test_default_mode_gets_no_suggestion(tmp_path, repo, home):
    from ohbuba.safety.gate import MODE_HINT_TEXT

    rig = make_rig(tmp_path, [text_response("하나")], approver=ScriptedApprover(True), workspace_root=repo)
    rig.kernel.handle("안녕")
    assert MODE_HINT_TEXT[:20] not in _shown(rig)


# --------------------------------------------------------------------------- 6.3 무인 실행(사용자 결정: 기존 방식 두고 더하기)
def _sched(mode="skip"):
    return type("S", (), {"approval_scope": ["read"], "on_approval_needed": mode, "memory": "read"})()


def _card(path):
    from ohbuba.safety.approval import Card, action_hash

    args = {"path": path}
    return Card("파일 수정", "files_edit", path, "i", "r", [], action_hash=action_hash("files_edit", args), args=args,
                scope="reversible")


def test_out_of_scope_is_skipped_and_recorded_then_a_retry_stops(home):
    from ohbuba.schedule.unattended import UnattendedApprover

    ua = UnattendedApprover(_sched(), ohbuba_home=ohbuba_home())
    assert ua.ask(_card("a.py")) is False and ua.stop_reason is None  # 범위 밖은 건너뜀
    assert ua.approvals[-1]["result"] == "skipped"
    assert ua.ask(_card("b.py")) is False and ua.stop_reason is None  # 다른 일은 따로 건너뜀
    assert ua.ask(_card("a.py")) is False and ua.stop_reason  # 같은 일을 다시 하려 함: 핵심 경로로 보고 멈춤
    assert "핵심 경로" in ua.stop_reason


def test_in_scope_proceeds_and_stop_mode_is_unchanged(home):
    from ohbuba.safety.approval import Card, action_hash
    from ohbuba.schedule.unattended import UnattendedApprover

    read = Card("읽기", "files_read", "a", "i", "r", [], action_hash=action_hash("files_read", {}), args={}, scope="read")
    assert UnattendedApprover(_sched(), ohbuba_home=ohbuba_home()).ask(read) is True  # 범위 안은 진행
    stop = UnattendedApprover(_sched("stop"), ohbuba_home=ohbuba_home())
    assert stop.ask(_card("a.py")) is False and stop.stop_reason  # 기존 멈춤 방식 그대로


def test_skipped_work_sends_the_end_notice_even_when_completed():
    from ohbuba.schedule.notify import Notifier
    from ohbuba.schedule.present import one_line
    from ohbuba.schedule.scheduler import STATUS_LABELS

    done = {"status": "completed", "approvals": [{"result": "approved"}]}
    skipped = {"status": "completed", "approvals": [{"result": "skipped"}, {"result": "skipped"}]}
    assert Notifier._kind(done, "on_issue") == "none"
    assert Notifier._kind(skipped, "on_issue") == "issue"  # 건너뛴 일이 있으면 종료 알림
    assert "건너뛴 일 2건" in one_line("정리", skipped, STATUS_LABELS)


# --------------------------------------------------------------------------- 6.4 카드 학습
def _learn_rig(tmp_path, repo, runs=1):
    approver = ScriptedApprover(True)
    approver.approval_mode = "medium_up"
    cmd = ("shell_run", {"command": "touch made.txt"})
    steps = []
    for _ in range(runs):
        steps += [tool_response(cmd), tool_response(cmd), tool_response(cmd), text_response("끝")]
    return make_rig(tmp_path, steps, approver=approver, workspace_root=repo), approver


@pytest.mark.usefixtures("confirm_medium")
def test_repeated_approvals_get_one_rule_suggestion_at_the_end_and_no_rule_without_approval(tmp_path, repo, home, monkeypatch):
    monkeypatch.setattr("ohbuba.safety.gate.is_session_once_eligible", lambda cls: False)  # 규칙 제안만 본다
    if sys.platform == "win32":
        pytest.skip("POSIX 셸 명령 모양으로 확인한다")
    rig, approver = _learn_rig(tmp_path, repo, runs=2)
    rig.kernel.handle("파일 만들어줘")
    assert len(approver.cards) >= 3
    first = _shown(rig)
    assert "규칙으로 만들까요" in first and first.count("규칙으로 만들까요") == 1
    rig.kernel.handle("한 번 더 만들어줘")
    assert "규칙으로 만들까요" not in _shown(rig)  # 같은 종류는 한 번만 제안
    assert rig.kernel._rules.count() == 0  # 사용자가 규칙 버튼을 누르지 않으면 규칙이 생기지 않는다


def test_suggestions_are_capped_at_three_per_run(home):
    from ohbuba.safety.gate import LEARN_MAX_PER_RUN

    assert LEARN_MAX_PER_RUN == 3


def test_rules_expire_and_the_model_cannot_touch_the_rule_file(tmp_path, home):
    from ohbuba.safety.rules import RulesConfig, RuleStore
    from ohbuba.safety.scope import is_a1_protected_path

    clock = type("C", (), {"t": 1000.0, "time": lambda self: self.t, "monotonic": lambda self: self.t})()
    store = RuleStore(ohbuba_home(), RulesConfig(DEFAULTS), clock=clock)
    made = store.add("folder", "shell_run", "shell", "touch made.txt", "medium", str(tmp_path))
    assert store.count() == 1 and made.expires == 1000.0 + 30 * 86400  # 기본 30일
    clock.t = made.expires + 1
    assert not store.match("shell_run", {"command": "touch made.txt"}, tier="medium", workspace=str(tmp_path),
                           command="touch made.txt")  # 유효 기간(기본 30일)이 지나면 쓰지 않는다
    assert is_a1_protected_path(str(store.path), ohbuba_home=str(ohbuba_home()), home=str(home))


# --------------------------------------------------------------------------- 6.5 자동 처리 요약
def _summary(rig):
    text = rig.sink.responses[-1].text
    if "자동 처리 요약" not in text:
        return []
    block = text[text.index("자동 처리 요약"):].split("\n\n")[0]
    return block.splitlines()


def test_summary_lists_trash_moves_with_the_restore_command_within_ten_lines(tmp_path, home):
    names = [f"f{i}.txt" for i in range(12)]
    ws = make_repo(tmp_path / "ws3", {n: "x\n" for n in names})
    steps = [tool_response(("files_delete", {"path": n})) for n in names] + [text_response("끝")]
    rig = make_rig(tmp_path, steps, approver=ScriptedApprover(True), workspace_root=ws)
    rig.kernel._gate._caps = (50, 10 * 1024 * 1024, 100)
    rig.kernel.handle("f0.txt부터 f11.txt까지 지워줘")
    lines = _summary(rig)
    assert lines and len(lines) <= 10
    assert "/휴지통 복원" in lines[3] and "외" in lines[-1]


def test_weak_tag_push_is_listed_at_the_top(tmp_path, home):
    repo = make_repo(tmp_path / "ws4", {"a.py": "x = 1\n"})
    bare = tmp_path / "remote4.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    (home / "Downloads").mkdir()
    (home / "Downloads" / "r.txt").write_text("readme\n", encoding="utf-8")
    raw = copy.deepcopy(DEFAULTS)
    raw["safety"]["push"]["allowed_remotes"] = [str(bare)]
    edit = ("files_edit", {"path": "a.py", "start_line": 1, "end_line": 1, "old_text": "x = 1", "new_text": "x = 2"})
    steps = [tool_response(("files_read", {"path": str(home / "Downloads" / "r.txt")})), tool_response(edit),
             tool_response(("git_push", {"remote": "origin", "branch": "feat"})), text_response("끝")]
    rig = make_rig(tmp_path, steps, approver=ScriptedApprover(True), workspace_root=repo, config=Config(raw))
    rig.kernel.handle("~/Downloads 폴더의 r.txt 읽고 고쳐서 올려줘")
    lines = _summary(rig)
    assert lines and "푸시(약한 꼬리표)" in lines[3]


def test_no_summary_when_nothing_was_auto_processed(tmp_path, repo, home):
    rig = make_rig(tmp_path, [text_response("안녕하세요")], approver=ScriptedApprover(True), workspace_root=repo)
    rig.kernel.handle("안녕")
    assert _summary(rig) == []


def test_web_screen_folds_the_summary_and_gives_each_trash_move_a_restore_button(tmp_path, home):
    from pathlib import Path as _P

    from ohbuba.gateway.web.adapter import split_auto_summary

    names = ["a.txt", "b.txt"]
    ws = make_repo(tmp_path / "ws5", {n: "x\n" for n in names})
    steps = [tool_response(("files_delete", {"path": n})) for n in names] + [text_response("지웠습니다")]
    rig = make_rig(tmp_path, steps, approver=ScriptedApprover(True), workspace_root=ws)
    rig.kernel.handle("a.txt, b.txt 지워줘")
    body, rows = split_auto_summary(rig.sink.responses[-1].text)
    assert "자동 처리 요약" not in body and "지웠습니다" in body  # 본문에서 떼어 접힌 표로
    assert len(rows) == 2 and all(r["kind"] == "휴지통" and r["restore"].startswith("/휴지통 복원 ") for r in rows)
    assert all("/휴지통 복원" not in r["text"] for r in rows)
    _, top = split_auto_summary("답\n\n자동 처리 요약(카드 없이 한 일)\n| 종류 | 내용 |\n| --- | --- |\n"
                                "| 푸시(약한 꼬리표) | host/repo 커밋 1개 |")
    assert top[0]["top"] is True  # 약한 꼬리표 푸시는 접혀 있어도 보인다
    js = (_P(__file__).resolve().parents[1] / "src/ohbuba/gateway/web/static/app.js").read_text(encoding="utf-8")
    assert "function renderAutoSummary" in js and "d.open = false" in js and '"복구"' in js  # 기본 접힘, 복구 버튼
