"""세션 상태에 판정 함수를 적용한다. 출구로 나가기 직전에 돈다."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
from pathlib import Path

from ohbuba.checks.constraints import Constraints, constraints_from, tests_forbidden
from ohbuba.checks.judges import (
    CitationInput,
    CommandInput,
    ScopeInput,
    judge_citation_format,
    judge_citations,
    judge_command,
    judge_scope,
    judge_web_citations,
)
from ohbuba.checks.runner import TIMED_OUT_NOTE, run_command, run_module, run_module_full
from ohbuba.checks.testdetect import TestCommand, pytest_command_for
from ohbuba.errors import OhbubaError
from ohbuba.gitutil import SubprocessGit
from ohbuba.kernel.session import Session
from ohbuba.ledger import Ledger
from ohbuba.safety.approval import Approver, Card

_SKIP = (".ohbuba/",)
_CODE_SUFFIXES = frozenset({".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".c", ".cc", ".cpp", ".h", ".go", ".rs", ".rb", ".sh", ".kt", ".swift", ".cs"})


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


def _fingerprint(root: Path, rel: str) -> str:
    """파일 내용의 지문. 없거나 읽을 수 없으면 그 상태를 나타내는 문자열."""
    path = root / rel
    try:
        if path.is_dir():
            names = sorted(p.name for p in path.iterdir())
            return "dir:" + hashlib.sha256("\n".join(names).encode("utf-8", "replace")).hexdigest()
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return "missing"


def _original_changes(session: Session) -> tuple[str, ...] | None:
    """작업 복사본이 없을 때 원본 작업 폴더에서 바뀌거나 새로 생긴 파일. git 저장소가 아니면 None."""
    ws = session.workspace
    root = ws.original_root
    git = SubprocessGit()
    status = git.run(["status", "--porcelain", "--untracked-files=all", "--", "."], root)
    if status.rc != 0:
        return None
    paths: list[str] = []
    for line in status.out.splitlines():
        if len(line) < 4:
            continue
        raw = line[3:].strip().strip('"')
        if " -> " in raw:
            raw = raw.split(" -> ", 1)[1].strip()
        rel = raw.replace("\\", "/")
        if rel and not rel.startswith(_SKIP) and rel not in paths:
            paths.append(rel)
    return tuple(paths)


_PLAIN_MAX_FILES = 5000
_PLAIN_SKIP_DIRS = frozenset({
    ".git", ".ohbuba", ".venv", "venv", "node_modules", "__pycache__",
    ".pytest_cache", ".ruff_cache", ".mypy_cache", ".tox", ".eggs",
})
_FINGERPRINT_SKIP_SUFFIXES = frozenset({".pyc", ".pyo"})
_FINGERPRINT_MAX_BYTES = 10 * 1024 * 1024


def _file_sig(path: Path) -> str | None:
    try:
        st = path.stat()
        if st.st_size <= _FINGERPRINT_MAX_BYTES:
            return hashlib.sha256(path.read_bytes()).hexdigest()
        return f"stat:{st.st_size}:{st.st_mtime_ns}"
    except OSError:
        return None


def _plain_listing(root: Path) -> dict[str, str] | None:
    """폴더의 파일과 내용 지문(SHA-256). 파일이 너무 많으면 None(목록을 만들지 않는다)."""
    if not root.is_dir():
        return None
    out: dict[str, str] = {}
    for top, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _PLAIN_SKIP_DIRS]
        for name in files:
            if name == ".coverage" or Path(name).suffix.lower() in _FINGERPRINT_SKIP_SUFFIXES:
                continue
            path = Path(top) / name
            sig = _file_sig(path)
            if sig is None:
                continue
            out[path.relative_to(root).as_posix()] = sig
            if len(out) > _PLAIN_MAX_FILES:
                return None
    return out


def workspace_fingerprint(root: Path) -> dict[str, str] | None:
    """작업 공간 파일 내용의 지문 스냅샷(git·비git 공용). 파일이 너무 많으면 git 상태로 폴백한다."""
    snap = _plain_listing(root)
    if snap is not None:
        return snap
    if not root.is_dir():
        return None
    git = SubprocessGit()
    head = git.run(["rev-parse", "HEAD"], root)
    status = git.run(["-c", "core.quotepath=false", "status", "--porcelain", "--untracked-files=all", "--", "."], root)
    if head.rc != 0 or status.rc != 0:
        return None
    out: dict[str, str] = {"__git_head__": head.out.strip()}
    for line in status.out.splitlines():
        if len(line) < 4:
            continue
        raw = line[3:].strip().strip('"')
        if " -> " in raw:
            raw = raw.split(" -> ", 1)[1].strip()
        rel = raw.replace("\\", "/")
        if not rel or rel.startswith(_SKIP):
            continue
        out[rel] = _fingerprint(root, rel)
    return out


def model_tests_fresh(session: Session) -> bool:
    """모델이 테스트를 통과시킨 시점 이후로 작업 공간 파일이 바뀌지 않았는가."""
    snap = getattr(session, "model_tests_fingerprint", None)
    if snap is None:
        return True
    now = workspace_fingerprint(session.workspace.primary)
    return now is not None and now == snap


def snapshot_changes(session: Session) -> dict[str, str]:
    """실행을 시작할 때 이미 바뀌어 있던 파일과 그 내용 지문(앞 실행·앞 대화의 변경).

    git이 아닌 폴더는 모든 파일의 크기·수정 시각을 적어 두고, 끝날 때 달라진 파일을 이번 실행의 결과로 본다."""
    paths: tuple[str, ...] | None = changed_paths(session) or ()
    if session.workspace.worktree is None:
        paths = _original_changes(session)
        if paths is None:
            return _plain_listing(session.workspace.original_root) or {}
    root = session.workspace.primary
    return {path: _fingerprint(root, path) for path in paths}


def run_changed_paths(session: Session) -> tuple[str, ...] | None:
    """이번 실행에서 바꾸거나 만든 파일. 실행 시작 때와 내용이 같은, 앞에서 바뀐 파일은 뺀다."""
    changed = changed_paths(session)
    if changed is None:
        return None
    base = getattr(session, "run_baseline", None)
    if base is None:  # 실행 시작을 기록하지 않았으면 이전처럼 누적 목록
        return changed
    root = session.workspace.primary
    return tuple(path for path in changed if base.get(path) != _fingerprint(root, path))


_SYNTAX_CODES = frozenset({"invalid-syntax", "E999"})


def _shown_path(root: Path, filename: str) -> str:
    try:
        return Path(filename).resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return Path(filename).name


def _style_note(style: list[tuple[str, str]]) -> str:
    codes = ", ".join(dict.fromkeys(code for code, _name in style))
    names = ", ".join(dict.fromkeys(name for _code, name in style))
    return (f"참고: 파일 스타일 지적 {len(style)}건({codes}, {names}). "
            "결과는 만들어졌지만 스타일 검사는 통과하지 못했습니다.")


_COUNT = re.compile(r"(\d+) (passed|failed|errors?)\b")


def tests_forbidden_now(session: Session) -> bool:
    return tests_forbidden([getattr(session, "turn_message", ""), *getattr(session, "midrun_texts", ())])


class BoundChecks:
    """kernel의 장부와 세션을 읽어 등록된 판정 함수에 넘긴다."""

    def __init__(self, ledger: Ledger, timeout_sec: int, approver: Approver | None = None) -> None:
        self._ledger = ledger
        self._timeout = timeout_sec
        self._approver = approver  # 자동 감지한 테스트 명령을 처음 쓸 때 한 번 묻는다(없으면 물을 수 없음 = 거절)

    def _tests_result(self, session: Session, ok: bool, summary: str, label: str) -> str | None:
        """테스트 결과를 쉬운 말로. 원시 출력(코드 조각, 중괄호)은 사용자에게 보이지 않는다."""
        if ok:
            passed = sum(int(n) for n, kind in _COUNT.findall(summary) if kind == "passed")
            session.tests_passed = passed or None
            return None
        if TIMED_OUT_NOTE in summary:
            return summary
        counts = {kind: int(n) for n, kind in _COUNT.findall(summary)}
        failed = counts.get("failed", 0) + counts.get("error", 0) + counts.get("errors", 0)
        detail = f" {failed}개 실패" if failed else ""
        return f"테스트 실패{detail}({label}). 코드를 실행해 확인했지만 통과하지 못했습니다."

    def _rules(self, session: Session) -> Constraints:
        return constraints_from(self._ledger.entries(kind="instruction"), session.user_texts)

    def scope(self, session: Session) -> str | None:
        changed = run_changed_paths(session)
        if changed is None:
            return "변경된 파일 목록을 읽지 못했습니다."
        rules = self._rules(session)
        return judge_scope(ScopeInput(changed, rules.forbidden, rules.allowed))

    def tests(self, session: Session) -> str | None:
        if session.profile != "coder":
            return None
        if getattr(session, "model_tests_passed", None) is not None and not model_tests_fresh(session):
            session.model_tests_passed = None
            session.model_tests_fingerprint = None
        changed = run_changed_paths(session)
        if changed is None:
            return "변경된 파일 목록을 읽지 못해 테스트를 돌리지 못했습니다."
        if not changed:
            return judge_command(CommandInput(False, False, False))
        if tests_forbidden_now(session):  # 돌리지 말라고 한 실행: 승인 카드도 띄우지 않고 어떤 시험도 돌리지 않는다
            session.tests_passed = getattr(session, "model_tests_passed", None)
            return None
        rules = self._rules(session)
        if rules.tests:  # 사용자가 지정한 것이 우선
            ok, summary = run_module(
                "pytest", ["-q", "--tb=line", *list(rules.tests)], session.workspace.primary, self._timeout
            )
            return self._tests_result(session, ok, summary, "지정한 테스트")
        if getattr(session, "model_tests_passed", None) is not None:  # 모델이 이번 실행에서 테스트를 돌려 통과시켰다
            session.tests_passed = session.model_tests_passed
            return None
        if not any(path.endswith(".py") for path in changed):
            if any(Path(path).suffix in _CODE_SUFFIXES for path in changed):
                session.tests_unspecified = True  # 파이썬이 아닌 코드: pytest를 제안하지 않고 확인하지 않았음만 알린다
            return None  # 문서·자료 파일만 바꿨으면 저장소 테스트를 묻지 않는다
        command = self._auto_command(session, changed)
        if command is None:  # 테스트 없음: 실패로 보지 않고 답 끝에 한 줄만 알린다
            session.tests_unspecified = True
            return None
        cwd = session.workspace.primary / command.cwd if command.cwd else session.workspace.primary
        ok, summary = run_command(list(command.argv), cwd, self._timeout, name=command.label)
        return self._tests_result(session, ok, summary, command.label)

    def _auto_command(self, session: Session, changed: tuple[str, ...]) -> TestCommand | None:
        """승인된 자동 감지 명령. 처음에는 감지해서 확인 카드를 한 번 띄운다. 거절하면 이후 다시 묻지 않는다."""
        detected = pytest_command_for(session.workspace.primary, changed)
        if detected is None:
            return None
        approved_before = getattr(session, "auto_tests_approved", None) or []
        if detected in approved_before or session.auto_test == detected:
            return detected
        if session.auto_test_declined and not approved_before:
            return None
        if detected is None:
            return None
        card = Card(
            title="완료 검사에 쓸 테스트 명령 확인",
            tool="completion_check",
            command_text=detected.label,
            impact="작업 복사본에서 이 명령을 실행해 코드 변경을 검사합니다(프로젝트의 테스트 코드가 실행됩니다).",
            reversible="검사는 파일을 바꾸지 않지만, 테스트 코드가 하는 일은 알 수 없습니다.",
            reasons=["`/지시 테스트`로 지정한 테스트가 없어 작업 공간에서 자동으로 찾았습니다. "
                     "승인하면 이 세션에서는 다시 묻지 않습니다."],
            action_hash=hashlib.sha256(" ".join(detected.argv).encode()).hexdigest(),
            args={"argv": list(detected.argv)},
        )
        approved = self._approver is not None and self._approver.ask(card)
        if approved:
            session.auto_test = detected
            session.auto_tests_approved = [*approved_before, detected]
            return detected
        session.auto_test_declined = True
        return None

    def lint(self, session: Session) -> str | None:
        if session.profile != "coder":
            return None
        changed = run_changed_paths(session)
        if changed is None:
            return "변경된 파일 목록을 읽지 못해 린트를 돌리지 못했습니다."
        py_files = [path for path in changed if path.endswith(".py")]
        if not py_files:
            return judge_command(CommandInput(False, False, False))
        rc, out = run_module_full("ruff", ["check", "--output-format", "json", *py_files],
                                  session.workspace.primary, self._timeout)
        if rc is None:
            return out  # 실행하지 못했거나 시간 초과(시간 초과 문구는 커널이 알아본다)
        if rc == 0:
            return None
        try:
            findings = json.loads(out.strip() or "[]") if rc == 1 else None
        except ValueError:
            findings = None
        if not isinstance(findings, list):
            return "파일 스타일 검사를 끝내지 못했습니다(검사 도구 오류)."
        root = session.workspace.primary
        syntax, style = [], []
        for item in findings:
            name = _shown_path(root, str(item.get("filename", "")))
            code = str(item.get("code") or "")
            (syntax if code in _SYNTAX_CODES or not code else style).append((code or "문법", name))
        if syntax:
            names = ", ".join(dict.fromkeys(name for _code, name in syntax))
            return f"문법 오류 {len(syntax)}건({names}). 파이썬이 읽을 수 없는 코드라 실행할 수 없습니다."
        if style:
            session.lint_notes = (_style_note(style),)
        return None

    def citations(self, session: Session) -> str | None:
        pages = tuple((url, "\n".join(parts)) for url, parts in session.web_pages.items())
        for shown, text in _written_texts(session):  # 제출 문서 속 주소 인용(어느 프로필이든)
            problem = judge_web_citations(CitationInput(text, (), pages))
            if problem:
                return f"{shown} 안의 인용 문제: {problem}"
        if session.profile != "general":  # 코더: 답에 쓴 주소 인용만 확인하고 인용을 요구하지는 않는다
            return judge_web_citations(CitationInput(session.pending_answer, (), pages))
        if getattr(session, "citation_optional", False) and not pages:
            return None  # 첨부 요약·번역·코드 작성에는 인용을 요구하지 않는다(조사 답은 그대로 검사)
        return judge_citations(CitationInput(session.pending_answer, tuple(session.read_texts), pages))

    def citation_format(self, session: Session) -> str | None:
        return judge_citation_format(session.pending_answer)  # 인용을 쓴 답에만 적용, 두 프로필 모두

    def as_list(self) -> list[NamedCheck]:
        return [
            NamedCheck("scope", self.scope),
            NamedCheck("tests", self.tests),
            NamedCheck("lint", self.lint),
            NamedCheck("citations", self.citations),
            NamedCheck("citation_format", self.citation_format),
        ]




_UPLOAD_PATH = re.compile('(?:~|[A-Za-z]:)?(?:[^\\s「」|`\'"()<>]*[\\\\/\\\\\\\\])?\\.ohbuba[\\\\/\\\\\\\\]uploads[\\\\/\\\\\\\\][^\\s「」|`\'"()<>]*+')
_PATH_SEP = re.compile('[\\\\/\\\\\\\\]')


def _written_texts(session: Session) -> list[tuple[str, str]]:
    """이번 턴에 files_edit로 쓴 파일 중 인용 표기가 있는 글 파일: (보일 이름, 내용)."""
    out: list[tuple[str, str]] = []
    for raw in getattr(session, "written_paths", ()):
        try:
            path = session.workspace.resolve(raw, extra="write")
            data = path.read_bytes()
        except (OSError, ValueError, OhbubaError):
            continue  # 지워졌거나 읽을 수 없는 파일은 볼 것이 없다
        if len(data) > 2_000_000 or b"\x00" in data[:8192]:
            continue
        text = data.decode("utf-8", errors="replace")
        if "「인용:" in text:
            out.append((raw, text))
    return out


def citation_optional_for(message: str, uploads: list) -> bool:
    """첨부 요약·번역·코드 작성 요청이면 True. 조사·근거·출처를 말하면 항상 False."""
    text = message.split("[첨부]", 1)[0]
    if _RESEARCH_REQUEST.search(text):
        return False
    if not _NO_CITATION_REQUEST.search(text):
        return False
    return bool(uploads) or bool(_CODE_REQUEST.search(text))


def _upload_root_pattern() -> re.Pattern | None:
    """OHBUBA_HOME을 따로 정한 경우의 첨부 폴더 경로(폴더 이름이 .ohbuba가 아닐 수 있다)."""
    from ohbuba.attachments.names import uploads_root

    try:
        root = str(uploads_root())
    except Exception:  # noqa: BLE001 - 경로를 모르면 기본 모양만 바꾼다
        return None
    parts = [re.escape(root), re.escape(root.replace(chr(92), "/"))]
    bs = chr(92)
    cls = "[^" + bs + "s「」|`'" + '"()<>]*'
    return re.compile("(?:" + "|".join(dict.fromkeys(parts)) + ")[" + bs + bs + "/" + bs + bs + bs + bs + "]" + cls + "+")


def hide_upload_paths(text: str) -> str:
    """사용자에게 보이는 글에서 첨부 내부 경로를 첨부한 파일 이름으로 바꾼다."""
    def repl(match: re.Match) -> str:
        name = _PATH_SEP.split(match.group(0))[-1]
        if name.endswith(".extracted.txt"):
            name = name[: -len(".extracted.txt")]
        head, dash, rest = name.partition("-")
        if dash and len(head) == 8 and all(c in "0123456789abcdef" for c in head):
            name = rest
        return f"첨부한 파일 {name}" if name else "첨부한 파일"

    extra = _upload_root_pattern()
    if extra is not None:
        text = extra.sub(repl, text)
    return _UPLOAD_PATH.sub(repl, text)

_NO_CITATION_REQUEST = re.compile(
    r"요약|번역|정리해|옮겨|translate|summari[sz]e|summary|코드|스크립트|함수|프로그램|구현|작성해|만들어",
    re.IGNORECASE,
)
_CODE_REQUEST = re.compile(r"코드|스크립트|함수|프로그램|구현")
_RESEARCH_REQUEST = re.compile(r"조사|근거|출처|인용|찾아봐|알아봐|research|cite", re.IGNORECASE)


_BINARY_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".ico", ".pdf", ".pptx", ".docx", ".xlsx", ".zip",
    ".gz", ".tar", ".7z", ".exe", ".dll", ".so", ".dylib", ".o", ".a", ".pyc", ".mp3", ".mp4", ".wav",
})
_SOURCE_SUFFIXES = _CODE_SUFFIXES | frozenset({".md", ".txt", ".json", ".toml", ".yaml", ".yml", ".csv", ".html", ".css"})


def _is_binary(path: Path) -> bool:
    if path.suffix.lower() in _BINARY_SUFFIXES:
        return True
    try:
        with path.open("rb") as fh:
            return b"\0" in fh.read(8000)
    except OSError:
        return False


def run_result_files(session: Session) -> tuple[dict[str, str], ...]:
    """이번 실행이 만들었거나 바꾼, 지금 남아 있는 파일. kind: text | binary | byproduct."""
    ws = session.workspace
    if ws.worktree is None:
        root = ws.original_root
        base = getattr(session, "run_baseline", None) or {}
        paths = _original_changes(session)
        if paths is None:  # git이 아닌 폴더: 시작할 때 적어 둔 크기·수정 시각과 달라진 파일
            now = _plain_listing(root) or {}
            changed = tuple(p for p, sig in now.items() if not p.startswith(_SKIP) and base.get(p) != sig)
        else:
            changed = tuple(p for p in paths if base.get(p) != _fingerprint(root, p))
    else:
        root = ws.primary
        changed = run_changed_paths(session) or ()
    out: list[dict[str, str]] = []
    for rel in changed:
        path = root / rel
        if not path.is_file():
            continue
        binary = _is_binary(path)
        kind = "text"
        if binary:
            executable = os.access(path, os.X_OK) and path.suffix.lower() not in _BINARY_SUFFIXES
            kind = "byproduct" if executable or path.suffix.lower() in {".o", ".pyc"} or _compiled_from_source(rel, changed) \
                else "binary"
        out.append({"path": rel, "kind": kind})
    return tuple(out)


_SOURCE_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".rs", ".go", ".cs", ".java", ".zig", ".nim"}


def _compiled_from_source(rel: str, changed: tuple[str, ...]) -> bool:
    """`.exe`가 같은 이름의 소스(scores.c → scores.exe)에서 방금 컴파일된 부산물인가. 설치 파일(소스가 없음)은 아니다."""
    path = Path(rel)
    if path.suffix.lower() != ".exe":
        return False
    stem = path.with_suffix("")
    return any(Path(other).with_suffix("") == stem and Path(other).suffix.lower() in _SOURCE_SUFFIXES for other in changed)


_GUI_IMPORT = re.compile(r"^\s*(?:import|from)\s+(?:tkinter|PyQt\d|PySide\d|wx|kivy|pygame)\b", re.MULTILINE)
_OTHER_OS_FILES = {".exe": ("Windows", "Windows"), ".msi": ("Windows", "Windows"), ".dmg": ("macOS", "Darwin"),
                   ".apk": ("Android", ""), ".deb": ("Linux", "Linux"), ".rpm": ("Linux", "Linux")}


def unverified_notes(session: Session, files: tuple[dict[str, str], ...], *, system: str | None = None,
                     tk_version: float | None = None) -> tuple[str, ...]:
    """코드가 직접 보고 확인하지 못한 것을 사용자에게 알리는 줄. 모델의 말이 아니라 만든 파일을 보고 정한다."""
    system = system or platform.system()
    ws = session.workspace
    root = ws.primary if ws.worktree is not None else ws.original_root
    other: dict[str, list[str]] = {}
    gui = False
    for item in files:
        rel = item["path"]
        suffix = Path(rel).suffix.lower()
        target = _OTHER_OS_FILES.get(suffix)
        if target is not None and system != target[1]:
            other.setdefault(target[0], []).append(Path(rel).name)
        if suffix == ".py" and not gui:
            try:
                gui = bool(_GUI_IMPORT.search((root / rel).read_text(encoding="utf-8", errors="ignore")[:200_000]))
            except OSError:
                pass
    notes: list[str] = []
    for target, names in other.items():
        notes.append(f"{target}용 파일({', '.join(names[:3])})은 이 컴퓨터에서 실행해 보지 못했습니다. {target}에서 직접 열어 확인해 주세요.")
    if gui:
        note = "창(화면)이 있는 프로그램입니다. 화면이 제대로 그려지는지는 눈으로 확인하지 못했습니다. 직접 열어 보고 이상하면 알려 주세요."
        if system == "Darwin" and tk_version is not None and tk_version < 8.6:
            note += f" 이 맥의 파이썬 Tk({tk_version:g})는 창이 비어 보일 수 있습니다."
        notes.append(note)
    return tuple(notes)


def local_tk_version() -> float | None:
    try:
        import tkinter
    except Exception:  # noqa: BLE001 - tkinter가 없거나 불러오지 못하면 모른다
        return None
    return float(tkinter.TkVersion)
