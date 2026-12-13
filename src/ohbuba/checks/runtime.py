"""세션 상태에 판정 함수를 적용한다. 출구로 나가기 직전에 돈다."""

from __future__ import annotations

from ohbuba.checks.constraints import Constraints, constraints_from
from ohbuba.checks.judges import (
    CitationInput,
    CommandInput,
    ScopeInput,
    judge_citations,
    judge_command,
    judge_scope,
)
from ohbuba.checks.runner import run_module
from ohbuba.gitutil import SubprocessGit
from ohbuba.kernel.session import Session
from ohbuba.ledger import Ledger

_SKIP = (".ohbuba/",)


class NamedCheck:
    def __init__(self, name: str, fn) -> None:
        self.name = name
        self._fn = fn

    def __call__(self, session: Session) -> str | None:
        return self._fn(session)


def changed_paths(session: Session) -> tuple[str, ...] | None:
    """작업 복사본의 변경 경로. 복사본이 없으면 빈 목록, git이 실패하면 None."""
    ws = session.workspace
    wt = ws.worktree
    if wt is None:
        return ()
    git = SubprocessGit()
    diff = git.run(["diff", "--name-only", wt.base_commit, "--"], wt.path)
    status = git.run(["status", "--porcelain"], wt.path)
    if diff.rc != 0 or status.rc != 0:
        return None
    origin = ws.original_root.resolve()
    repo = wt.repo_root.resolve()
    try:
        prefix = origin.relative_to(repo).as_posix()
    except ValueError:
        prefix = ""
    if prefix == ".":
        prefix = ""
    raw_paths = [line.strip() for line in diff.out.splitlines() if line.strip()]
    for line in status.out.splitlines():
        if len(line) < 4:
            continue
        raw = line[3:].strip()
        if " -> " in raw:
            raw = raw.split(" -> ", 1)[1].strip()
        if raw:
            raw_paths.append(raw)
    paths: list[str] = []
    for raw in raw_paths:
        rel = raw.replace("\\", "/")
        if rel.startswith(_SKIP):
            continue
        if prefix and (rel == prefix or rel.startswith(prefix + "/")):
            rel = rel[len(prefix):].lstrip("/")
        if rel and rel not in paths:
            paths.append(rel)
    return tuple(paths)


class BoundChecks:
    """kernel의 장부와 세션을 읽어 등록된 판정 함수에 넘긴다."""

    def __init__(self, ledger: Ledger, timeout_sec: int) -> None:
        self._ledger = ledger
        self._timeout = timeout_sec

    def _rules(self, session: Session) -> Constraints:
        return constraints_from(self._ledger.entries(kind="instruction"), session.user_texts)

    def scope(self, session: Session) -> str | None:
        changed = changed_paths(session)
        if changed is None:
            return "변경된 파일 목록을 읽지 못했습니다."
        rules = self._rules(session)
        return judge_scope(ScopeInput(changed, rules.forbidden, rules.allowed))

    def tests(self, session: Session) -> str | None:
        if session.profile != "coder":
            return None
        changed = changed_paths(session)
        if changed is None:
            return "변경된 파일 목록을 읽지 못해 테스트를 돌리지 못했습니다."
        if not changed:
            return judge_command(CommandInput(False, False, False))
        rules = self._rules(session)
        if not rules.tests:
            return judge_command(CommandInput(
                True, False, False,
                "지정된 테스트가 없습니다. /지시 테스트 tests/파일.py 로 지정하세요.",
            ))
        ok, summary = run_module(
            "pytest", ["-q", "--tb=line", *list(rules.tests)], session.workspace.primary, self._timeout
        )
        return judge_command(CommandInput(True, True, ok, summary))

    def lint(self, session: Session) -> str | None:
        if session.profile != "coder":
            return None
        changed = changed_paths(session)
        if changed is None:
            return "변경된 파일 목록을 읽지 못해 린트를 돌리지 못했습니다."
        py_files = [path for path in changed if path.endswith(".py")]
        if not py_files:
            return judge_command(CommandInput(False, False, False))
        ok, summary = run_module("ruff", ["check", *py_files], session.workspace.primary, self._timeout)
        return judge_command(CommandInput(True, True, ok, summary))

    def citations(self, session: Session) -> str | None:
        if session.profile != "general":
            return None
        pages = tuple((url, "\n".join(parts)) for url, parts in session.web_pages.items())
        return judge_citations(CitationInput(session.pending_answer, tuple(session.read_texts), pages))

    def as_list(self) -> list[NamedCheck]:
        return [
            NamedCheck("scope", self.scope),
            NamedCheck("tests", self.tests),
            NamedCheck("lint", self.lint),
            NamedCheck("citations", self.citations),
        ]
