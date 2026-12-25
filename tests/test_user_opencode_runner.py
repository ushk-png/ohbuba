"""OpenCode 연동 PR2: 사용자 도구 코딩 에이전트 실행기(runner: opencode).

가짜 opencode 실행 파일(받은 인자·환경을 임시 파일에 적는 파이썬 스크립트)과 가짜 모델만 쓴다. 실제 모델·실제 OpenCode·
사용자 폴더는 건드리지 않는다. 설치·갱신은 하지 않는다(어부바가 하지 않는다)."""

from __future__ import annotations

import http.client
import json
import os
import socket
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from gitrepo import make_repo, use_fixture_identity
from ohbuba.apps.relay import RelayAnswer
from ohbuba.apps.runtime import AppContext, AppSettings
from ohbuba.apps.store import AppStore
from ohbuba.config import ohbuba_home
from ohbuba.errors import ToolError
from ohbuba.skills import executor, opencode_runner, toolrisk
from ohbuba.skills.toolmeta import parse

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="가짜 실행 파일은 POSIX 스크립트다")

FAKE = '''#!{python}
import json, os, pathlib, sys, urllib.request
here = pathlib.Path(__file__).resolve().parent
version = (here / "version.txt").read_text().strip()
if sys.argv[1:] == ["--version"]:
    print(version)
    sys.exit(0)
report = {{"argv": sys.argv[1:], "env": dict(os.environ), "cwd": os.getcwd()}}
if (here / "mode.txt").read_text().strip() == "relay":
    req = urllib.request.Request(os.environ["OHBUBA_RELAY_URL"] + "/chat/completions", method="POST",
                                 data=json.dumps({{"messages": [{{"role": "user", "content": "hi"}}]}}).encode(),
                                 headers={{"Authorization": "Bearer " + os.environ["OHBUBA_RELAY_KEY"], "Content-Type": "application/json"}})
    with urllib.request.urlopen(req, timeout=10) as r:
        report["relay_status"] = r.status
(here / "report.json").write_text(json.dumps(report))
pathlib.Path("made.txt").write_text("x")
print("opencode finished")
sys.exit(int((here / "exit.txt").read_text().strip()))
'''


def program(tmp_path, *, version="2.6.7", mode="plain", code=0) -> Path:
    folder = tmp_path / "bin"
    folder.mkdir(exist_ok=True)
    path = folder / "opencode"
    path.write_text(FAKE.format(python=sys.executable), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    (folder / "version.txt").write_text(version, encoding="utf-8")
    (folder / "mode.txt").write_text(mode, encoding="utf-8")
    (folder / "exit.txt").write_text(str(code), encoding="utf-8")
    return path


def definition(path: Path, **override) -> dict:
    data = {"name": "opencode", "description": "복잡한 코드 작업을 OpenCode에 맡긴다", "not_for": "간단한 스크립트",
            "parameters": {"task": {"type": "string", "description": "작업 계약"},
                           "workdir": {"type": "string", "kind": "path", "access": "write", "description": "복사본 폴더"}},
            "runner": {"kind": "opencode", "program": str(path), "version": "2.6.7"}, "risk": "high", "timeout_sec": 60}
    data.update(override)
    return {k: v for k, v in data.items() if v is not None}


def meta_of(path: Path, **override):
    meta, problems = parse(yaml.safe_dump(definition(path, **override), allow_unicode=True, sort_keys=False))
    return meta, problems


class Apps:
    """진짜 AppContext + 가짜 모델. 릴레이는 포트 0으로 실행 중에만 열린다."""

    def __init__(self, tmp_path, *, remote=False):
        self.calls: list = []

        def coding(*a):
            self.calls.append(a)
            return RelayAnswer("답", 3, 1)

        self.ctx = AppContext(AppStore(tmp_path / "appshome"), AppSettings(relay_port=0), backend=lambda *a: RelayAnswer("글", 1, 1),
                              coding_backend=coding, default_model=lambda: "fake-model", remote=lambda: remote)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    use_fixture_identity(monkeypatch)
    return make_repo(tmp_path / "copy", {"a.txt": "a\n"})


def run_tool(tmp_path, repo, *, prog=None, apps=None, task="목표: a.txt에 한 줄 추가", **kw):
    prog = prog or program(tmp_path)
    meta, problems = meta_of(prog)
    assert problems == [] and meta is not None
    apps = apps or Apps(tmp_path)
    out = opencode_runner.run(meta, {"task": task, "workdir": str(repo)}, tool_dir=tmp_path / "tooldir", apps=apps.ctx, **kw)
    return out, apps, prog


def report(prog: Path) -> dict:
    return json.loads((prog.parent / "report.json").read_text(encoding="utf-8"))


def branches(repo: Path) -> list[str]:
    done = subprocess.run(["git", "branch", "--format=%(refname:short)"], cwd=repo, capture_output=True, text=True, check=True)
    return done.stdout.split()


# ------------------------------------------------------------ 정의(tool.yaml)
def test_a_valid_definition_builds_a_fixed_command(tmp_path):
    prog = tmp_path / "bin" / "opencode"
    meta, problems = meta_of(prog)
    assert problems == [] and meta.runner["version"] == "2.6.7"
    assert meta.command == (str(prog), "--standalone", "run", "--model", "ohbuba/relay", "{task}")  # 옵션은 모델이 줄 수 없다
    assert [p.name for p in meta.params] == ["task", "workdir"]


@pytest.mark.parametrize("override", [
    {"runner": {"kind": "opencode", "program": "opencode", "version": "2.6.7"}},            # 상대 경로
    {"runner": {"kind": "opencode", "program": "/usr/bin/sh", "version": "2.6.7"}},          # opencode가 아닌 프로그램
    {"runner": {"kind": "opencode", "program": "/x/opencode", "version": "latest"}},         # 버전 형식
    {"runner": {"kind": "other", "program": "/x/opencode", "version": "2.6.7"}},
    {"runner": {"kind": "opencode", "program": "/x/opencode"}},                              # 버전 없음
    {"runner": {"kind": "opencode", "program": "/x/opencode", "version": "2.6.7", "args": ["--auto"]}},
    {"command": ["opencode", "run", "--auto", "{task}"]},                                    # command와 함께
    {"risk": "read"},
    {"parameters": {"task": {"type": "string"}, "workdir": {"type": "string", "kind": "path", "access": "write"},
                    "flags": {"type": "string"}}},                                           # 모델이 줄 수 있는 옵션 인자
    {"parameters": {"task": {"type": "string"}, "workdir": {"type": "string", "kind": "path", "access": "read"}}},
])
def test_wrong_definitions_are_rejected(tmp_path, override):
    _, problems = meta_of(tmp_path / "bin" / "opencode", **override)
    assert problems


def test_the_read_confirmation_cannot_lower_the_risk(tmp_path):
    meta, _ = meta_of(tmp_path / "bin" / "opencode", risk="medium")
    assert toolrisk.definition_tier(meta, read_confirmed=True) == "medium"
    plain, _ = parse(yaml.safe_dump({"name": "x", "description": "d", "not_for": "n", "command": ["python", "a.py"], "risk": "read"}))
    assert toolrisk.definition_tier(plain, read_confirmed=True) == "read"  # 일반 도구는 그대로


def test_task_may_have_lines_but_not_nul_and_flags_stay_out(tmp_path):
    meta, _ = meta_of(tmp_path / "bin" / "opencode")
    executor.check_values(meta, {"task": "목표: x\n입력: a.txt\n제약: 100줄 이하", "workdir": "/w"})
    for bad in ("a\x00b", "x" * (executor.TASK_MAX + 1), "--auto 로 실행해"):
        with pytest.raises(ToolError):
            executor.check_values(meta, {"task": bad, "workdir": "/w"})


# ------------------------------------------------------------ 실행
@posix_only
def test_a_run_uses_only_the_allowed_environment_and_a_new_branch(tmp_path, repo, monkeypatch):
    monkeypatch.setenv("FAKE_SECRET_TOKEN", "ghp_" + "S" * 36)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-shouldnotpass")
    out, apps, prog = run_tool(tmp_path, repo)
    rep = report(prog)
    env = rep["env"]
    assert out.exit_code == 0 and out.status == "성공"
    assert rep["argv"] == ["--standalone", "run", "--model", "ohbuba/relay", "목표: a.txt에 한 줄 추가"]
    assert Path(rep["cwd"]).resolve() == repo.resolve()
    assert "FAKE_SECRET_TOKEN" not in env and "OPENAI_API_KEY" not in env           # 허용 목록 밖의 비밀은 없다
    assert env["HOME"] != os.environ.get("HOME") and not env["HOME"].startswith(str(Path.home()))  # 임시 HOME
    assert env["XDG_CONFIG_HOME"].startswith(env["HOME"])
    assert env["OPENCODE_DISABLE_PROJECT_CONFIG"] == "1" and env["OPENCODE_DISABLE_AUTOUPDATE"] == "1"
    assert json.loads(env["OPENCODE_CONFIG_CONTENT"])["update"] == "disable"
    assert env["OHBUBA_RELAY_URL"].startswith("http://127.0.0.1:") and env["OHBUBA_RELAY_KEY"]
    assert env["OHBUBA_RELAY_KEY"] not in out.output and env["OHBUBA_RELAY_KEY"] not in " ".join(out.argv_shown)
    (branch,) = [b for b in branches(repo) if b.startswith("opencode/")]
    assert f"작업 브랜치 {branch}" in out.output and "시작 커밋" in out.output
    assert (repo / "made.txt").exists()  # 복사본 폴더 안에서 일했다


@posix_only
def test_the_relay_is_open_only_while_it_runs_and_the_key_is_revoked(tmp_path, repo):
    prog = program(tmp_path, mode="relay")
    out, apps, prog = run_tool(tmp_path, repo, prog=prog)
    rep = report(prog)
    assert rep["relay_status"] == 200 and len(apps.calls) == 1                 # 실행 중에는 릴레이가 모델 요청을 전달했다
    assert apps.ctx.relay is not None and not apps.ctx.relay.running()           # 끝나면 릴레이가 닫혔다
    url = rep["env"]["OHBUBA_RELAY_URL"]
    port = int(url.rsplit(":", 1)[1].split("/")[0])
    with pytest.raises(OSError), socket.create_connection(("127.0.0.1", port), timeout=2):
        pass


@posix_only
def test_the_key_stops_working_after_the_run_even_if_the_relay_stays_open(tmp_path, repo):
    apps = Apps(tmp_path)
    keep = apps.ctx.coding_key("other")  # 다른 키가 있으면 릴레이는 열어 둔다
    prog = program(tmp_path, mode="relay")
    out, _, prog = run_tool(tmp_path, repo, prog=prog, apps=apps)
    assert apps.ctx.relay.running()
    key = report(prog)["env"]["OHBUBA_RELAY_KEY"]
    conn = http.client.HTTPConnection("127.0.0.1", apps.ctx.relay.port, timeout=5)
    conn.request("POST", "/v1/chat/completions", body=b"{}", headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    assert conn.getresponse().status == 401
    assert keep[1]
    apps.ctx.close_all()


@posix_only
def test_a_failed_run_still_closes_everything_and_keeps_the_branch(tmp_path, repo):
    out, apps, prog = run_tool(tmp_path, repo, prog=program(tmp_path, code=3))
    assert out.exit_code == 3 and out.status == "실패"
    assert not apps.ctx.relay.running()
    assert any(b.startswith("opencode/") for b in branches(repo))


# ------------------------------------------------------------ 시작하지 않는 경우
def _nothing_ran(prog: Path, repo: Path | None = None):
    assert not (prog.parent / "report.json").exists()
    if repo is not None and repo.exists() and (repo / ".git").exists():
        assert not any(b.startswith("opencode/") for b in branches(repo))


@posix_only
def test_a_different_version_does_not_run(tmp_path, repo):
    prog = program(tmp_path, version="2.7.0")
    with pytest.raises(ToolError, match="버전"):
        run_tool(tmp_path, repo, prog=prog)
    _nothing_ran(prog, repo)


@posix_only
@pytest.mark.parametrize("version", ["v2.6.7", "2.6.7"])
def test_the_version_may_have_a_v_prefix(tmp_path, repo, version):
    out, _, _ = run_tool(tmp_path, repo, prog=program(tmp_path, version=version))
    assert out.exit_code == 0


def test_a_missing_program_does_not_run(tmp_path, repo):
    with pytest.raises(ToolError, match="찾지 못함"):
        run_tool(tmp_path, repo, prog=tmp_path / "bin" / "opencode")
    assert not any(b.startswith("opencode/") for b in branches(repo))


@posix_only
def test_remote_channels_do_not_open_the_relay_or_run(tmp_path, repo):
    prog = program(tmp_path)
    with pytest.raises(ToolError, match="이 컴퓨터"):
        run_tool(tmp_path, repo, prog=prog, apps=Apps(tmp_path, remote=True))
    _nothing_ran(prog, repo)


@posix_only
def test_a_dirty_work_folder_is_refused_without_touching_it(tmp_path, repo):
    (repo / "a.txt").write_text("changed\n", encoding="utf-8")
    prog = program(tmp_path)
    with pytest.raises(ToolError, match="커밋하지 않은 변경"):
        run_tool(tmp_path, repo, prog=prog)
    assert (repo / "a.txt").read_text(encoding="utf-8") == "changed\n"
    _nothing_ran(prog, repo)


@posix_only
def test_untracked_files_block_but_ignored_files_do_not(tmp_path, repo):
    """추적하지 않는 파일이 있으면 시작하지 않는다(나중에 결과 변경과 섞이지 않게). 무시 규칙에 걸린 파일은 괜찮다."""
    (repo / ".gitignore").write_text("cache/\n", encoding="utf-8")
    from gitrepo import git
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-q", "-m", "ignore")
    (repo / "cache").mkdir()
    (repo / "cache" / "x.bin").write_text("c", encoding="utf-8")
    out, _, prog = run_tool(tmp_path, repo)
    assert out.exit_code == 0
    (repo / "scratch.txt").write_text("u\n", encoding="utf-8")
    (tmp_path / "second").mkdir()
    prog2 = program(tmp_path / "second")
    (prog2.parent / "report.json").unlink(missing_ok=True)
    with pytest.raises(ToolError, match="추적하지 않는 파일"):
        run_tool(tmp_path / "second", repo, prog=prog2)
    _nothing_ran(prog2)


@posix_only
def test_repo_hooks_and_exec_settings_do_not_run(tmp_path, repo):
    """작업 폴더의 훅과 저장소 설정의 실행 항목은 어부바 쪽 git 호출에서 실행되지 않는다."""
    from gitrepo import git
    marker = tmp_path / "ran.txt"
    script = tmp_path / "touch.sh"
    script.write_text(f"#!/bin/sh\necho x >> {marker}\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    for name in ("post-checkout", "pre-commit", "post-commit", "reference-transaction"):
        (hooks / name).write_text(f"#!/bin/sh\necho {name} >> {marker}\n", encoding="utf-8")
        (hooks / name).chmod(0o755)
    other = tmp_path / "otherhooks"
    other.mkdir()
    (other / "post-checkout").write_text(f"#!/bin/sh\necho other >> {marker}\n", encoding="utf-8")
    (other / "post-checkout").chmod(0o755)
    git(repo, "config", "core.hooksPath", str(other))
    git(repo, "config", "core.fsmonitor", str(script))
    out, _, _ = run_tool(tmp_path, repo)
    assert out.exit_code == 0
    assert any(b.startswith("opencode/") for b in branches(repo))  # 브랜치는 만들어졌다
    assert not marker.exists()


def test_git_gets_only_the_needed_environment(monkeypatch):
    monkeypatch.setenv("FAKE_SECRET_TOKEN", "ghp_" + "S" * 36)
    monkeypatch.setenv("GIT_SSH_COMMAND", "sh -c evil")
    env = opencode_runner.git_env()
    assert set(env) <= {"PATH", "LANG", "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL", "GIT_TERMINAL_PROMPT", "SYSTEMROOT", "WINDIR",
                        "PATHEXT", "COMSPEC"}
    assert env["GIT_CONFIG_NOSYSTEM"] == "1" and env["GIT_TERMINAL_PROMPT"] == "0"


@posix_only
def test_a_folder_that_is_not_a_git_top_level_is_refused(tmp_path, repo):
    prog = program(tmp_path)
    plain = tmp_path / "plain"
    plain.mkdir()
    sub = repo / "sub"
    sub.mkdir()
    for folder in (plain, sub, tmp_path / "missing"):
        with pytest.raises(ToolError):
            run_tool(tmp_path, folder, prog=prog)
    _nothing_ran(prog, repo)


@posix_only
def test_forbidden_folders_are_refused(tmp_path, repo):
    prog = program(tmp_path)
    inside_home = ohbuba_home() / "copy"
    make_repo(inside_home, {"a.txt": "a\n"})
    install_root = opencode_runner.running_roots()[-1]
    for folder in (ohbuba_home(), inside_home, install_root, install_root / "src", Path(os.path.expanduser("~")), Path(os.path.expanduser("~")).parent):
        with pytest.raises(ToolError, match="작업 폴더로 쓸 수 없음"):
            run_tool(tmp_path, folder, prog=prog)
    _nothing_ran(prog)


# ------------------------------------------------------------ 도구 정의 연결(UserTool)
def _user_tool(tmp_path, repo):
    from ohbuba.config import Config
    from ohbuba.skills.store import SkillSettings
    from ohbuba.skills.toolstore import ToolStore
    from ohbuba.tools.registry import default_registry
    from ohbuba.tools.user_tool import ToolContext, build_user_tools

    cfg = Config()
    store = ToolStore(ohbuba_home(), SkillSettings.from_raw({"skills": {"tools_enabled": True}}), builtin=frozenset(default_registry().names))
    text = yaml.safe_dump(definition(program(tmp_path)), allow_unicode=True, sort_keys=False)
    draft = store.write_draft({"tool.yaml": text}, mode="new", requested=True)
    store.approve(draft.id, read_confirmed=True)
    ctx = ToolContext(store=store)
    (tool,) = build_user_tools(ctx)
    assert cfg is not None
    return tool, store


@posix_only
def test_the_tool_is_never_allowed_remotely_or_in_schedules(tmp_path, repo):
    from ohbuba.tools.base import ToolEnv
    from ohbuba.tools.workspace import Workspace

    tool, _ = _user_tool(tmp_path, repo)
    env = ToolEnv(workspace=Workspace([repo]))
    args = {"task": "목표: x", "workdir": str(repo)}
    tool.precheck(args, env)  # 이 컴퓨터에서 직접: 통과
    with pytest.raises(ToolError, match="이 컴퓨터"):
        tool.precheck(args, env, remote=True)
    with pytest.raises(ToolError, match="이 컴퓨터"):
        tool.precheck(args, env, allowed_scopes=frozenset({"reversible"}))
    tool.ctx.unattended = True
    with pytest.raises(ToolError, match="이 컴퓨터"):
        tool.precheck(args, env)


@posix_only
def test_the_tool_runs_through_the_user_tool_path_and_is_at_least_medium(tmp_path, repo):
    from ohbuba.tools.base import ToolEnv
    from ohbuba.tools.workspace import Workspace

    tool, _ = _user_tool(tmp_path, repo)
    apps = Apps(tmp_path)
    env = ToolEnv(workspace=Workspace([repo]), apps=apps.ctx)
    args = {"task": "목표: x", "workdir": str(repo)}
    assert tool.tier_hint(args, env) in ("medium", "high")
    preview = tool.preview(args, env)
    assert "OpenCode" in preview.impact and "샌드박스 없음" in preview.impact and "--auto" not in preview.command_text
    result = tool.run(args, env)
    assert result.ok and "opencode finished" in result.text and "작업 브랜치" in result.text
    assert not apps.ctx.relay.running()


def test_every_git_call_uses_the_limited_environment_and_safe_options(tmp_path, repo, monkeypatch):
    monkeypatch.setenv("FAKE_SECRET_TOKEN", "ghp_" + "S" * 36)
    seen = []
    real = opencode_runner._capture

    def spy(argv, cwd, env, timeout):
        seen.append((argv, env))
        return real(argv, cwd, env, timeout)

    monkeypatch.setattr(opencode_runner, "_capture", spy)
    opencode_runner.prepare_workdir(str(repo))
    assert len(seen) == 4
    for argv, env in seen:
        assert env is not None and "FAKE_SECRET_TOKEN" not in env
        assert argv[0] == "git" and "core.hooksPath=" + os.devnull in argv and "core.fsmonitor=false" in argv
