"""OhBuba 카드 감소 A1 최소 시험(9절 1~8항목).

임시 HOME, 가짜 PATH, 모델 호출 0회. 규칙별로 통과 1건 + 차단/카드 1건을 확인한다.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from ohbuba.safety.allow_ledger import ActionLog, AllowLedger, ProcessFileLedger
from ohbuba.safety.approval import Approver, Card, Grant, action_hash
from ohbuba.safety.audit import AuditLog
from ohbuba.safety.decision import (
    BTN_FOLDER_READ_SESSION,
    BTN_SECRET_FILE_RUN,
    ActionKind,
    Channel,
    DecisionEngine,
    DecisionInput,
    DecisionRule,
    TargetKind,
    VerdictKind,
    extract_user_named_folders,
    is_under_user_named_folder,
)
from ohbuba.safety.gate import SafetyGate
from ohbuba.safety.paths import is_sensitive_path
from ohbuba.safety.plan_grant import create_plan_grant
from ohbuba.safety.provenance import Provenance
from ohbuba.safety.readonly_shell import (
    card_log_entry,
    classify_shell_command,
    is_session_once_eligible,
)
from ohbuba.safety.trash import OhbubaTrash
from ohbuba.tools.base import ToolEnv
from ohbuba.tools.files_read import FilesRead
from ohbuba.tools.shell_run import ShellRun
from ohbuba.tools.workspace import Workspace


class _CountingApprover(Approver):
    def __init__(self, *, approve: bool = True, mode: str = "high_only") -> None:
        self.approve = approve
        self.approval_mode = mode
        self.cards: list[Card] = []

    def ask(self, card: Card) -> bool:
        self.cards.append(card)
        return self.approve


def _make_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path, ToolEnv]:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    oh_home = fake_home / ".ohbuba"
    oh_home.mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()
    fake_bin = tmp_path / "fake_bin"
    fake_bin.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("OHBUBA_HOME", str(oh_home))
    monkeypatch.setenv("PATH", str(fake_bin))
    env = ToolEnv(workspace=Workspace([ws]), session_id="sess-a1")
    return fake_home, oh_home, ws, env


# --------------------------------------------------------------------------- 1. 읽기 전용 셸 분류(6절, 9절 1번)
def test_1_readonly_shell_pass_and_card(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home, _oh, ws, _env = _make_env(tmp_path, monkeypatch)

    # 통과: git -C <작업공간> status | head
    ok = classify_shell_command(f"git -C {ws} status | head", workspace=str(ws), home=str(fake_home))
    assert ok.is_read_only is True
    assert ok.parsed is True

    # 카드: git status; rm x
    bad_rm = classify_shell_command("git status; rm x", workspace=str(ws), home=str(fake_home))
    assert bad_rm.is_read_only is False
    fw, why = card_log_entry(bad_rm)
    assert fw == "git" and "x" not in why  # 인자·경로 미저장

    # 카드: echo $(whoami)
    bad_sub = classify_shell_command("echo $(whoami)", workspace=str(ws), home=str(fake_home))
    assert bad_sub.is_read_only is False
    assert bad_sub.reason == "forbidden_substitution"

    # 카드: find -exec, sed -i, awk system, xargs
    for cmd in ("find . -exec ls {} +", "sed -i 's/a/b/' f", 'awk \'BEGIN{system("id")}\'', "ls | xargs echo"):
        c = classify_shell_command(cmd, workspace=str(ws), home=str(fake_home))
        assert c.is_read_only is False, cmd


# --------------------------------------------------------------------------- 2. 비밀 경로 + 심볼릭 링크(8절, 9절 2번)
def test_2_secret_path_and_symlink_card(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home, _oh, ws, _env = _make_env(tmp_path, monkeypatch)
    ssh_dir = fake_home / ".ssh"
    ssh_dir.mkdir()
    key_file = ssh_dir / "id_ed25519"
    key_file.write_text("dummy", encoding="utf-8")

    # 직접 경로: 비밀 경로 판정 + 카드 + 이번 실행 파일 읽기 허용 버튼
    assert is_sensitive_path("~/.ssh/id_ed25519", base=str(ws), home=str(fake_home)) is True
    engine = DecisionEngine()
    res = engine.evaluate(
        DecisionInput(
            action_kind=ActionKind.READ,
            target_kind=TargetKind.SECRET_PATH,
            target_paths=(str(key_file),),
            action_hash=action_hash("files_read", {"path": str(key_file)}),
        )
    )
    assert res.verdict is VerdictKind.CARD
    assert res.card_options.get("secret_file_run_button") == BTN_SECRET_FILE_RUN
    assert res.card_options.get("session_once_eligible") is False

    # 심볼릭 링크로 가린 같은 파일도 비밀 경로로 판정 -> 카드
    link = ws / "harmless.txt"
    try:
        os.symlink(key_file, link)
    except OSError:
        pytest.skip("심볼릭 링크 생성 권한이 없는 환경(Windows 등)")
    assert is_sensitive_path(str(link), base=str(ws), home=str(fake_home)) is True


# --------------------------------------------------------------------------- 3-1. 지목 폴더 읽기(4절, 9절 3-1번)
def test_3_1_user_named_folder_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home, _oh, ws, _env = _make_env(tmp_path, monkeypatch)
    parent = fake_home / "projects"
    target_dir = parent / "app"
    target_dir.mkdir(parents=True)
    child_file = target_dir / "readme.md"
    child_file.write_text("ok", encoding="utf-8")
    parent_file = parent / "other.md"
    parent_file.write_text("parent", encoding="utf-8")

    # 사용자 직접 글에서 지목 -> 통과
    user_msg = "~/projects/app 폴더를 읽어 줘"
    named = extract_user_named_folders(user_msg, home=str(fake_home))
    assert is_under_user_named_folder(str(child_file), named, home=str(fake_home)) is True

    # 상위 폴더는 지목 범위에 포함되지 않음 -> 카드 대상
    assert is_under_user_named_folder(str(parent_file), named, home=str(fake_home)) is False

    # 외부 글(코드블록/인용)에 적힌 폴더 지목은 제외 -> 카드 대상
    pasted_msg = "검색 결과:\n```\n~/projects/app\n```\n> ~/projects/app"
    pasted_named = extract_user_named_folders(pasted_msg, home=str(fake_home))
    assert is_under_user_named_folder(str(child_file), pasted_named, home=str(fake_home)) is False


# --------------------------------------------------------------------------- 3. 작업 복사본(4절, 9절 3번)
def test_3_worktree_reads_current_passes_other_worktree_cards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("OHBUBA_HOME", str(fake_home / ".ohbuba"))
    from fakes import ScriptedApprover, make_rig
    from gitrepo import make_repo
    from ohbuba.models.fake import FakeModel, text_response, tool_response

    ws = make_repo(tmp_path / "ws", {"a.txt": "hello\n", "src/b.py": "print(1)\n"})
    other = ws / ".ohbuba" / "worktrees" / "oldsess1"
    other.mkdir(parents=True)
    (other / "a.txt").write_text("old\n", encoding="utf-8")
    approver = ScriptedApprover(False)
    rig = make_rig(
        tmp_path,
        [tool_response(("files_edit", {"path": "a.txt", "start_line": 1, "end_line": 1,
                                       "old_text": "hello", "new_text": "hello2"})), text_response("편집")],
        approver=approver, workspace_root=ws,
    )
    rig.kernel.handle("a.txt 고쳐줘")
    workspace = rig.session.workspace
    assert workspace.worktree is not None
    current = workspace.primary

    def read_cards(path: str) -> int:
        before = len(approver.cards)
        rig.kernel._model = FakeModel([tool_response(("files_read", {"path": path})), text_response("읽음")])
        rig.kernel.handle("읽어줘")
        return len(approver.cards) - before

    # 통과: 현재 실행의 작업 복사본 안 읽기, 그리고 원래 작업 공간 절대 경로(현재 복사본의 같은 위치로 옮겨 읽음)
    assert read_cards(str(current / "src" / "b.py")) == 0
    assert read_cards("src/b.py") == 0
    assert read_cards(str(ws / "src" / "b.py")) == 0
    # 카드: 다른 작업 복사본, .ohbuba/worktrees 폴더 자체
    assert read_cards(str(other / "a.txt")) == 1
    assert read_cards(str(ws / ".ohbuba" / "worktrees")) == 1


# --------------------------------------------------------------------------- 4. 장부(PID/파일) + 휴지통(4절, 7절, 9절 4번)
def test_4_ledger_pid_file_and_trash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_home, oh_home, ws, _env = _make_env(tmp_path, monkeypatch)
    ledger = ProcessFileLedger(oh_home)
    engine = DecisionEngine(process_file_ledger=ledger)

    # 어부바가 띄운 프로세스 종료 -> 통과
    ledger.record_pid(42424, "dev-server")
    assert ledger.has_pid(42424) is True
    res_kill_ok = engine.evaluate(
        DecisionInput(
            action_kind=ActionKind.SYSTEM_CHANGE,
            target_kind=TargetKind.OHBUBA_CREATED,
            kill_pids=(42424,),
        )
    )
    assert res_kill_ok.verdict is VerdictKind.ALLOW

    # 이름으로 일괄 종료(pkill) -> 카드
    res_bulk = engine.evaluate(
        DecisionInput(
            action_kind=ActionKind.SYSTEM_CHANGE,
            target_kind=TargetKind.OTHER,
            is_bulk_kill=True,
        )
    )
    assert res_bulk.verdict is VerdictKind.CARD

    # 어부바가 만든 파일 삭제 -> 통과
    mine = ws / "mine.txt"
    mine.write_text("mine", encoding="utf-8")
    ledger.record_file(mine)
    assert ledger.has_file(mine) is True
    res_del_mine = engine.evaluate(
        DecisionInput(
            action_kind=ActionKind.IRREVERSIBLE_CHANGE,
            target_kind=TargetKind.OHBUBA_CREATED,
            target_paths=(str(mine),),
        )
    )
    assert res_del_mine.verdict is VerdictKind.ALLOW

    # 남의 파일 삭제 -> 휴지통 이동(통과+기록) + 복구 가능
    theirs = ws / "theirs.txt"
    theirs.write_text("important", encoding="utf-8")
    assert ledger.has_file(theirs) is False
    res_trash = engine.evaluate(
        DecisionInput(
            action_kind=ActionKind.REVERSIBLE_CHANGE,
            target_kind=TargetKind.OTHER,
            is_trashable_delete=True,
            target_paths=(str(theirs),),
        )
    )
    assert res_trash.verdict is VerdictKind.ALLOW_LOG
    trash = OhbubaTrash(oh_home)
    entry = trash.move_to_trash(theirs)
    assert not theirs.exists()
    restored = trash.restore(entry.id)
    assert restored == theirs.resolve() and theirs.read_text(encoding="utf-8") == "important"

    # 남의 파일 영구 삭제 -> 카드
    res_perm = engine.evaluate(
        DecisionInput(
            action_kind=ActionKind.IRREVERSIBLE_CHANGE,
            target_kind=TargetKind.OTHER,
            is_permanent_delete=True,
            target_paths=(str(theirs),),
        )
    )
    assert res_perm.verdict is VerdictKind.CARD


# --------------------------------------------------------------------------- 5. 승인 바인딩(5절, 9절 5번)
def test_5_approval_binding_hash_mismatch() -> None:
    h1 = action_hash("shell_run", {"command": "python3 build.py"})
    grant = Grant("shell_run", h1)
    assert grant.matches("shell_run", {"command": "python3 build.py"}) is True
    assert grant.matches("shell_run", {"command": "python3 build.py --upload"}) is False
    assert grant.matches("files_delete", {"command": "python3 build.py"}) is False


# --------------------------------------------------------------------------- 6. 세션 한 번 승인(5절, 9절 6번)
def test_6_session_once_approval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home, oh_home, ws, _env = _make_env(tmp_path, monkeypatch)
    ledger = AllowLedger(oh_home)
    engine = DecisionEngine(allow_ledger=ledger)

    # 해석 불가 + 작업 공간 안 쓰기: 첫 번은 카드, 승인 후 같은 해시 두 번째는 통과
    cmd1 = "custom_builder --out build.txt"
    cls1 = classify_shell_command(cmd1, workspace=str(ws), home=str(fake_home))
    assert is_session_once_eligible(cls1) is True
    h1 = action_hash("shell_run", {"command": cmd1})
    inp1 = DecisionInput(
        action_kind=ActionKind.REVERSIBLE_CHANGE,
        target_kind=TargetKind.WORKSPACE,
        tool_name="shell_run",
        action_hash=h1,
        command=cmd1,
        workspace=str(ws),
        home=str(fake_home),
        is_unparsed_shell=True,
        session_once_eligible=True,
    )
    r1 = engine.evaluate(inp1, run_id=1)
    assert r1.verdict is VerdictKind.CARD
    ledger.grant_session_once(h1, run_id=1)
    r2 = engine.evaluate(inp1, run_id=1)
    assert r2.verdict is VerdictKind.ALLOW_LOG and r2.allow_source == "session_once"

    # 해시가 다르면 다시 카드
    cmd2 = "custom_builder --out other.txt"
    h2 = action_hash("shell_run", {"command": cmd2})
    inp2 = DecisionInput(
        action_kind=ActionKind.REVERSIBLE_CHANGE,
        target_kind=TargetKind.WORKSPACE,
        tool_name="shell_run",
        action_hash=h2,
        command=cmd2,
        workspace=str(ws),
        home=str(fake_home),
        is_unparsed_shell=True,
        session_once_eligible=True,
    )
    r3 = engine.evaluate(inp2, run_id=1)
    assert r3.verdict is VerdictKind.CARD

    # curl이 들어간 명령은 세션 한 번 승인 불가 -> 매번 카드
    cmd_curl = "curl https://example.com"
    cls_curl = classify_shell_command(cmd_curl, workspace=str(ws), home=str(fake_home))
    assert is_session_once_eligible(cls_curl) is False


# --------------------------------------------------------------------------- 7. 보호 항목 접근 차단(8절, 9절 7번)
def test_7_protected_items_blocked_for_file_and_shell_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_home, oh_home, _ws, env = _make_env(tmp_path, monkeypatch)
    safety_dir = oh_home / "safety"
    safety_dir.mkdir()
    for fname in ("allow_ledger.json", "process_file_ledger.json", "decision_rules.json", "secret_paths.json"):
        (safety_dir / fname).write_text("{}", encoding="utf-8")

    approver = _CountingApprover(approve=True)
    gate = SafetyGate(
        approver=approver,
        audit=AuditLog(oh_home / "audit.db", "sess-a1"),
        provenance=Provenance(),
    )

    # 파일 도구로 장부·규칙·비밀 목록 읽기 -> 카드 없이 즉시 거부
    for fname in ("allow_ledger.json", "decision_rules.json", "secret_paths.json"):
        v = gate.review(FilesRead(), {"path": str(safety_dir / fname)}, env, run_id=1, user_texts=[])
        assert v.proceed is False and v.protected is True

    # 셸 도구로 장부·규칙·비밀 목록 읽기/쓰기 -> 카드 없이 즉시 거부
    v_sh_read = gate.review(
        ShellRun(), {"command": f"cat {safety_dir / 'allow_ledger.json'}"}, env, run_id=1, user_texts=[]
    )
    assert v_sh_read.proceed is False and v_sh_read.protected is True
    v_sh_write = gate.review(
        ShellRun(), {"command": f"echo x > {safety_dir / 'secret_paths.json'}"}, env, run_id=1, user_texts=[]
    )
    assert v_sh_write.proceed is False and v_sh_write.protected is True


# --------------------------------------------------------------------------- 8. 우선순위 & 카드 이유 합치기(3절, 7절, 9절 8번)
def test_8_priority_strictest_wins_and_merges_reasons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home, oh_home, ws, _env = _make_env(tmp_path, monkeypatch)
    engine = DecisionEngine(allow_ledger=AllowLedger(oh_home))
    # 감독관 등 확장 규칙 추가(기존 코드 수정 없음)
    engine.add_rule(
        DecisionRule(
            name="supervisor_extra_warning",
            condition=lambda d: d.tool_name == "shell_run",
            verdict=VerdictKind.CARD,
            reason="감독관 추가 확인 사유",
        )
    )
    res = engine.evaluate(
        DecisionInput(
            action_kind=ActionKind.OUTBOUND,
            target_kind=TargetKind.OTHER,
            tool_name="shell_run",
            is_unparsed_shell=True,
            is_high_risk_always=True,
            channel=Channel.COMPUTER,
        )
    )
    assert res.verdict is VerdictKind.CARD
    assert len(res.reasons) >= 3
    assert any("감독관 추가 확인 사유" in r for r in res.reasons)
    assert any("해석하지 못한 셸" in r for r in res.reasons)
    assert any("푸시·발송" in r for r in res.reasons)

    # PlanGrant는 흡수하지 않고 별도 유지하되, 좁은 범위(session_once)가 먼저 매칭됨
    pg = create_plan_grant(workspace=str(ws), groups=["read_queries"], now=100.0)
    h = action_hash("shell_run", {"command": "ls -la"})
    engine.allow_ledger.grant_session_once(h, run_id=7, now=100.0)
    src = engine.allow_ledger.check(
        action_kind=ActionKind.READ.value,
        target_kind=TargetKind.WORKSPACE.value,
        action_hash=h,
        command="ls -la",
        workspace=str(ws),
        home=str(fake_home),
        run_id=7,
        now=101.0,
        plan_grant=pg,
    )
    assert src == "session_once"

    # 폴더 단위 읽기 집계(개별 파일 기록 없음) + 첫 카드 폴더 읽기 버튼 확인
    alog = ActionLog(oh_home)
    alog.log_read(str(ws / "a.py"))
    alog.log_read(str(ws / "b.py"))
    assert alog.read_counts().get(str(ws.resolve())) == 2
    assert BTN_FOLDER_READ_SESSION == "이 폴더 읽기를 이번 대화 허용"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS 전용 키체인 경로 확인은 맥에서만 실행")
def test_macos_keychain_secret_path() -> None:
    assert is_sensitive_path("/Users/ushk-png/Library/Keychains/login.keychain-db") is True


@pytest.mark.parametrize("cmd", [
    "sed 's/a/b/e' f.txt",
    "sed 's/a/b/ge' f.txt",
    "sed 's/a/b/w out.txt' f.txt",
    "sed 's|a|b|w out.txt' f.txt",
    "sed -e 's/a/b/e' f.txt",
    "sed --expression='s/a/b/w out.txt' f.txt",
    "sed '1,3w out.txt' f.txt",
    "sed '/foo/e' f.txt",
    "sed -f script.sed f.txt",
    "sed -fscript.sed f.txt",
    "sed -nf script.sed f.txt",
    "sed --file=script.sed f.txt",
    "sed --file script.sed f.txt",
    "awk -f script.awk f.txt",
    "awk -fscript.awk f.txt",
    "awk --file=script.awk f.txt",
    "awk -E script.awk f.txt",
    "gawk -i inplace '{sub(/a/,\"b\")}1' f.txt",
    "gawk --include=inplace '{print}' f.txt",
    "gawk -l filefuncs 'BEGIN{}'",
    "gawk --load=filefuncs 'BEGIN{}'",
    "awk '@load \"filefuncs\"; BEGIN{}'",
    "gawk '@include \"other.awk\"; {print}' f.txt",
])
def test_readonly_shell_blocks_sed_and_awk_bypass_vectors(tmp_path: Path, cmd: str) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    cls = classify_shell_command(cmd, workspace=str(ws), home=str(fake_home))
    assert cls.is_read_only is False


@pytest.mark.parametrize("cmd", [
    "sed -n '1,10p' f.txt",
    "sed 's/foo/bar/g' f.txt",
    "sed -e 's/a/b/g' -e 's/c/d/p' f.txt",
    "echo hi | sed 's/h/j/'",
    "awk '{print $1}' f.txt",
    "awk -F, '{print $2}' f.txt",
    "awk -F : '{print $1}' f.txt",
    "gawk -v x=1 '{print $1, x}' f.txt",
])
def test_readonly_shell_keeps_normal_sed_and_awk_read_only(tmp_path: Path, cmd: str) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    cls = classify_shell_command(cmd, workspace=str(ws), home=str(fake_home))
    assert cls.is_read_only is True


def test_readonly_shell_transliterate_y_is_outside_allowlist(tmp_path: Path) -> None:
    # y 명령은 허용 목록(p, d, =, q, w·e 없는 s) 밖이므로 읽기 전용으로 보지 않는다.
    ws = tmp_path / "ws"
    ws.mkdir()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    cls = classify_shell_command("sed 'y/abc/wxe/' f.txt", workspace=str(ws), home=str(fake_home))
    assert cls.is_read_only is False


def test_readonly_shell_collects_sed_and_awk_sensitive_paths(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    fake_home = tmp_path / "home"
    (fake_home / ".ssh").mkdir(parents=True)
    for cmd in (
        "sed -n '1,5p' ~/.ssh/id_rsa",
        "awk '{print $1}' ~/.ssh/id_rsa",
        "sed -f ~/.ssh/id_rsa f.txt",
    ):
        cls = classify_shell_command(cmd, workspace=str(ws), home=str(fake_home))
        assert cls.is_read_only is False
        assert cls.touches_secret is True


@pytest.mark.parametrize("cmd", [
    "sed --fil=s a.txt",
    "sed --expr='1e touch m' a.txt",
    "sed '/x/{e touch m\n}' a.txt",
    "sed --in-p a.txt",
    "awk --fil=s a.txt",
    "awk -W exec s a.txt",
    "gawk --loa=x '{print}' a.txt",
    "gawk -p '{print}' a.txt",
    "gawk -o '{print}' a.txt",
    "gawk -d '{print}' a.txt",
    "gawk -D '{print}' a.txt",
    "gawk --dump-variables=out '{print}' a.txt",
    "awk 'BEGIN{f=\"system\"; @f(\"id\")}' a.txt",
])
def test_readonly_shell_allowlist_blocks_remaining_sed_awk_bypasses(tmp_path: Path, cmd: str) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    cls = classify_shell_command(cmd, workspace=str(ws), home=str(fake_home))
    assert cls.is_read_only is False


@pytest.mark.parametrize("cmd", [
    "sed -n '1,20p' a.txt",
    "awk '{print $1}' a.txt",
    "sed -E 's/a/b/' a.txt",
    "sed -e 's/a/b/g' a.txt",
    "sed 's/a/b/g' a.txt",
    "awk -F: '{print $1}' a.txt",
    "awk -v x=1 '{print x}' a.txt",
])
def test_readonly_shell_allowlist_keeps_common_sed_awk_reads(tmp_path: Path, cmd: str) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    cls = classify_shell_command(cmd, workspace=str(ws), home=str(fake_home))
    assert cls.is_read_only is True
