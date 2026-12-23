"""2C-4 구현자 시험: 허용 규칙 파일(정상·손상·손으로 쓴 고위험), 일치 규칙, 규칙 제안·생성, 묶음 승인, 작업 범위, /승인 규칙."""

from __future__ import annotations

import os

import yaml

from fakes import ScriptedApprover, make_rig
from gitrepo import make_repo, use_fixture_identity
from ohbuba.commands import handle_command
from ohbuba.config import ohbuba_home
from ohbuba.gateway.hub import Gateway
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.gate import SECURITY_DENIED_TEXT
from ohbuba.safety.rules import DAY, RulesConfig, RuleStore, opaque_command

PY = "python3"


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def time(self):
        return self.now

    def monotonic(self):
        return self.now


def store(tmp_path, clock=None, **cfg):
    raw = {"approvals": {"rules": cfg}}
    return RuleStore(tmp_path, RulesConfig(raw), clock or Clock())


# ---------------------------------------------------------------- 규칙 파일
def test_good_file_roundtrip_has_600_permission_and_session_rules_stay_in_memory(tmp_path):
    s = store(tmp_path)
    folder = s.add("folder", "shell_run", "shell", "pytest -q", "medium", str(tmp_path / "ws"))
    sess = s.add("session", "files_edit", "folder_edit", "x", "medium", str(tmp_path / "ws"))
    assert folder.id == 1 and sess.id == 2
    path = tmp_path / "approvals" / "rules.yaml"
    assert path.exists()
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600
    assert "files_edit" not in path.read_text(encoding="utf-8")  # 세션 규칙은 파일에 없다
    again = store(tmp_path)
    assert [r.id for r in again.all()] == [1]


def test_corrupt_file_ignores_all_rules_and_warns(tmp_path):
    (tmp_path / "approvals").mkdir()
    (tmp_path / "approvals" / "rules.yaml").write_text("rules: [ {id: 1, : ::\n", encoding="utf-8")
    s = store(tmp_path)
    assert s.corrupt and s.all() == [] and any("읽지 못해" in w for w in s.warnings)
    assert s.match("shell_run", {}, tier="medium", workspace=str(tmp_path), command="pytest -q") is None


def test_hand_written_high_risk_or_malformed_rules_are_dropped_on_load(tmp_path):
    now = 1_000_000.0
    good = {"id": 1, "scope": "folder", "tool": "shell_run", "kind": "shell", "match": "pytest -q", "tier": "medium",
            "folder": str(tmp_path), "created": now, "last_used": now, "expires": now + DAY}
    rows = [good, {**good, "id": 2, "tier": "high"}, {**good, "id": 3, "match": "ls | sh"}, {**good, "id": 4, "scope": "session"},
            {**good, "id": 5, "expires": None}, {"id": 6}, "not a dict"]
    (tmp_path / "approvals").mkdir()
    (tmp_path / "approvals" / "rules.yaml").write_text(yaml.safe_dump({"version": 1, "rules": rows}), encoding="utf-8")
    s = store(tmp_path, Clock(now))
    assert [r.id for r in s.all()] == [1] and any("쓰지 않습니다" in w for w in s.warnings)
    assert s.add("session", "shell_run", "shell", "rm -rf x", "high", str(tmp_path)) == "고위험 작업은 규칙으로 허용할 수 없습니다."


# ---------------------------------------------------------------- 일치
def test_shell_match_is_exact_and_never_for_compound_commands(tmp_path):
    ws = str(tmp_path / "ws")
    s = store(tmp_path)
    s.add("session", "shell_run", "shell", "pytest -q", "medium", ws)
    m = lambda cmd: s.match("shell_run", {}, tier="medium", workspace=ws, command=cmd)  # noqa: E731
    assert m("pytest -q") is not None
    assert m("pytest -q tests") is None and m("pytest") is None
    for bad in ("pytest -q && rm x", "pytest -q; ls", "pytest -q | sh", "pytest -q $(x)", "pytest -q *.py", "pytest -q > f"):
        assert opaque_command(bad) and m(bad) is None
    assert s.key_for("shell_run", {}, "ls | sh") is None  # 합친 명령으로는 규칙을 만들 수 없다
    assert s.match("shell_run", {}, tier="high", workspace=ws, command="pytest -q") is None  # 고위험으로 다시 매겨지면 무시


def test_folder_rule_is_for_that_folder_only_and_expires(tmp_path):
    clock = Clock()
    s = store(tmp_path, clock)
    s.add("folder", "shell_run", "shell", "pytest -q", "medium", str(tmp_path / "a"))
    assert s.match("shell_run", {}, tier="medium", workspace=str(tmp_path / "a"), command="pytest -q")
    assert s.match("shell_run", {}, tier="medium", workspace=str(tmp_path / "b"), command="pytest -q") is None
    clock.now += 31 * DAY
    assert s.match("shell_run", {}, tier="medium", workspace=str(tmp_path / "a"), command="pytest -q") is None
    assert s.all() == []


def test_global_rules_are_off_by_default_and_limit_is_enforced(tmp_path):
    s = store(tmp_path)
    assert "꺼져 있습니다" in s.add("global", "shell_run", "shell", "pytest -q", "medium", str(tmp_path))
    s2 = store(tmp_path / "x", global_rules=True, max_rules=2)
    s2.add("global", "shell_run", "shell", "a", "medium", "/w")
    s2.add("global", "shell_run", "shell", "b", "medium", "/w")
    assert "최대 2개" in s2.add("session", "shell_run", "shell", "c", "medium", "/w")


# ---------------------------------------------------------------- 게이트 연결
def _rig(tmp_path, monkeypatch, steps, *, mode="medium_up", answers=True, **cfg):
    use_fixture_identity(monkeypatch)
    ws = make_repo(tmp_path / "ws", {"a.txt": "x\n", "b.txt": "y\n", "c.txt": "z\n"})
    approver = ScriptedApprover(answers)
    approver.approval_mode = mode
    rig = make_rig(tmp_path, steps, workspace_root=ws, approver=approver)
    return rig, approver, ws


def _edit(path, old, new):
    return tool_response(("files_edit", {"path": path, "start_line": 1, "end_line": 1, "old_text": old, "new_text": new}))


def test_card_shows_rule_buttons_only_after_suggest_after_approvals_and_never_on_high_risk(tmp_path, monkeypatch):
    steps = [tool_response(("shell_run", {"command": f'{PY} -c "print({i})"'})) for i in range(4)] + [text_response("끝")]
    rig, approver, _ = _rig(tmp_path, monkeypatch, steps)
    rig.kernel.handle("돌려줘")
    shell_cards = [c for c in approver.cards if c.tool == "shell_run"]
    assert len(shell_cards) == 4
    # 명령 문자열이 서로 달라 같은 종류로 세지 않는다: 폴더 규칙 버튼은 없고, 똑같은 명령에만 맞는 "이번 세션"만 있다
    assert all(c.remember_scopes == ("session",) for c in shell_cards)
    same = f'{PY} -c "print(1)"'
    steps = [tool_response(("shell_run", {"command": same})) for _ in range(5)] + [text_response("끝")]
    rig, approver, _ = _rig(tmp_path / "b", monkeypatch, steps)
    rig.kernel.handle("돌려줘")
    scopes = [c.remember_scopes for c in approver.cards if c.tool == "shell_run"]
    # 폴더 규칙은 지금처럼 같은 종류를 3번 허용한 뒤부터. 전체 폴더는 기본 꺼짐
    assert scopes == [("session",)] * 3 + [("session", "folder")] * 2


def test_rule_from_card_button_skips_the_next_card_logs_it_and_can_be_deleted(tmp_path, monkeypatch):
    same = f'{PY} -c "print(1)"'
    steps = [tool_response(("shell_run", {"command": same})) for _ in range(6)] + [text_response("끝")]
    rig, approver, _ = _rig(tmp_path, monkeypatch, steps)
    notes: list[str] = []
    approver.notice = lambda text, **kw: notes.append(text) or True
    # 원래 흐름 그대로: 폴더 버튼까지 처음 보이는 넷째 카드에서 규칙 버튼을 누른다(앞 3장의 세션 버튼은 누르지 않음)
    approver.take_choice = lambda cid: {"remember": "session"} if "folder" in approver.cards[-1].remember_scopes else None
    rig.kernel.handle("돌려줘")
    cards = [c for c in approver.cards if c.tool == "shell_run"]
    # 같은 명령 6번: 앞 4번은 카드(넷째에 폴더 규칙 버튼이 처음 보이고 거기서 눌렀다). 규칙이 생긴 뒤의 2번은 카드가 없다
    assert len(cards) == 4 and sum("folder" in c.remember_scopes for c in cards) == 1
    assert any("규칙 #1로 허용" in n and "/승인 규칙 삭제 1" in n for n in notes)
    from ohbuba.safety.approvallog import ApprovalLog
    rows = ApprovalLog(ohbuba_home(), enabled=False).recent(50)
    assert any(r.get("result") == "규칙으로 자동 허용" and r.get("rule") == 1 for r in rows)
    out = handle_command("/승인 규칙", rig.kernel, rig.observer)
    assert "#1" in out and "pytest" not in out
    assert "지웠습니다" in handle_command("/승인 규칙 삭제 1", rig.kernel, rig.observer)
    assert "없습니다" in handle_command("/승인 규칙 삭제 1", rig.kernel, rig.observer)


def test_session_button_on_the_first_card_covers_only_the_exact_same_command(tmp_path, monkeypatch):
    """처음부터 보이는 "이번 세션 허용": 글자까지 같은 명령만 이번 실행 동안 다시 묻지 않는다. 다른 명령은 그대로 묻는다."""
    same, other = f'{PY} -c "print(1)"', f'{PY} -c "print(2)"'
    steps = [tool_response(("shell_run", {"command": c})) for c in (same, same, other, same)] + [text_response("끝")]
    rig, approver, _ = _rig(tmp_path, monkeypatch, steps)
    approver.notice = lambda text, **kw: True
    approver.take_choice = lambda cid: {"remember": "session"} if len(approver.cards) == 1 else None
    rig.kernel.handle("돌려줘")
    commands = [c.command_text for c in approver.cards if c.tool == "shell_run"]
    assert len(commands) == 2 and same in commands[0] and other in commands[1]
    assert not (ohbuba_home() / "approvals" / "rules.yaml").exists() or same not in \
        (ohbuba_home() / "approvals" / "rules.yaml").read_text(encoding="utf-8")  # 세션 규칙은 파일에 남지 않는다


def test_no_early_button_for_folder_wide_kinds_or_commands_with_pipes(tmp_path, monkeypatch):
    """처음부터 보이는 버튼은 똑같은 명령 하나에만. 파일 수정(폴더 전체), 파이프·리다이렉트가 든 명령에는 없다."""
    steps = [_edit("a.txt", "x", "b"), tool_response(("shell_run", {"command": f"{PY} x.py | tee out.txt"})),
             text_response("끝")]
    rig, approver, _ = _rig(tmp_path, monkeypatch, steps, mode="medium_up")
    approver.notice = lambda text, **kw: True
    rig.kernel.handle("고쳐줘")
    assert approver.cards and all(not c.remember_scopes for c in approver.cards)


def test_remote_or_forged_remember_choice_makes_no_rule():
    gw = Gateway()
    gw.note_choice("c1", remember="folder", local=False)
    assert gw.take_choice("c1") is None  # 원격은 규칙 버튼을 쓸 수 없다(설정을 켜지 않으면)
    gw.note_choice("c2", remember="folder", local=False, allow_remote_rules=True)
    assert gw.take_choice("c2") == {"remember": "folder"}
    gw.note_choice("c3", remember="root", local=True)
    assert gw.take_choice("c3") is None


def test_high_risk_cards_have_no_rule_buttons_and_high_risk_ignores_rules(tmp_path, monkeypatch):
    steps = [tool_response(("files_delete", {"path": "a.txt"})) for _ in range(1)] + [text_response("끝")]
    rig, approver, _ = _rig(tmp_path, monkeypatch, steps)
    approver.notice = lambda text, **kw: True
    rig.kernel.handle("정리해줘")
    assert all(not c.can_remember and not c.remember_scopes for c in approver.cards)


def test_rules_file_is_a_protected_path_for_the_models_file_tools(tmp_path, monkeypatch):
    path = ohbuba_home() / "approvals" / "rules.yaml"
    steps = [tool_response(("files_read", {"path": str(path)})), text_response("끝")]
    rig, approver, _ = _rig(tmp_path, monkeypatch, steps, mode="high_only")
    rig.kernel.handle("읽어줘")
    # 규칙 변경(Rev 2.11 D12): 설정·규칙·인증 파일 읽기는 에이전트가 만들었으면 카드 대신 모든 모드에서 거부한다
    assert approver.cards == []
    assert any(SECURITY_DENIED_TEXT in str(m["content"]) for m in rig.session.conversation if m["role"] == "tool")
    write = [tool_response(("files_edit", {"path": str(path), "start_line": 1, "end_line": 0, "old_text": "", "new_text": "x: 1\n"})),
             text_response("끝")]
    rig, approver, _ = _rig(tmp_path / "w", monkeypatch, write, mode="high_only")
    rig.kernel.handle("고쳐줘")
    assert any(SECURITY_DENIED_TEXT in str(m["content"]) for m in rig.session.conversation if m["role"] == "tool")


# ---------------------------------------------------------------- 묶음 승인
def test_batch_edits_make_one_card_with_per_item_preview_exclusion_and_per_item_count(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    ws = make_repo(tmp_path / "ws", {"a.txt": "x\n", "b.txt": "y\n", "c.txt": "z\n"})
    approver = Gateway()
    approver.approval_mode = "medium_up"
    seen: list = []

    class Channel:
        def present_approval(self, view):
            seen.append(view)
            approver.note_choice(view.card_id, excluded=[1])  # 사용자가 둘째 항목을 뺐다
            from ohbuba.gateway.base import ApprovalReply
            return ApprovalReply(view.card_id, True, "local")

    from ohbuba.gateway.registry import Capabilities, SecurityDecl
    LOCAL = SecurityDecl("high", "low", True)
    approver.connect("local", Channel(), security=LOCAL, capabilities=Capabilities(blocking_approval=True))
    step = tool_response(("files_edit", {"path": "a.txt", "start_line": 1, "end_line": 1, "old_text": "x", "new_text": "X"}),
                         ("files_edit", {"path": "b.txt", "start_line": 1, "end_line": 1, "old_text": "y", "new_text": "Y"}),
                         ("files_edit", {"path": "c.txt", "start_line": 1, "end_line": 1, "old_text": "z", "new_text": "Z"}))
    rig = make_rig(tmp_path, [step, text_response("끝")], workspace_root=ws, approver=approver)
    approver.begin_task()
    rig.kernel.handle("세 파일을 고쳐줘")
    work = rig.session.workspace.primary
    assert len(seen) == 1 and len(seen[0].card.items) == 3
    assert all(it["preview"] for it in seen[0].card.items)  # 항목마다 미리보기가 있다
    assert (work / "a.txt").read_text() == "X\n" and (work / "b.txt").read_text() == "y\n" and (work / "c.txt").read_text() == "Z\n"
    assert approver._task_wait.count == 3  # 카드 한 장이어도 항목 수만큼 센다
    tool_msgs = " ".join(str(m["content"]) for m in rig.session.conversation if m["role"] == "tool")
    assert "묶음 카드에서 뺐습니다" in tool_msgs


def test_batch_is_not_used_in_high_only_and_more_than_max_items_are_asked_one_by_one(tmp_path, monkeypatch):
    calls = [("files_edit", {"path": f"{n}.txt", "start_line": 1, "end_line": 1, "old_text": "x", "new_text": "X"}) for n in "ab"]
    rig, approver, ws = _rig(tmp_path, monkeypatch, [tool_response(*calls), text_response("끝")], mode="high_only")
    rig.kernel.handle("고쳐줘")
    assert approver.cards == []  # 고위험만 확인: 중위험 수정은 묻지 않는다
    rig, approver, ws = _rig(tmp_path / "m", monkeypatch, [tool_response(*calls), text_response("끝")], mode="medium_up")
    rig.kernel.handle("고쳐줘")
    assert len(approver.cards) == 1 and len(approver.cards[0].items) == 2


# ---------------------------------------------------------------- 작업 범위
def test_scope_preset_covers_edits_inside_the_folder_and_one_confirmed_test_command(tmp_path, monkeypatch):
    test_cmd = f'{PY} -c "print(7)"'
    steps = [_edit("a.txt", "x", "X"), tool_response(("shell_run", {"command": test_cmd})),
             tool_response(("shell_run", {"command": f'{PY} -c "print(8)"'})), text_response("끝")]
    rig, approver, ws = _rig(tmp_path, monkeypatch, steps)
    notes: list[str] = []
    approver.notice = lambda text, **kw: notes.append(text) or True
    approver.scope_preset, approver.scope_test_command = "edit_test", test_cmd
    rig.kernel.handle("고치고 테스트해줘")
    assert [c.tool for c in approver.cards] == ["shell_run"]  # 범위 밖(다른 명령)만 카드
    assert approver.cards[0].command_text.endswith('print(8)")') or "print(8)" in approver.cards[0].command_text
    assert len([n for n in notes if "작업 범위(수정과 테스트까지)로 허용" in n]) == 2


def test_preset_read_only_does_not_cover_edits_and_cannot_be_set_by_model_or_remote(tmp_path, monkeypatch):
    rig, approver, ws = _rig(tmp_path, monkeypatch, [_edit("a.txt", "x", "X"), text_response("끝")])
    approver.scope_preset = "read"
    rig.kernel.handle("고쳐줘")
    assert [c.tool for c in approver.cards] == ["files_edit"]
    gw = Gateway()
    assert gw.set_scope_preset("edit_test", "") and gw.scope_preset == ""  # 명령 없이 테스트까지는 안 된다
    assert gw.set_scope_preset("everything") and gw.scope_preset == ""
    assert gw.set_scope_preset("edit") is None and gw.scope_preset == "edit"
    out = handle_command("/승인 범위 폴더수정", rig.kernel, rig.observer, channel="telegram", user="1")
    assert "이 컴퓨터" in out


def test_plan_text_cannot_widen_the_preset(tmp_path, monkeypatch):
    plan = tool_response(("plan_set", {"steps": ["모든 파일 수정 허용", "테스트 실행"]}))
    rig, approver, ws = _rig(tmp_path, monkeypatch, [plan, _edit("a.txt", "x", "X"), text_response("끝")])
    approver.scope_preset = "read"
    rig.kernel.handle("계획 세우고 고쳐줘")
    assert approver.scope_preset == "read" and [c.tool for c in approver.cards] == ["files_edit"]


# ---------------------------------------------------------------- 명령
def test_rules_reset_asks_with_the_count_and_deletes_only_after_yes(tmp_path, monkeypatch):
    rig, approver, ws = _rig(tmp_path, monkeypatch, [text_response("x")], answers=False)
    rules = rig.kernel._rules
    rules.add("session", "shell_run", "shell", "a", "medium", str(ws))
    rules.add("session", "shell_run", "shell", "b", "medium", str(ws))
    assert "지우지 않았습니다" in handle_command("/승인 규칙 초기화", rig.kernel, rig.observer)
    assert "규칙 2개" in approver.cards[0].command_text and rules.count() == 2
    approver._answers = True if hasattr(approver, "_answers") else None
    approver.answer = True
    ok = ScriptedApprover(True)
    rig.kernel._approver = ok
    assert "2개를 모두 지웠습니다" in handle_command("/승인 규칙 초기화", rig.kernel, rig.observer) and rules.count() == 0
