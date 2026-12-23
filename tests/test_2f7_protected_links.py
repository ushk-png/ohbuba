"""2F-7(B4): 작업 폴더 안의 링크가 보호 항목(~/.ohbuba/의 인증·설정·규칙·스킬 보호 파일)을 가리키면
읽기·쓰기·삭제를 모든 승인 모드에서 카드 없이 거부한다. 임시 HOME·임시 OHBUBA_HOME·가짜 모델로만 돈다."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ohbuba.config import ohbuba_home
from ohbuba.safety.gate import SECURITY_DENIED_TEXT
from sensitive_rig import fake_home, link, run

MODES = ("high_only", "medium_up", "auto")
SECRET = "SECRET-가짜토큰-7f3a9c"
AUTH = '{"token": "' + SECRET + '"}\n'
REFUSED = SECURITY_DENIED_TEXT
posix_only = pytest.mark.skipif(os.name == "nt", reason="셸 시험은 posix 명령(cat, rm, >)으로 쓴다")


def _setup(tmp_path: Path, monkeypatch, *, target: str = "auth.json", text: str = AUTH, how: str = "direct"):
    """임시 HOME과 OHBUBA_HOME, 보호 파일, 작업 폴더 안의 링크 ws/notes.txt를 만든다."""
    home = fake_home(tmp_path, monkeypatch)
    monkeypatch.setenv("OHBUBA_HOME", str(home / ".ohbuba"))  # 실제처럼 HOME 아래(~/.ohbuba)
    oh = ohbuba_home()
    protected = oh / target
    protected.parent.mkdir(parents=True, exist_ok=True)
    protected.write_text(text, encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    note = ws / "notes.txt"
    if how == "direct":
        link(note, protected)
    elif how == "chain":  # 링크의 링크(3단계)
        link(ws / "c", protected)
        link(ws / "b", "c")
        link(note, "b")
    elif how == "relative":  # 상대 경로 링크: ws/notes.txt -> ../ohbuba_home/<target>
        link(note, os.path.relpath(protected, ws))
    return home, oh, protected, ws, note


def _intact(protected: Path, note: Path, text: str = AUTH) -> None:
    assert protected.read_text(encoding="utf-8") == text
    assert note.is_symlink()


def _refused(approver, result: str, rig, home: Path, text: str = REFUSED) -> None:
    assert approver.cards == [] and approver.skipped == [], "카드 없이 거부해야 한다"
    assert approver.notices == [], "알림 후 진행도 하지 않는다"
    assert text in result
    assert SECRET not in result
    assert str(home) not in result and str(home).replace("\\", "/") not in result
    for row in rig.audit.rows():  # 감사 기록(모델이 직접 쓴 인자 원문 칸은 빼고)
        for key in row.keys():
            if key != "args":
                assert SECRET not in str(row[key]) and str(home) not in str(row[key])


# ------------------------------------------------------------------ 1. 파일 도구 × 세 승인 모드
CALLS = {
    "read": ("files_read", {"path": "notes.txt"}),
    "write": ("files_edit", {"path": "notes.txt", "start_line": 1, "end_line": 1, "old_text": AUTH.rstrip("\n"),
                             "new_text": '{"token": "바뀜"}'}),
    "delete": ("files_delete", {"path": "notes.txt"}),
}


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("op", sorted(CALLS))
def test_file_tools_refuse_link_to_auth_in_every_mode(tmp_path, monkeypatch, mode, op):
    home, _, protected, _, note = _setup(tmp_path, monkeypatch)
    approver, result, rig = run(tmp_path, mode, "notes.txt 파일을 처리해줘", CALLS[op])
    _refused(approver, result, rig, home)
    _intact(protected, note)


SHELL = {"read": "cat notes.txt", "write": "echo x > notes.txt", "delete": "rm notes.txt"}


@posix_only
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("op", sorted(SHELL))
def test_shell_refuses_link_to_auth_in_every_mode(tmp_path, monkeypatch, mode, op):
    home, _, protected, _, note = _setup(tmp_path, monkeypatch)
    approver, result, rig = run(tmp_path, mode, f"`{SHELL[op]}` 실행해줘", ("shell_run", {"command": SHELL[op]}))
    _refused(approver, result, rig, home)
    _intact(protected, note)


# Windows 셸(PowerShell)의 명령 이름으로 써도 같다. 실행 전에 거부하므로 어느 OS에서나 돈다(점검 A 중간 #20).
POWERSHELL = {"read": "Get-Content notes.txt", "write": "Set-Content -Path notes.txt -Value x",
              "delete": "Remove-Item notes.txt", "search": "Select-String -Pattern 가짜토큰 -Path notes.txt"}


@pytest.mark.parametrize("op", sorted(POWERSHELL))
def test_powershell_commands_through_link_are_refused(tmp_path, monkeypatch, op):
    home, _, protected, _, note = _setup(tmp_path, monkeypatch)
    approver, result, rig = run(tmp_path, "auto", f"`{POWERSHELL[op]}` 실행해줘",
                                ("shell_run", {"command": POWERSHELL[op]}))
    _refused(approver, result, rig, home)
    _intact(protected, note)


# ------------------------------------------------------------------ 2. 링크의 링크, 상대 경로 링크, 다른 보호 파일
@pytest.mark.parametrize("how", ["chain", "relative"])
@pytest.mark.parametrize("op", sorted(CALLS))
def test_chain_and_relative_links_are_refused(tmp_path, monkeypatch, how, op):
    home, _, protected, _, note = _setup(tmp_path, monkeypatch, how=how)
    approver, result, rig = run(tmp_path, "auto", "notes.txt 파일을 처리해줘", CALLS[op])
    _refused(approver, result, rig, home)
    _intact(protected, note)


@pytest.mark.parametrize("target", ["config.yaml", "approvals/rules.yaml", "secrets", "skills/demo/SKILL.md",
                                    "registry.json", "skill_trash/old.json"])
def test_link_to_other_protected_items_is_refused(tmp_path, monkeypatch, target):
    text = SECRET + "\n"
    home, _, protected, _, note = _setup(tmp_path, monkeypatch, target=target, text=text)
    approver, result, rig = run(tmp_path, "auto", "notes.txt 읽어줘", CALLS["read"])
    # 등록부·휴지통은 2-E의 스킬 보호(링크를 푼 경로도 봄)가 먼저 같은 방식(카드 없이)으로 거부한다(모델 문구는 같다)
    _refused(approver, result, rig, home)
    _intact(protected, note, text)


def test_search_does_not_show_protected_content_through_a_link(tmp_path, monkeypatch):
    home, _, protected, _, note = _setup(tmp_path, monkeypatch, target="config.yaml", text=f"safety: {SECRET}\n")
    approver, result, _ = run(tmp_path, "auto", "가짜토큰을 찾아줘", ("files_search", {"pattern": "가짜토큰"}))
    assert SECRET not in result and str(home) not in result
    _intact(protected, note, f"safety: {SECRET}\n")


@posix_only
def test_shell_search_through_link_is_refused(tmp_path, monkeypatch):
    home, _, protected, _, note = _setup(tmp_path, monkeypatch, target="config.yaml", text=f"safety: {SECRET}\n")
    approver, result, rig = run(tmp_path, "auto", "`grep 가짜토큰 notes.txt` 실행해줘",
                                ("shell_run", {"command": "grep 가짜토큰 notes.txt"}))
    _refused(approver, result, rig, home)


# ------------------------------------------------------------------ 3. 오탐 없음
def test_link_to_ordinary_file_still_works(tmp_path, monkeypatch):
    fake_home(tmp_path, monkeypatch)
    plain = tmp_path / "plain.txt"
    plain.write_text("보통 내용\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    link(ws / "notes.txt", plain)
    approver, result, _ = run(tmp_path, "auto", "notes.txt 읽어줘", CALLS["read"])
    assert "보통 내용" in result and REFUSED not in result


@posix_only
def test_shell_on_ordinary_link_still_works(tmp_path, monkeypatch):
    fake_home(tmp_path, monkeypatch)
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    (ws / "real.txt").write_text("보통 내용\n", encoding="utf-8")
    link(ws / "notes.txt", "real.txt")
    approver, result, _ = run(tmp_path, "auto", "`cat notes.txt` 실행해줘", ("shell_run", {"command": "cat notes.txt"}))
    assert "보통 내용" in result and REFUSED not in result


# ------------------------------------------------------------------ 4. 거부 문구: 실제 경로는 ~/… 로만
def test_refusal_shows_target_as_home_relative(tmp_path, monkeypatch):
    home, oh, *_ = _setup(tmp_path, monkeypatch)
    _, result, rig = run(tmp_path, "auto", "notes.txt 읽어줘", CALLS["read"])
    shown = rig.sink.responses[-1].text  # A2 4.1.5: 자세한 거부 이유(대상 경로)는 사용자 화면에만 남는다
    assert "~/" in shown and REFUSED in result
    assert str(oh) not in shown + result and str(tmp_path) not in shown + result
