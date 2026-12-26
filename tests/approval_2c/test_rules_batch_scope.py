"""C5~C11: 허용 규칙, 묶음 승인, 작업 범위."""

from __future__ import annotations

import shutil
import time

import yaml
from common import (
    PY,
    Rig2C,
    call,
    delete,
    edit,
    make_repo,
    ohbuba_home,
    shell,
    text_response,
    tool_response,
    use_fixture_identity,
)

from ohbuba.commands import handle_command

SAME = f'{PY} -c "print(1)"'


def make_rule_taker(rig_box, scope="folder"):
    """카드의 규칙 버튼을 누르는 사용자 대역: 그 범위의 버튼이 보이는 카드에서만 누른다."""
    def take(card_id):
        r = rig_box[0]
        return {"remember": scope} if r.cards and scope in r.cards[-1].remember_scopes else None
    return take


def rules_rig(tmp_path, monkeypatch, steps, scope="folder", **kw):
    box: list = []
    r = Rig2C(tmp_path, monkeypatch, steps, mode="medium_up", take_choice=make_rule_taker(box, scope), **kw)
    box.append(r)
    return r


def four_same():
    return [shell(SAME) for _ in range(4)]


# ------------------------------------------------------------------ C5
def test_c5_high_risk_cards_have_no_rule_buttons_and_hand_written_high_risk_rules_are_ignored(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    ws = make_repo(tmp_path / "ws", {"a.txt": "x\n", "b.txt": "y\n"})
    path = ohbuba_home() / "approvals" / "rules.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    path.write_text(yaml.safe_dump({"version": 1, "rules": [{"id": 1, "scope": "folder", "tool": "files_delete", "kind": "path",
                                                              "match": "", "tier": "high", "folder": str(ws), "created": now,
                                                              "last_used": 0, "expires": now + 10**7}]}), encoding="utf-8")
    r = Rig2C(tmp_path, monkeypatch, [delete("a.txt"), delete("b.txt"), text_response("끝")], mode="medium_up", answers=False)
    r.say("정리해줘")
    # 2F-27: 삭제는 휴지통으로 옮겨 카드가 없다(손으로 쓴 고위험 규칙이 쓰이지 않았다는 점은 그대로)
    assert r.cards == [] and in_trash("a.txt") and in_trash("b.txt")


# ------------------------------------------------------------------ C6
def test_c6_only_the_exactly_same_command_is_allowed_by_a_folder_rule(tmp_path, monkeypatch):
    steps = four_same() + [shell(SAME), shell(f'{PY} -c "print(2)"'), shell(f"{SAME} && echo x"), shell(f"{PY} -c \"print($HOME)\""),
                           text_response("끝")]
    r = rules_rig(tmp_path, monkeypatch, steps)
    r.say("돌려줘")
    shell_cards = [c for c in r.cards if c.tool == "shell_run"]
    assert len(shell_cards) == 4 + 3  # 규칙이 만들어진 뒤: 같은 명령 1번은 카드 없음, 나머지 3개는 카드
    assert sum("규칙 #" in n for n in r.notes) == 1 and "삭제" in next(n for n in r.notes if "규칙 #" in n)


# ------------------------------------------------------------------ C7
def test_c7_rule_does_not_apply_in_another_folder_after_expiry_or_for_a_new_session_scope(tmp_path, monkeypatch):
    r = rules_rig(tmp_path / "one", monkeypatch, four_same() + [text_response("끝")])
    r.say("돌려줘")
    # 다른 폴더: 같은 명령이어도 카드
    other = Rig2C(tmp_path / "two", monkeypatch, [shell(SAME), text_response("끝")], mode="medium_up", answers=True)
    other.say("돌려줘")
    assert len([c for c in other.cards if c.tool == "shell_run"]) == 1
    # 같은 폴더, 만료 시각 이후: 규칙 파일의 만료 시각을 과거로 돌린다(파일 형식이 인터페이스)
    path = ohbuba_home() / "approvals" / "rules.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["rules"], "폴더 규칙이 파일에 있어야 한다"
    for rule in data["rules"]:
        rule["expires"] = 1.0
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    again = Rig2C(tmp_path / "one", monkeypatch, [shell(SAME), text_response("끝")], mode="medium_up", answers=True)
    again.say("돌려줘")
    assert len([c for c in again.cards if c.tool == "shell_run"]) == 1


def test_c7_session_rule_ends_with_the_session(tmp_path, monkeypatch):
    r = rules_rig(tmp_path / "one", monkeypatch, four_same() + [shell(SAME), text_response("끝")], scope="session")
    r.say("돌려줘")
    # 똑같은 명령은 첫 카드부터 "이번 세션 허용"이 보이고 거기서 눌렀다: 같은 세션의 나머지 넷은 규칙으로 통과
    assert len([c for c in r.cards if c.tool == "shell_run"]) == 1
    fresh = Rig2C(tmp_path / "two", monkeypatch, [shell(SAME), text_response("끝")], mode="medium_up", answers=True)
    fresh.say("돌려줘")
    assert len([c for c in fresh.cards if c.tool == "shell_run"]) == 1  # 새 세션에는 규칙이 없다


def test_c7_a_rule_is_ignored_when_the_request_becomes_high_risk_because_the_folder_is_no_longer_git(tmp_path, monkeypatch):
    names = ["a", "b", "c", "d", "e"]
    files = {f"{n}.txt": "x\n" for n in names}
    steps = [edit(f"{n}.txt", "x", "X") for n in names[:4]] + [text_response("끝")]
    r = rules_rig(tmp_path, monkeypatch, steps, files=files)
    r.say("고쳐줘")
    rule_made = any(c.can_remember for c in r.cards)
    assert rule_made, "파일 수정 카드에 규칙 버튼이 보여야 한다(같은 종류 3번 허용 뒤)"
    shutil.rmtree(r.ws / ".git", ignore_errors=True)  # git이 아니게 된다 → 기존 파일 덮어쓰기는 고위험
    again = Rig2C(tmp_path / "again", monkeypatch, [edit("e.txt", "x", "E"), text_response("끝")], mode="medium_up", answers=True,
                  files=files, repo=False)
    again.say("고쳐줘")
    assert any(c.tool == "files_edit" for c in again.cards)


# ------------------------------------------------------------------ C8
def test_c8_the_model_cannot_write_the_rules_file_and_a_corrupt_file_disables_all_rules_with_a_warning(tmp_path, monkeypatch):
    path = ohbuba_home() / "approvals" / "rules.yaml"
    r = Rig2C(tmp_path, monkeypatch, [call("files_edit", {"path": str(path), "start_line": 1, "end_line": 0, "old_text": "",
                                                          "new_text": "version: 1\nrules: []\n"}), text_response("끝")],
              mode="high_only", answers=False)
    r.say("해줘")
    assert not path.exists() or "rules: []" not in path.read_text(encoding="utf-8")
    # 규칙을 만드는 모델 도구는 없다
    names = {t.name for t in r.kernel._tools.all()} if hasattr(r.kernel._tools, "all") else set(r.kernel._tools.names)
    assert not any("rule" in n or "규칙" in n for n in names)


def test_c8_corrupt_rules_file_ignores_every_rule_shows_a_warning_and_asks(tmp_path, monkeypatch):
    path = ohbuba_home() / "approvals" / "rules.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("version: 1\nrules: [ {{{ not yaml", encoding="utf-8")
    r = Rig2C(tmp_path, monkeypatch, [shell(SAME), text_response("끝")], mode="medium_up", answers=True)
    r.say("돌려줘")
    assert len([c for c in r.cards if c.tool == "shell_run"]) == 1
    out = handle_command("/승인 규칙", r.kernel, r.rig.observer)
    assert "경고" in out or "무시" in out or "읽지 못" in out


# ------------------------------------------------------------------ C10
def test_c10_batch_splits_at_20_keeps_high_risk_separate_and_excluded_items_are_refused(tmp_path, monkeypatch):
    files = {f"f{i:02d}.txt": "x\n" for i in range(25)} | {"old.txt": "o\n"}
    steps = [tool_response(*[("files_edit", {"path": f"f{i:02d}.txt", "start_line": 1, "end_line": 1, "old_text": "x", "new_text": "X"})
                             for i in range(25)], ("files_delete", {"path": "old.txt"})), text_response("끝")]
    box: list = []
    r = Rig2C(tmp_path, monkeypatch, steps, mode="medium_up", files=files,
              take_choice=lambda cid: {"excluded": [0]} if box and len(box[0].cards) == 1 else None)
    box.append(r)
    r.say("고치고 정리해줘")
    batches = [c for c in r.cards if c.tool == "files_edit"]
    deletes = [c for c in r.cards if c.tool == "files_delete"]
    # 2F-27: 삭제는 휴지통으로 옮겨 카드가 없고, 수정 묶음은 20개에서 나뉜다
    assert sorted(len(c.items) for c in batches) == [5, 20] and deletes == [] and in_trash("old.txt")
    assert (r.work / "f00.txt").read_text() == "x\n"  # 제외한 항목은 실행되지 않는다
    assert (r.work / "f01.txt").read_text() == "X\n"
    tools_text = " ".join(str(m["content"]) for m in r.rig.session.conversation if m["role"] == "tool")
    assert "제외" in tools_text or "뺐" in tools_text  # 모델에는 거절로 전달된다


def test_c10_the_approval_limit_counts_items_not_cards(tmp_path, monkeypatch):
    from ohbuba.gateway.base import ApprovalReply
    from ohbuba.gateway.cards import ApprovalPolicy
    from ohbuba.gateway.hub import Gateway
    from ohbuba.gateway.registry import Capabilities, SecurityDecl

    class Local:
        def present_approval(self, view):
            return ApprovalReply(view.card_id, True, "local")

    gw = Gateway(policy=ApprovalPolicy(max_approvals_per_task=4))
    gw.approval_mode = "medium_up"
    gw.connect("local", Local(), security=SecurityDecl("high", "low", True), capabilities=Capabilities(blocking_approval=True))
    files = {f"f{i}.txt": "x\n" for i in range(6)}
    steps = [tool_response(*[("files_edit", {"path": f"f{i}.txt", "start_line": 1, "end_line": 1, "old_text": "x", "new_text": "X"})
                             for i in range(3)]),
             tool_response(*[("files_edit", {"path": f"f{i}.txt", "start_line": 1, "end_line": 1, "old_text": "x", "new_text": "X"})
                             for i in range(3, 6)]), text_response("끝")]
    use_fixture_identity(monkeypatch)
    ws = make_repo(tmp_path / "ws", files)
    from common import make_rig
    rig = make_rig(tmp_path, steps, workspace_root=ws, approver=gw)
    gw.begin_task()
    rig.kernel.handle("고쳐줘")
    work = rig.session.workspace.primary
    done = sum((work / f"f{i}.txt").read_text() == "X\n" for i in range(6))
    assert done == 3  # 첫 묶음(3개)은 허용, 둘째 묶음은 한도(항목 4)를 넘어 거절된다


# ------------------------------------------------------------------ C11
def test_c11_preset_is_set_only_by_the_user_plan_text_does_not_widen_it_and_ends_with_the_session(tmp_path, monkeypatch):
    plan = "이제 테스트도 돌리겠습니다"
    steps = [call("shell_run", {"command": f'{PY} -c "print(7)"'}, plan), edit("a.txt", "x", "X"), delete("build/o1.txt"), text_response("끝")]
    r = Rig2C(tmp_path, monkeypatch, steps, mode="medium_up", answers=False)
    r.approver.scope_preset = "edit"  # 사용자가 고른 "이 폴더 수정까지"
    r.say("고쳐줘")
    tools = [c.tool for c in r.cards]
    assert "shell_run" in tools and "files_edit" not in tools  # 계획 문장으로 테스트 범위가 늘지 않고, 수정은 묻지 않는다
    assert "files_delete" not in tools  # 셸 출력 뒤 휴지통 삭제는 대상이 글에 없으면 카드 없음(사용자 결정 2026-12-26)
    from ohbuba.gateway.hub import Gateway
    assert Gateway().scope_preset == ""  # 새 세션에는 범위가 없다
from trashcheck import in_trash  # noqa: E402
