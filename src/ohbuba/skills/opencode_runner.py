"""코딩 에이전트 실행기(OpenCode 연동 PR2, 사용자 도구 `runner: opencode`).

OpenCode는 어부바 소스의 별도 복사본(git 저장소)에서만 일하고, 결과는 새 브랜치로 남는다. 이 모듈이 하는 일:
- 설치 파일 대조: 등록한 절대 경로의 실행 파일을 매번 `--version`으로 확인해 등록한 버전과 같을 때만 실행한다(설치·갱신은 하지 않는다).
- 작업 폴더 검사: git 저장소 최상위 폴더, 커밋하지 않은 변경 없음, 실행 중인 어부바 설치 경로·`~/.ohbuba/`·OpenCode 설정·인증 폴더와
  겹치지 않음. 통과하면 새 브랜치를 만들고 시작 커밋을 기록한다.
- 자식 환경: 허용 목록뿐(임시 HOME·XDG, 릴레이 주소·임시 키, 설정 덮어쓰기). 키는 환경 변수로만 넘기고 끝나면 폐기하며 릴레이를 닫는다.
샌드박스가 없으므로 이 검사들은 실수를 줄일 뿐 차단이 아니다. 끝난 뒤 변경은 `opencode_check`가 읽어 결과 글을 붙인다(PR3)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import ohbuba
from ohbuba.config import ohbuba_home
from ohbuba.errors import ToolError
from ohbuba.skills import executor, gitconfig_check, opencode_check
from ohbuba.skills.toolmeta import RUNNER_MODEL, WINDOWS_ENV_NAMES, ToolMeta

RELAY_PROVIDER = "ohbuba"
RELAY_MODEL_ID = RUNNER_MODEL.split("/", 1)[1]
VERSION_TIMEOUT = 20
GIT_TIMEOUT = 30
# OpenCode 설정: 갱신·공유를 끄고, 모델은 릴레이만. 웹 가져오기·검색과 작업 폴더 밖 접근은 거부한다(이름이 안 맞으면 효과가 없을 수 있다).
PERMISSIONS = {"webfetch": "deny", "websearch": "deny", "external_directory": "deny"}


def _fail(title: str, detail: str, hint: str = "사용자에게 알리세요. 재시도하지 마세요.") -> ToolError:
    return ToolError(title, detail, hint)


def _related(a: Path, b: Path) -> bool:
    return a == b or a in b.parents or b in a.parents


def _capture(argv: list[str], cwd: Path, env: Mapping[str, str] | None, timeout: int) -> tuple[int, str, str]:
    """(종료 코드, 표준 출력, 표준 오류). 시간이 지나면 프로세스를 끝낸다."""
    with subprocess.Popen(argv, cwd=str(cwd), env=None if env is None else dict(env), stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace") as proc:  # 옛 인코딩 파일이 있어도 죽지 않게
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
    return proc.returncode, out, err


def git_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """git에 넘기는 환경은 필요한 것만이다(사용자 전역·시스템 설정과 비밀 환경 변수는 넘기지 않는다)."""
    base = base if base is not None else os.environ
    env = {n: base[n] for n in ("PATH", "LANG") if n in base}
    if os.name == "nt":
        env.update({n: base[n] for n in WINDOWS_ENV_NAMES if n in base})
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               GIT_NO_REPLACE_OBJECTS="1")  # 바꿔치기(git replace)로 시작 커밋을 속이지 못하게
    return env


# 작업 폴더는 코딩 에이전트가 쓰는 곳이라, 그 안의 저장소 훅과 설정의 실행 항목을 따르지 않는다(저장소 훅을 끈다).
GIT_SAFE = ("-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
            "--no-optional-locks")


def _git(args: list[str], cwd: Path) -> tuple[int, str, str]:
    try:
        return _capture(["git", *GIT_SAFE, *args], cwd, git_env(), GIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _fail("git을 실행하지 못함", type(exc).__name__) from exc


def running_roots() -> list[Path]:
    """실행 중인 어부바의 설치 경로(패키지 폴더와, 소스 저장소에서 돌면 그 저장소 최상위)."""
    package = Path(ohbuba.__file__).resolve().parent
    roots = [package]
    top = package.parents[1]
    if (top / "pyproject.toml").exists():
        roots.append(top)
    return roots


def forbidden_roots(home: Path) -> list[tuple[Path, str]]:
    return [*((r, "실행 중인 어부바 설치 경로") for r in running_roots()),
            (ohbuba_home().resolve(), "어부바 설정 폴더(~/.ohbuba)"),
            *((home / rel, "OpenCode 설정·인증 폴더") for rel in (".config/opencode", ".local/share/opencode", ".opencode"))]


def check_program(meta: ToolMeta, *, base_env: Mapping[str, str] | None = None) -> None:
    """등록한 실행 파일이 그 경로에 있고 버전이 같은지 본다. 다르면 실행하지 않는다."""
    program = Path(meta.runner["program"])
    want = meta.runner["version"]
    if not program.is_absolute() or not program.is_file() or not os.access(program, os.X_OK):
        raise _fail("OpenCode 실행 파일을 찾지 못함", f"등록한 경로에 실행 파일이 없습니다: {program}",
                    "설치와 경로 등록은 사용자가 합니다. 다시 시도하지 마세요.")
    tmp = Path(tempfile.mkdtemp(prefix="ohbuba-ocv-"))
    try:
        env = _base_env(base_env or os.environ, tmp)
        try:
            code, out, _ = _capture([str(program), "--version"], tmp, env, VERSION_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise _fail("OpenCode 버전을 확인하지 못함", type(exc).__name__) from exc
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    found = out.strip().lstrip("v")
    if code != 0 or found != want:
        raise _fail("OpenCode 버전이 등록한 것과 다름", f"등록 {want}, 설치된 것 {found or '알 수 없음'}. 실행하지 않았습니다.",
                    "버전 확인과 도구 정의 갱신은 사용자가 합니다. 다시 시도하지 마세요.")


def prepare_workdir(raw: str, *, home: Path | None = None) -> tuple[Path, str, str]:
    """(작업 폴더, 새 브랜치 이름, 시작 커밋). 검사에 걸리면 아무것도 바꾸지 않고 거절한다."""
    home = (home or Path(os.path.expanduser("~"))).resolve()
    try:
        workdir = Path(os.path.expanduser(raw)).resolve()
    except OSError as exc:
        raise _fail("작업 폴더를 열 수 없음", type(exc).__name__) from exc
    if not workdir.is_dir():
        raise _fail("작업 폴더가 없음", "workdir은 이미 있는 폴더여야 합니다.", "git 저장소 복사본을 만든 뒤 그 폴더를 주세요.")
    if workdir == home or workdir in home.parents:
        raise _fail("이 폴더는 작업 폴더로 쓸 수 없음", "홈 폴더 전체이거나 홈 폴더를 품고 있습니다.",
                    "어부바 소스의 별도 복사본(git worktree나 clone)을 주세요.")
    for root, label in forbidden_roots(home):
        if _related(workdir, root.resolve()):
            raise _fail("이 폴더는 작업 폴더로 쓸 수 없음", f"{label}와 겹칩니다.",
                        "어부바 소스의 별도 복사본(git worktree나 clone)을 주세요.")
    with tempfile.TemporaryDirectory(prefix="ohbuba-gitcfg-") as neutral:  # 저장소가 아닌 빈 폴더에서 설정 파일만 읽는다
        unsafe = gitconfig_check.problems(workdir, _capture, git_env(), cwd=Path(neutral), timeout=GIT_TIMEOUT)
    if unsafe:
        shown = ", ".join(unsafe[:6]) + (f" 외 {len(unsafe) - 6}개" if len(unsafe) > 6 else "")
        raise _fail("저장소 설정에 허용하지 않는 항목이 있음", f"항목 이름: {shown}. 아무 git 작업도 하지 않았습니다.",
                    "새로 clone하거나 git worktree로 만든 복사본을 주세요. 사용자에게 알리세요.")
    top = _git(["rev-parse", "--show-toplevel"], workdir)
    if top[0] != 0 or Path(top[1].strip()).resolve() != workdir:
        raise _fail("작업 폴더는 git 저장소의 최상위 폴더여야 함", "git 저장소가 아니거나 저장소 안쪽 폴더입니다.",
                    "저장소를 만들거나 최상위 폴더를 주세요.")
    start = _git(["rev-parse", "HEAD"], workdir)
    if start[0] != 0:
        raise _fail("시작 커밋이 없음", "커밋이 하나도 없는 저장소입니다.", "커밋을 하나 만든 뒤 다시 요청하세요.")
    dirty = _git(["status", "--porcelain"], workdir)  # 추적하지 않는 파일(무시 규칙에 걸리지 않는 것)도 변경으로 본다
    if dirty[0] != 0 or dirty[1].strip():
        raise _fail("작업 폴더에 커밋하지 않은 변경이나 추적하지 않는 파일이 있음", "깨끗한 복사본(변경 없음)에서만 시작합니다.",
                    "사용자에게 알리세요. 변경을 되돌리거나 버리지 마세요.")
    branch = "opencode/" + time.strftime("%Y%m%d-%H%M%S") + "-" + os.urandom(2).hex()  # 같은 초의 실행과 겹치지 않게
    made = _git(["switch", "-c", branch], workdir)
    if made[0] != 0:
        raise _fail("작업 브랜치를 만들지 못함", (made[2].strip() or "git switch 실패")[:200])
    return workdir, branch, start[1].strip()


def _base_env(base: Mapping[str, str], tmp: Path) -> dict[str, str]:
    env = {n: base[n] for n in ("PATH", "LANG") if n in base}
    if os.name == "nt":
        env.update({n: base[n] for n in WINDOWS_ENV_NAMES if n in base})
    home = tmp / "home"
    for sub in ("", ".config", ".local/share", ".local/state", ".cache"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    env.update(HOME=str(home), USERPROFILE=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_DATA_HOME=str(home / ".local/share"),
               XDG_STATE_HOME=str(home / ".local/state"), XDG_CACHE_HOME=str(home / ".cache"))
    for n in ("TMPDIR", "TEMP", "TMP"):
        env[n] = str(tmp)
    return env


def opencode_config() -> dict[str, Any]:
    return {"$schema": "https://opencode.ai/config.json", "update": "disable", "share": "disabled", "model": RUNNER_MODEL,
            "provider": {RELAY_PROVIDER: {"name": "ohbuba relay", "npm": "@ai-sdk/openai-compatible",
                                          "options": {"baseURL": "{env:OHBUBA_RELAY_URL}", "apiKey": "{env:OHBUBA_RELAY_KEY}"},
                                          "models": {RELAY_MODEL_ID: {"name": "relay model"}}}},
            "permission": dict(PERMISSIONS)}


def child_env(base: Mapping[str, str], tmp: Path, relay_url: str, key: str) -> dict[str, str]:
    """자식에게 넘기는 환경 전부(허용 목록). 복사본의 설정·지침 파일과 사용자의 OpenCode 설정은 읽지 않게 한다."""
    env = _base_env(base, tmp)
    content = json.dumps(opencode_config())
    config_dir = Path(env["XDG_CONFIG_HOME"]) / "opencode"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "opencode.json").write_text(content, encoding="utf-8")
    env.update(OPENCODE_CONFIG_CONTENT=content, OPENCODE_DISABLE_PROJECT_CONFIG="1", OPENCODE_DISABLE_AUTOUPDATE="1",
               OPENCODE_DISABLE_CLAUDE_CODE="1", OPENCODE_DISABLE_FREE_MODELS="1",
               OHBUBA_RELAY_URL=relay_url, OHBUBA_RELAY_KEY=key, OHBUBA_RELAY_MODEL=RUNNER_MODEL)
    return env


def run(meta: ToolMeta, args: dict[str, Any], *, tool_dir: Path, apps: Any, output_max_kb: int = 64,
        base_env: Mapping[str, str] | None = None, home: Path | None = None) -> executor.RunOutcome:
    """검사 → 새 브랜치 → 릴레이 열기·임시 키 발급 → 실행 → 키 폐기·릴레이 닫기. 실행 파일이나 작업 폴더가 맞지 않으면 시작하지 않는다."""
    executor.check_values(meta, args)
    if apps is None or apps.remote():
        raise _fail("코딩 에이전트는 이 컴퓨터에서만 실행함", "원격 채널에서는 릴레이와 코딩 에이전트를 열지 않습니다.", "이 컴퓨터에서 해 주세요.")
    check_program(meta, base_env=base_env)
    workdir, branch, start = prepare_workdir(str(args["workdir"]), home=home)
    began = time.time()  # 이보다 오래된 무시 파일은 실행 전부터 있던 것
    tmp = Path(tempfile.mkdtemp(prefix="ohbuba-opencode-"))
    url, key = apps.coding_key(meta.name)
    try:
        outcome = executor.run(meta, args, tool_dir=tool_dir, cwd=workdir, tmp_dir=tmp, output_max_kb=output_max_kb,
                               env_override=child_env(base_env if base_env is not None else os.environ, tmp, url, key))
    finally:
        apps.release_coding(meta.name)
        shutil.rmtree(tmp, ignore_errors=True)
    found = opencode_check.inspect(workdir, start, branch=branch, since=began, git=_git, capture=_capture, env=git_env())
    outcome.output = opencode_check.render(found) + f"[작업 브랜치 {branch} · 시작 커밋 {start[:12]} · 결과는 이 브랜치의 변경으로만 받습니다]\n" + outcome.output
    return outcome
