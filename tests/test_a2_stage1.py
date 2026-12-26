"""카드 감소 A2 단계 1: 푸시 전용 도구 사전 검사(4.1.2), 셸 직접 푸시·발송 카드(4.1.3).

임시 홈(conftest), 임시 로컬 저장소와 로컬 bare 원격만 쓴다. 모델 호출은 가짜 모델이다.
"""

from __future__ import annotations

import copy
import json
import sys

import pytest

from fakes import ScriptedApprover, make_rig
from gitrepo import git, make_repo, use_fixture_identity
from ohbuba.checks import runner
from ohbuba.config import DEFAULTS, Config, ohbuba_home
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety import decision, secrets
from ohbuba.safety.allow_ledger import AllowLedger
from ohbuba.safety.approval import Grant, action_hash
from ohbuba.safety.approvallog import ApprovalLog
from ohbuba.safety.decision import (
    A2_RULES,
    ActionKind,
    DecisionEngine,
    DecisionInput,
    TargetKind,
    VerdictKind,
)
from ohbuba.safety.gate import SECURITY_DENIED_TEXT
from ohbuba.tools.base import ToolEnv, ToolLimits, ToolRegistry
from ohbuba.tools.git_push import normalize_remote_url
from ohbuba.tools.shell_run import ShellRun, clean_env
from ohbuba.tools.workspace import Workspace

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)

FAKE_KEY = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4"  # 키 모양(실제 키 아님)


@pytest.fixture(autouse=True)
def _identity(monkeypatch):
    use_fixture_identity(monkeypatch)
    secrets.clear_known()
    yield
    secrets.clear_known()


@pytest.fixture
def repo(tmp_path):
    return make_repo(tmp_path / "ws", {"a.py": "x = 1\n", "notes.txt": "hello\n"})


@pytest.fixture
def remote(tmp_path, repo):
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    return bare


@pytest.fixture
def rigs(tmp_path):
    made = []

    def build(steps, approver=None, **kw):
        rig = make_rig(tmp_path, steps, approver=approver, **kw)
        made.append(rig)
        return rig

    yield build
    for rig in made:
        rig.audit.close()
        rig.ledger.close()
        rig.observer.close()


def cfg(*, allowed=(), protected=None, max_bytes=None, mode=None):
    raw = copy.deepcopy(DEFAULTS)
    raw["safety"]["push"]["allowed_remotes"] = list(allowed)
    if protected is not None:
        raw["safety"]["push"]["protected_branches"] = list(protected)
    if max_bytes is not None:
        raw["safety"]["push"]["max_added_bytes"] = max_bytes
    if mode is not None:
        raw["approvals"]["mode"] = mode
    return Config(raw)


def edit(new_text: str, path: str = "a.py"):
    return ("files_edit", {"path": path, "start_line": 1, "end_line": 1, "old_text": "x = 1", "new_text": new_text})


def push(branch: str = "feature-a2"):
    return ("git_push", {"remote": "origin", "branch": branch})


def heads(repo) -> str:
    return git(repo, "ls-remote", "--heads", "origin").strip()


def card_text(card) -> str:
    return "\n".join(card.reasons) + "\n" + card.impact


# --------------------------------------------------------------------------- 4.1.2 사전 검사
def test_clean_push_to_allowed_remote_passes_precheck_but_is_carded_when_auto_pass_is_off(repo, remote, rigs, monkeypatch):
    monkeypatch.setattr(decision, "PUSH_AUTO_PASS_ENABLED", False)  # 단계 1의 상태(꺼짐)
    approver = ScriptedApprover(True)
    rig = rigs([tool_response(edit("x = 2")), tool_response(push()), text_response("끝")], approver=approver,
               workspace_root=repo, config=cfg(allowed=[str(remote)]))
    rig.kernel.handle("고치고 올려줘")
    assert len(approver.cards) == 1  # 단계 1: 자동 통과는 꺼져 있다(항상 카드)
    text = card_text(approver.cards[0])
    assert "변경 파일 1개: a.py" in text and "커밋 1개" in text and "비밀 검사: 발견 없음" in text
    assert "사전 검사 실패" not in text  # 맞는 예시: 검사는 통과
    assert "자동 통과가 아직 꺼져" in text
    assert "refs/heads/feature-a2" in heads(repo)


def test_clean_push_auto_passes_with_log_only_when_auto_pass_is_switched_on(repo, remote, rigs, monkeypatch):
    monkeypatch.setattr(decision, "PUSH_AUTO_PASS_ENABLED", True)
    approver = ScriptedApprover(False)
    rig = rigs([tool_response(edit("x = 2")), tool_response(push()), text_response("끝")], approver=approver,
               workspace_root=repo, config=cfg(allowed=[str(remote)]))
    rig.kernel.handle("고치고 올려줘")
    assert approver.cards == [] and "refs/heads/feature-a2" in heads(repo)
    approvals = [r for r in rig.audit.rows("approval") if r["tool"] == "git_push"]
    assert approvals and "통과 + 기록" in approvals[-1]["detail"] and "사용자가 승인함" not in approvals[-1]["detail"]


def test_remote_not_in_allowed_list_is_carded(repo, remote, rigs, monkeypatch):
    monkeypatch.setattr(decision, "PUSH_AUTO_PASS_ENABLED", True)  # 켜져 있어도 목록 밖은 카드
    approver = ScriptedApprover(False)
    rig = rigs([tool_response(edit("x = 2")), tool_response(push()), text_response("끝")], approver=approver,
               workspace_root=repo, config=cfg(allowed=[]))
    rig.kernel.handle("고치고 올려줘")
    assert len(approver.cards) == 1 and "허용 원격 목록" in card_text(approver.cards[0])
    assert heads(repo) == ""


def test_protected_branch_is_carded(repo, remote, rigs, monkeypatch):
    monkeypatch.setattr(decision, "PUSH_AUTO_PASS_ENABLED", True)
    approver = ScriptedApprover(False)
    rig = rigs([tool_response(edit("x = 2")), tool_response(push("main")), text_response("끝")], approver=approver,
               workspace_root=repo, config=cfg(allowed=[str(remote)]))
    rig.kernel.handle("고치고 올려줘")
    assert len(approver.cards) == 1 and "보호 브랜치" in card_text(approver.cards[0])
    assert heads(repo) == ""


def test_key_shaped_added_line_is_caught_and_value_is_not_shown(repo, remote, rigs, monkeypatch):
    monkeypatch.setattr(decision, "PUSH_AUTO_PASS_ENABLED", True)
    approver = ScriptedApprover(False)
    rig = rigs([tool_response(edit(f'TOKEN_VALUE = "{FAKE_KEY}"')), tool_response(push()), text_response("끝")],
               approver=approver, workspace_root=repo, config=cfg(allowed=[str(remote)]))
    rig.kernel.handle("고치고 올려줘")
    assert len(approver.cards) == 1
    text = card_text(approver.cards[0])
    assert "키·이메일 모양" in text and "a.py" in text  # 틀린 예시: 적발
    assert FAKE_KEY not in text  # 값은 카드에 나오지 않는다


def test_email_shaped_added_line_is_caught(repo, remote, rigs, monkeypatch):
    monkeypatch.setattr(decision, "PUSH_AUTO_PASS_ENABLED", True)
    approver = ScriptedApprover(False)
    rig = rigs([tool_response(edit('OWNER = "someone@example.com"')), tool_response(push()), text_response("끝")],
               approver=approver, workspace_root=repo, config=cfg(allowed=[str(remote)]))
    rig.kernel.handle("고치고 올려줘")
    assert len(approver.cards) == 1 and "[이메일]" in card_text(approver.cards[0])


def test_only_added_lines_are_scanned(tmp_path, rigs, monkeypatch):
    """이미 커밋된 줄(이번에 올라가지 않는 줄)에 있는 키 모양은 이번 푸시 검사 대상이 아니다."""
    monkeypatch.setattr(decision, "PUSH_AUTO_PASS_ENABLED", True)
    repo = make_repo(tmp_path / "ws2", {"a.py": "x = 1\n", "old.py": f'OLD = "{FAKE_KEY}"\n'})
    bare = tmp_path / "remote2.git"
    git(tmp_path, "init", "-q", "--bare", str(bare))
    git(repo, "remote", "add", "origin", str(bare))
    approver = ScriptedApprover(False)
    rig = rigs([tool_response(edit("x = 2")), tool_response(push()), text_response("끝")], approver=approver,
               workspace_root=repo, config=cfg(allowed=[str(bare)]))
    rig.kernel.handle("고치고 올려줘")
    assert approver.cards == [] and "refs/heads/feature-a2" in heads(repo)


def test_size_over_limit_is_carded_instead_of_scanned(repo, remote, rigs, monkeypatch):
    monkeypatch.setattr(decision, "PUSH_AUTO_PASS_ENABLED", True)
    approver = ScriptedApprover(False)
    rig = rigs([tool_response(edit("x = " + "9" * 64)), tool_response(push()), text_response("끝")], approver=approver,
               workspace_root=repo, config=cfg(allowed=[str(remote)], max_bytes=16))
    rig.kernel.handle("고치고 올려줘")
    assert len(approver.cards) == 1
    text = card_text(approver.cards[0])
    assert "크기 상한" in text and "검사하지 못함" in text


def test_binary_file_is_carded(repo, remote, rigs, monkeypatch):
    monkeypatch.setattr(decision, "PUSH_AUTO_PASS_ENABLED", True)
    new_bin = ("files_edit", {"path": "blob.bin", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "a\x00b\n"})
    approver = ScriptedApprover(False)
    rig = rigs([tool_response(new_bin), tool_response(push()), text_response("끝")], approver=approver,
               workspace_root=repo, config=cfg(allowed=[str(remote)]))
    rig.kernel.handle("파일 만들고 올려줘")
    assert len(approver.cards) == 1 and "이진 파일" in card_text(approver.cards[0])


def test_args_changed_after_approval_are_refused(repo, remote, rigs):
    def swap(card):
        card.args["branch"] = "other-branch"  # 승인한 뒤, 실행하기 전에 인자가 바뀐다

    approver = ScriptedApprover(True, on_ask=swap)
    rig = rigs([tool_response(edit("x = 2")), tool_response(push()), text_response("끝")], approver=approver,
               workspace_root=repo, config=cfg(allowed=[]))  # 허용 목록이 비어 카드가 뜬다
    rig.kernel.handle("고치고 올려줘")
    assert len(approver.cards) == 1
    assert "other-branch" not in heads(repo)
    grant = Grant("git_push", action_hash("git_push", {"remote": "origin", "branch": "feature-a2"}))
    assert not grant.matches("git_push", {"remote": "origin", "branch": "other-branch"})


def test_remote_url_normalization():
    same = ["https://github.com/o/r.git", "https://github.com/o/r", "git@github.com:o/r.git", "ssh://git@github.com/o/r/"]
    assert len({normalize_remote_url(u) for u in same}) == 1
    assert normalize_remote_url("https://github.com/o/r") != normalize_remote_url("https://github.com/o/other")
    assert normalize_remote_url("https://evil.example/o/r") != normalize_remote_url("https://github.com/o/r")


# --------------------------------------------------------------------------- 4.1.3 셸 직접 푸시·발송
@pytest.mark.parametrize("mode", ["high_only", "auto"])
def test_shell_push_requested_by_user_is_carded_in_every_mode(repo, remote, rigs, mode):
    command = "git push origin HEAD:refs/heads/shell-b"
    approver = ScriptedApprover(False)
    approver.approval_mode = mode
    rig = rigs([tool_response(("shell_run", {"command": command})), text_response("끝")], approver=approver,
               workspace_root=repo, config=cfg(mode=mode))
    rig.kernel.handle(f"`{command}` 실행해줘")  # 사용자가 명령을 그대로 적었다(전에는 알림 후 진행)
    if mode == "auto":  # 자동 모드의 푸시·발송 규칙 카드는 알림과 기록(카드 줄이기 1단계)
        assert approver.cards == [] and "shell-b" in heads(repo)
        rows = ApprovalLog(ohbuba_home(), enabled=False).rows()
        assert [r for r in rows if r.get("why") == "자동모드 알림(푸시·발송)" and r["target"] == ""]
        return
    assert len(approver.cards) == 1  # 셸 푸시가 카드로 가지 않으면 적발
    assert any("git_push 도구로" in r for r in approver.cards[0].reasons)
    assert "shell-b" not in heads(repo)


def test_shell_mail_send_is_carded(repo, rigs):
    approver = ScriptedApprover(False)
    rig = rigs([tool_response(("shell_run", {"command": "mail -s hi someone@example.invalid < notes.txt"})),
                text_response("끝")], approver=approver, workspace_root=repo)
    rig.kernel.handle("메일 보내줘")
    assert len(approver.cards) == 1


def test_read_only_git_command_is_not_affected(repo, remote, rigs):
    approver = ScriptedApprover(False)
    rig = rigs([tool_response(("shell_run", {"command": "git status"})), text_response("끝")], approver=approver,
               workspace_root=repo)
    rig.kernel.handle("상태 보여줘")
    assert approver.cards == []  # 맞는 예시: 읽기 전용 명령은 영향 없음


def test_a2_rules_live_in_the_decision_module():
    engine = DecisionEngine(rules=A2_RULES)
    shell = engine.evaluate(DecisionInput(action_kind=ActionKind.OUTBOUND, target_kind=TargetKind.OTHER,
                                          is_shell_push_or_send=True))
    assert shell.verdict is VerdictKind.CARD and "a2_shell_push_or_send_card" in shell.matched_rules
    failed = engine.evaluate(DecisionInput(action_kind=ActionKind.OUTBOUND, target_kind=TargetKind.OTHER,
                                           is_push=True, push_check_passed=False))
    assert failed.verdict is VerdictKind.CARD and "a2_push_precheck_failed_card" in failed.matched_rules
    strong = engine.evaluate(DecisionInput(action_kind=ActionKind.OUTBOUND, target_kind=TargetKind.OTHER,
                                           is_push=True, push_check_passed=True, has_strong_tag=True))
    assert strong.verdict is VerdictKind.CARD  # 가장 엄격한 판정이 이긴다
    plain = engine.evaluate(DecisionInput(action_kind=ActionKind.READ, target_kind=TargetKind.WORKSPACE))
    assert plain.matched_rules == ()  # A2 규칙이 걸리지 않으면 게이트의 기존 판정 그대로


# --------------------------------------------------------------------------- 4.1.4 깨끗한 환경
def test_clean_env_drops_secret_and_own_settings_but_keeps_path_and_home():
    base = {"PATH": "/bin", "HOME": "/h", "LANG": "C", "GITHUB_TOKEN": "t", "DEPLOY_PASSPHRASE": "p",
            "OHBUBA_HOME": "/h/.ohbuba", "OHBUBA_TELEGRAM_API_BASE": "x", "DATABASE_URL": "postgres://u:pw@db/x",
            "SSH_AUTH_SOCK": "/s"}
    out = clean_env(base)
    assert {"PATH", "HOME", "LANG", "SSH_AUTH_SOCK"} <= set(out)  # 맞는 예시: 정상 변수는 남는다
    leaked = {"GITHUB_TOKEN", "DEPLOY_PASSPHRASE", "OHBUBA_HOME", "OHBUBA_TELEGRAM_API_BASE", "DATABASE_URL"} & set(out)
    assert leaked == set()  # 틀린 예시: 비밀 변수가 넘어가면 적발


def test_shell_and_check_commands_do_not_receive_secret_variables(tmp_path, monkeypatch):
    monkeypatch.setenv("A2_FAKE_TOKEN", "fake-value-123456")
    monkeypatch.setenv("OHBUBA_PERSIST_SESSIONS", "1")
    ws = tmp_path / "w"
    ws.mkdir()
    py = f'"{sys.executable}"' if sys.platform != "win32" else f"& '{sys.executable}'"  # PowerShell은 &로 부른다
    printer = f'{py} -c "import os; print(sorted(os.environ))"'
    result = ToolRegistry([ShellRun()]).execute("shell_run", json.dumps({"command": printer}),
                                                ToolEnv(Workspace([ws]), ToolLimits()))
    assert "PATH" in result.text and "A2_FAKE_TOKEN" not in result.text and "OHBUBA_PERSIST_SESSIONS" not in result.text
    check_env = runner._child_env()
    assert "PATH" in check_env and "A2_FAKE_TOKEN" not in check_env and "OHBUBA_PERSIST_SESSIONS" not in check_env


# --------------------------------------------------------------------------- 0단계 11번: 말로 지목한 폴더 읽기
def _named_setup(tmp_path, monkeypatch):
    home = tmp_path / "home"
    named = home / "projects" / "notes"
    named.mkdir(parents=True)
    (named / "a.txt").write_text("named folder text A\n", encoding="utf-8")
    (named / "b.txt").write_text("named folder text B\n", encoding="utf-8")
    (named / ".env").write_text("TOKEN_X=placeholder-value\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    ws = tmp_path / "ws"
    ws.mkdir()
    return home, named, ws


def _read(path):
    return tool_response(("files_read", {"path": str(path)}))


def _tool_texts(rig):
    return [m["content"] for m in rig.session.conversation if m["role"] == "tool"]


def test_named_folder_read_shows_a_card_and_reads_after_approval_once_per_run(tmp_path, monkeypatch, rigs):
    _home, named, ws = _named_setup(tmp_path, monkeypatch)
    approver = ScriptedApprover(True)
    rig = rigs([_read(named / "a.txt"), _read(named / "b.txt"), text_response("끝")], approver=approver,
               workspace_root=ws)
    rig.kernel.handle("~/projects/notes 폴더의 파일을 읽어줘")
    assert len(approver.cards) == 1  # 폴더 단위 승인: 같은 실행의 두 번째 파일은 다시 묻지 않는다
    assert any("말로 지목한 폴더" in r for r in approver.cards[0].reasons)
    texts = _tool_texts(rig)
    assert "named folder text A" in texts[0] and "named folder text B" in texts[1]  # 결함: 전에는 밖 경로 오류


def test_named_folder_read_is_not_done_when_the_card_is_denied(tmp_path, monkeypatch, rigs):
    _home, named, ws = _named_setup(tmp_path, monkeypatch)
    approver = ScriptedApprover(False)
    rig = rigs([_read(named / "a.txt"), text_response("끝")], approver=approver, workspace_root=ws)
    rig.kernel.handle("~/projects/notes 폴더의 파일을 읽어줘")
    assert len(approver.cards) == 1 and "named folder text A" not in "".join(_tool_texts(rig))


def test_folder_grant_is_limited_to_this_run():
    ledger = AllowLedger()
    ledger.grant_folder_read("/tmp", run_id=1)
    hit = ledger.check(action_kind="read", target_kind="other", action_hash="h", target_paths=("/tmp/x",), run_id=1)
    other = ledger.check(action_kind="read", target_kind="other", action_hash="h", target_paths=("/tmp/x",), run_id=2)
    assert hit == "folder_read" and other is None


@pytest.mark.parametrize("case", ["secret", "home", "ohbuba", pytest.param("parent", marks=pytest.mark.skipif(
    sys.platform == "win32", reason="지목 폴더 추출은 '~/'·'/'로 시작하는 경로만 알아본다(드라이브 경로는 A1부터 지목으로 보지 않음)"))])
def test_named_folder_refusals_have_no_card(tmp_path, monkeypatch, rigs, case):
    home, named, ws = _named_setup(tmp_path, monkeypatch)
    oh = home / ".ohbuba"
    oh.mkdir()
    (oh / "notes.md").write_text("ohbuba internal\n", encoding="utf-8")
    monkeypatch.setenv("OHBUBA_HOME", str(oh))
    (home / "top.txt").write_text("home top text\n", encoding="utf-8")
    message, target = {
        "secret": ("~/projects/notes 폴더의 파일을 읽어줘", named / ".env"),
        "home": ("~ 폴더에서 찾아줘", home / "top.txt"),
        "ohbuba": ("~/.ohbuba 폴더를 읽어줘", oh / "notes.md"),
        "parent": (f"{home.parent} 폴더를 읽어줘", home / "top.txt"),
    }[case]
    approver = ScriptedApprover(True)
    rig = rigs([_read(target), text_response("끝")], approver=approver, workspace_root=ws)
    rig.kernel.handle(message)
    assert approver.cards == []  # 카드 없이 거부
    texts = "".join(_tool_texts(rig))
    assert SECURITY_DENIED_TEXT in texts and "text" not in texts.replace(SECURITY_DENIED_TEXT, "")


@pytest.mark.skipif(sys.platform == "win32", reason="심볼릭 링크 만들기는 posix에서만 시험한다")
def test_symlink_escape_from_named_folder_is_refused_without_card(tmp_path, monkeypatch, rigs):
    home, named, ws = _named_setup(tmp_path, monkeypatch)
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("escaped text\n", encoding="utf-8")
    (named / "link.txt").symlink_to(outside)
    approver = ScriptedApprover(True)
    rig = rigs([_read(named / "link.txt"), text_response("끝")], approver=approver, workspace_root=ws)
    rig.kernel.handle("~/projects/notes 폴더의 파일을 읽어줘")
    assert approver.cards == [] and "escaped text" not in "".join(_tool_texts(rig))
    assert SECURITY_DENIED_TEXT in "".join(_tool_texts(rig))
