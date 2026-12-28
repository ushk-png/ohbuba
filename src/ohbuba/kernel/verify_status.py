"""확인 상태와 평가(작업 설계서 4단계).

도구 기록과 기존 완료 검사(checks/) 결과를 모아 세 가지 확인 상태(확인됨, 모델 검사만 통과, 미확인)와
까닭 한 줄을 정하고, 항목별 평가와 유형별 집계를 state.db에 저장한다.
모델의 말은 판정에 쓰지 않으며, 모델은 평가와 확인 상태를 쓰거나 바꿀 수 없다.
"""

from __future__ import annotations

import ast
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ohbuba import proctree
from ohbuba.checks.runtime import run_changed_paths, tests_forbidden_now, workspace_fingerprint
from ohbuba.gitutil import SubprocessGit
from ohbuba.kernel import intent, intent_hooks
from ohbuba.safety.secrets import redact
from ohbuba.tools.shell_run import child_env, shell_argv

_log = logging.getLogger(__name__)

# 확인 상태는 세 가지뿐이다. 늘리지 않는다.
VERIFIED = "확인됨"
MODEL_ONLY = "모델 검사만 통과"
UNVERIFIED = "미확인"
STATUSES = (VERIFIED, MODEL_ONLY, UNVERIFIED)

# 평가 값
GOOD = "good"
BAD = "bad"
NEUTRAL = "neutral"
RATINGS = (GOOD, BAD, NEUTRAL)

# 설계서 표의 "아쉬워요" 이유 다섯 가지
BAD_REASONS = (
    "잘못 이해하거나 빠뜨림",
    "결과가 틀림",
    "방법이 나쁨",
    "느리거나 승인이 많음",
    "말투나 형식",
)

MAX_NOTE = 200
MAX_REASON = 240

_TEST_CMD = re.compile(
    r"(?:^|[\s;&|()])(?:python(?:\d+(?:\.\d+)?)?\s+-m\s+(?:pytest|unittest)"
    r"|pytest|unittest|npm\s+(?:run\s+)?test|yarn\s+test|pnpm\s+test"
    r"|go\s+test|cargo\s+test|make\s+test|jest|vitest|rspec|phpunit"
    r"|mvn\s+test|gradle\s+test|dotnet\s+test)(?:$|[\s;&|()])",
    re.IGNORECASE,
)
_BUILD_CMD = re.compile(
    r"(?:^|[\s;&|()])(?:tsc|cargo\s+(?:build|check)|go\s+build"
    r"|npm\s+run\s+build|yarn\s+build|pnpm\s+build|cmake|javac|gcc|g\+\+|clang"
    r"|python(?:\d+(?:\.\d+)?)?\s+-m\s+(?:py_compile|compileall)"
    r"|dotnet\s+build|gradle\s+build|mvn\s+compile|make(?:\s+build)?)(?:$|[\s;&|()])",
    re.IGNORECASE,
)
_SKIP_ADD = re.compile(
    r"@pytest\.mark\.skip\b|@pytest\.mark\.skipif\b|@pytest\.mark\.xfail\b"
    r"|pytest\.skip\s*\(|@unittest\.skip|unittest\.skip\b"
    r"|\b(?:it|test|describe)\.skip\s*\(|\bx(?:it|test|describe)\s*\("
    r"|\bt\.Skip\s*\(|#\[ignore\]",
)
_CODE_SUFFIXES = frozenset({
    ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".c", ".cc", ".cpp", ".h",
    ".go", ".rs", ".rb", ".sh", ".kt", ".swift", ".cs",
})
_NON_CHECKABLE_TYPES = frozenset({
    intent.TYPES.index("판단·검토"),
    intent.TYPES.index("글 가공"),
})
_COPY_IGNORE = shutil.ignore_patterns(".git", ".ohbuba", ".venv", "venv", "node_modules", "__pycache__")


def is_test_command(command: str) -> bool:
    return bool(command and _TEST_CMD.search(command))


def is_build_command(command: str) -> bool:
    return bool(command and not _TEST_CMD.search(command) and _BUILD_CMD.search(command))


def is_test_file(path: str) -> bool:
    rel = path.replace("\\", "/").lstrip("./")
    parts = rel.split("/")
    name = parts[-1].lower()
    if any(p.lower() in ("tests", "test", "__tests__", "spec", "specs") for p in parts[:-1]):
        return True
    if name.startswith("test_") and name.endswith(".py"):
        return True
    if name.endswith("_test.py") or name.endswith("_test.go"):
        return True
    if re.search(r"\.(?:test|spec)\.(?:js|ts|jsx|tsx|mjs|cjs)$", name):
        return True
    if name.endswith("test.java") or name.endswith("tests.cs"):
        return True
    return False


def is_common_test_file(path: str) -> bool:
    rel = path.replace("\\", "/").lstrip("./")
    parts = [p.lower() for p in rel.split("/")]
    name = parts[-1]
    if name in ("conftest.py", "pytest.ini", "tox.ini", "setup.cfg"):
        return True
    if re.match(r"^(?:jest|vitest)\.config\.", name):
        return True
    if is_test_file(rel):
        if any(p in ("helpers", "helper", "fixtures", "fixture", "common", "utils", "support", "shared") for p in parts):
            return True
        if any(tok in name for tok in ("helper", "fixture", "common", "conftest", "util", "support", "shared")):
            return True
        if name == "__init__.py":
            return True
    return False


@dataclass(frozen=True)
class ToolStep:
    seq: int
    tool: str
    kind: str  # edit | test | build | read | web | other
    ok: bool
    command: str = ""
    path: str = ""


@dataclass
class RunTrace:
    """실행(run) 동안 코드가 모은 도구 기록. 모델의 말은 넣지 않는다."""

    steps: list[ToolStep] = field(default_factory=list)
    last_edit_seq: int = 0
    last_test_ok_seq: int = 0
    last_test_fail_seq: int = 0
    last_build_ok_seq: int = 0
    last_test_command: str = ""
    test_commands_ok: list[str] = field(default_factory=list)
    file_reads: int = 0
    web_reads: int = 0
    edited_paths: list[str] = field(default_factory=list)
    last_test_ok_fingerprint: dict[str, str] | None = None

    def add(self, tool: str, kind: str, *, ok: bool, command: str = "", path: str = "") -> None:
        seq = len(self.steps) + 1
        self.steps.append(ToolStep(seq=seq, tool=tool, kind=kind, ok=ok, command=command, path=path))
        if kind == "edit" and ok:
            self.last_edit_seq = seq
            if path and path not in self.edited_paths:
                self.edited_paths.append(path)
        elif kind == "test":
            if ok:
                self.last_test_ok_seq = seq
                self.last_test_command = command
                if command and command not in self.test_commands_ok:
                    self.test_commands_ok.append(command)
            else:
                self.last_test_fail_seq = seq
        elif kind == "build" and ok:
            self.last_build_ok_seq = seq
        elif kind == "read" and ok:
            self.file_reads += 1
        elif kind == "web" and ok:
            self.web_reads += 1


@dataclass(frozen=True)
class TestDiffReport:
    __test__ = False
    changed_test_files: tuple[str, ...] = ()
    changed_code_files: tuple[str, ...] = ()
    changed_common_test_files: tuple[str, ...] = ()
    existing_test_modified: bool = False
    skip_added: bool = False
    common_test_changed: bool = False
    new_tests_only: bool = False
    diff_uncertain: bool = False  # git diff가 없어 기존 시험이 바뀌었는지 가릴 수 없음


_FROM_IMPORT = re.compile(r"^from\s+([\w.]+)\s+import\s+([\w ,]+)$")


def _extended_import(removed: str, added: list[str]) -> bool:
    """`from m import a` 줄이 같은 이름을 모두 남긴 채 이름만 늘었는가."""
    old = _FROM_IMPORT.match(removed)
    if not old:
        return False
    old_names = {n.strip() for n in old.group(2).split(",") if n.strip()}
    for line in added:
        new = _FROM_IMPORT.match(line)
        if not new or new.group(1) != old.group(1):
            continue
        new_names = [n.strip() for n in new.group(2).split(",") if n.strip()]
        bound = [n.split()[-1] for n in new_names]  # 같은 이름을 다른 것으로 덮으면 수정이다
        if old_names <= set(new_names) and len(bound) == len(set(bound)):
            return True
    return False


def _removed_lines(diff_text: str) -> list[tuple[str, str, list[str]]]:
    """(파일, 지운 줄, 같은 덩어리에 더한 줄들)."""
    out: list[tuple[str, str, list[str]]] = []
    current, removed, added = "", [], []
    for line in [*(diff_text or "").splitlines(), "diff --git end end"]:
        if line.startswith(("diff --git ", "@@ ")):
            out += [(current, r, added) for r in removed]
            removed, added = [], []
            if line.startswith("diff --git "):
                parts = line.split()
                current = parts[3].removeprefix("b/") if len(parts) >= 4 else ""
        elif line.startswith("-") and not line.startswith("---"):
            removed.append(line[1:].strip())
        elif line.startswith("+") and not line.startswith("+++"):
            added.append(line[1:].strip())
    return out


_NEW_DEF = re.compile(r"^(?:async\s+)?(?:def|class)\s+([A-Za-z]\w*)")


def new_names(diff_text: str, code_files: tuple[str, ...], new_files: tuple[str, ...], root: Path) -> list[str]:
    """고치기 전(기준 커밋)에는 없던 파이썬 최상위 함수·클래스 이름."""
    targets = {p for p in code_files if p.endswith(".py")}
    added: list[str] = []
    removed: set[str] = set()
    current = ""
    for line in (diff_text or "").splitlines():
        if line.startswith("diff --git "):
            parts = line.split()
            current = parts[3].removeprefix("b/") if len(parts) >= 4 else ""
        elif current in targets and line[:1] in "+-":
            found = _NEW_DEF.match(line[1:])
            if found and line[0] == "+":
                added.append(found.group(1))
            elif found:
                removed.add(found.group(1))
    for rel in targets.intersection(new_files):
        try:
            lines = (root / rel).read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        added += [m.group(1) for m in map(_NEW_DEF.match, lines) if m]
    return [n for n in dict.fromkeys(added) if n not in removed and n != "main"]


def names_at_run_start(workspace: Any) -> frozenset[str]:
    """앞선 실행이 작업 복사본에 이미 만든 이름. 이번 실행의 새 함수로 치지 않는다."""
    diff_text, _base, root, untracked = _git_diff_for_run(workspace)
    if root is None:
        return frozenset()
    files = tuple(line.split()[3].removeprefix("b/") for line in diff_text.splitlines()
                  if line.startswith("diff --git ") and len(line.split()) >= 4)
    return frozenset(new_names(diff_text, (*files, *untracked), untracked, root))


def untested_new_names(
    diff_text: str,
    code_files: tuple[str, ...],
    new_files: tuple[str, ...],
    root: Path | None,
    prior: frozenset[str] = frozenset(),
) -> tuple[str, ...]:
    """이번에 새로 생긴 이름 가운데 어떤 시험 파일에도 없는 것."""
    if root is None:
        return ()
    names = [n for n in new_names(diff_text, code_files, new_files, root) if n not in prior]
    if not names:
        return ()
    tests = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", ".ohbuba", ".venv", "venv", "node_modules", "__pycache__")]
        for name in files:
            path = Path(folder) / name
            if path.suffix == ".py" and is_test_file(path.relative_to(root).as_posix()):
                tests.append(path.read_text(encoding="utf-8", errors="ignore"))
    return tuple(n for n in names if not any(re.search(rf"\b{n}\b", text) for text in tests))


def classify_test_diff(
    diff_text: str,
    changed_paths: tuple[str, ...],
    *,
    diff_available: bool = True,
    known_new_files: tuple[str, ...] | frozenset[str] = (),
) -> TestDiffReport:
    """git diff와 변경 경로로 기존 시험 변경·건너뛰기 추가·공통 시험 코드 변경·새 시험 추가만을 가른다."""
    norm = tuple(p.replace("\\", "/").lstrip("./") for p in changed_paths if p)
    test_files = tuple(p for p in norm if is_test_file(p) or is_common_test_file(p))
    common_files = tuple(p for p in norm if is_common_test_file(p))
    code_files = tuple(
        p for p in norm
        if p not in test_files and Path(p).suffix.lower() in _CODE_SUFFIXES
    )
    if not test_files:
        return TestDiffReport(changed_code_files=code_files)

    existing_modified = False
    skip_added = False
    current_file = ""
    in_hunk = False
    diffed_files: set[str] = set()
    for file, removed, added in _removed_lines(diff_text):
        if is_test_file(file) or is_common_test_file(file):
            if removed and not removed.startswith(("#", "//")) and not _extended_import(removed, added):
                existing_modified = True

    for line in (diff_text or "").splitlines():
        if line.startswith("diff --git "):
            parts = line.split()
            b_part = parts[3] if len(parts) >= 4 else ""
            current_file = b_part[2:] if b_part.startswith("b/") else b_part
            if current_file:
                diffed_files.add(current_file.replace("\\", "/").lstrip("./"))
            in_hunk = False
            continue
        if not current_file or not (is_test_file(current_file) or is_common_test_file(current_file)):
            continue
        if line.startswith("deleted file mode "):
            existing_modified = True
        elif line.startswith("@@ "):
            in_hunk = True
        elif in_hunk:
            if line.startswith("+") and not line.startswith("+++"):
                body = line[1:]
                if _SKIP_ADD.search(body):
                    skip_added = True
                    existing_modified = True

    known_new = {p.replace("\\", "/").lstrip("./") for p in known_new_files if p}
    diff_uncertain = False
    for tf in test_files:
        if tf in diffed_files:
            continue
        if diff_available and tf in known_new:
            continue
        diff_uncertain = True
        break

    common_changed = bool(common_files)
    new_only = (
        bool(test_files)
        and not existing_modified
        and not skip_added
        and not common_changed
        and not diff_uncertain
    )
    return TestDiffReport(
        changed_test_files=test_files,
        changed_code_files=code_files,
        changed_common_test_files=common_files,
        existing_test_modified=existing_modified,
        skip_added=skip_added,
        common_test_changed=common_changed,
        new_tests_only=new_only,
        diff_uncertain=diff_uncertain,
    )


def _extract_test_targets(command: str) -> tuple[str, ...]:
    """명령에서 특정 시험 파일/경로 인자를 뽑는다. 없으면 전체 실행으로 본다."""
    tokens = re.findall(r"""[^\s'"]+|'[^']*'|"[^"]*" """, command)
    targets: list[str] = []
    skip_next = False
    for tok in tokens:
        t = tok.strip("'\"")
        if skip_next:
            skip_next = False
            continue
        if t in ("-k", "-m", "-c", "-o", "--rootdir", "--tb", "-p"):
            skip_next = True
            continue
        if t.startswith("-"):
            continue
        clean = t.split("::", 1)[0].replace("\\", "/")
        if is_test_file(clean) or clean.endswith((".py", ".js", ".ts", ".go", ".rs")):
            if clean not in ("python", "python3", "pytest", "unittest"):
                targets.append(clean)
    return tuple(targets)


def _code_stems(code_files: tuple[str, ...]) -> set[str]:
    stems: set[str] = set()
    for p in code_files:
        stem = Path(p).stem.lower()
        if stem and stem not in ("__init__", "index", "main", "mod"):
            stems.add(stem)
    return stems


_IMPORT_HOPS = 3  # 시험 파일에서 따라가는 import 깊이(2-hop 이상 포함)
_IMPORT_FILES = 64  # 한 판정에서 읽는 파일 수 상한
_READ_CHARS = 100_000
_SKIP_DIRS = frozenset({".git", ".ohbuba", ".venv", "venv", "node_modules", "__pycache__"})
_JS_SUFFIXES = (".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs")
_JS_SPEC = re.compile(
    r"""(?:\bimport\s*\(\s*|\brequire\s*\(\s*|\bfrom\s+|\bimport\s+)['"]([^'"\n]+)['"]"""
)
_PY_FROM_RE = re.compile(
    r"^[ \t]*from[ \t]+(\.*)([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)?[ \t]+import[ \t]+(\([^)]*\)|[^\n#]+)",
    re.M,
)
_PY_IMPORT_RE = re.compile(r"^[ \t]*import[ \t]+([^\n#]+)", re.M)


def _read_source(path: Path) -> str | None:
    try:
        with path.open("rb") as fh:
            data = fh.read(_READ_CHARS * 4)
    except OSError:
        return None
    return data.decode("utf-8", errors="ignore")[:_READ_CHARS]


def _inside(root: Path, path: Path) -> Path | None:
    """작업 공간 안의 실제 파일이면 정규화한 경로, 아니면 None."""
    try:
        real = path.resolve()
        rel = real.relative_to(root.resolve())
    except (OSError, ValueError, RuntimeError):
        return None
    if _SKIP_DIRS.intersection(rel.parts) or not real.is_file():
        return None
    return real


def _py_imports(text: str) -> list[tuple[int, str, tuple[str, ...]]]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return _py_imports_regex(text)
    found: list[tuple[int, str, tuple[str, ...]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [(0, alias.name, ()) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = tuple(a.name for a in node.names if a.name != "*")
            found.append((node.level or 0, node.module or "", names))
    return found


def _import_names(raw: str) -> tuple[str, ...]:
    names = []
    for part in raw.strip().strip("()").replace("\n", " ").split(","):
        name = part.strip().split(" as ")[0].strip()
        if name and name != "*" and name.isidentifier():
            names.append(name)
    return tuple(names)


def _py_imports_regex(text: str) -> list[tuple[int, str, tuple[str, ...]]]:
    found: list[tuple[int, str, tuple[str, ...]]] = []
    for dots, module, names in _PY_FROM_RE.findall(text):
        found.append((len(dots), module or "", _import_names(names)))
    for raw in _PY_IMPORT_RE.findall(text):
        for part in raw.split(","):
            name = part.strip().split(" as ")[0].strip()
            if name and all(p.isidentifier() for p in name.split(".")):
                found.append((0, name, ()))
    return found


def _py_module_files(base: Path, dotted: str) -> list[Path]:
    """dotted 모듈과 그 상위 패키지(__init__.py)의 후보 경로."""
    out: list[Path] = []
    cur = base
    for part in [p for p in dotted.split(".") if p]:
        cur = cur / part
        out.append(cur / "__init__.py")
        out.append(cur.with_name(cur.name + ".py"))
    return out


def _search_bases(root: Path, importer: Path) -> list[Path]:
    bases = [importer.parent, root, root / "src"]
    for parent in importer.parents:
        if parent == root:
            break
        bases.append(parent)
    return list(dict.fromkeys(bases))


def _py_targets(root: Path, importer: Path, imports: list[tuple[int, str, tuple[str, ...]]]) -> list[Path]:
    out: list[Path] = []
    for level, module, names in imports:
        if level:
            base = importer.parent
            for _ in range(level - 1):
                base = base.parent
            bases = [base]
        else:
            bases = _search_bases(root, importer)
        for base in bases:
            if module:
                out += _py_module_files(base, module)
                sub_base = base.joinpath(*module.split("."))
            else:
                sub_base = base
            for name in names:
                out += _py_module_files(sub_base, name)
    return out


def _js_targets(importer: Path, text: str) -> list[Path]:
    out: list[Path] = []
    for spec in _JS_SPEC.findall(text):
        if not spec.startswith("."):
            continue  # 외부 패키지·별칭은 따라가지 않는다
        raw = importer.parent / spec
        cands = [raw] if raw.suffix in _JS_SUFFIXES else []
        cands += [raw.with_name(raw.name + ext) for ext in _JS_SUFFIXES]
        cands += [raw / ("index" + ext) for ext in _JS_SUFFIXES]
        out += cands
    return out


def _reaches_changed(
    root: Path, start: Path, changed: tuple[str, ...], stems: set[str], budget: list[int],
) -> bool:
    """start에서 작업 공간 안 import를 제한된 깊이로 따라가 바뀐 파일에 닿는지 본다."""
    changed_norm = [c.replace("\\", "/").lstrip("./").lower() for c in changed]
    seen = {start}
    frontier = [start]
    for _hop in range(_IMPORT_HOPS):
        nxt: list[Path] = []
        for current in frontier:
            if budget[0] <= 0:
                return False
            budget[0] -= 1
            text = _read_source(current)
            if text is None:
                continue
            if current.suffix == ".py":
                cands = _py_targets(root, current, _py_imports(text))
            elif current.suffix in _JS_SUFFIXES:
                cands = _js_targets(current, text)
            else:
                continue
            for cand in cands:
                real = _inside(root, cand)
                if real is None or real in seen:
                    continue
                seen.add(real)
                rel = real.relative_to(root).as_posix().lower()
                if any(rel == c or rel.endswith("/" + c) or c.endswith("/" + rel) for c in changed_norm):
                    return True
                if real.stem.lower() in stems:
                    return True
                body = _read_source(real)
                if body is not None and any(re.search(rf"\b{re.escape(s)}\b", body.lower()) for s in stems):
                    return True
                nxt.append(real)
        frontier = nxt
        if not frontier:
            break
    return False


def assess_test_relevance(
    code_files: tuple[str, ...],
    test_commands: tuple[str, ...],
    root: Path | None = None,
) -> str:
    """바뀐 코드 파일과 돌린 시험 명령의 관계를 판정한다: not_needed | related | unrelated | unknown."""
    if not code_files:
        return "not_needed"
    if not test_commands:
        return "unknown"
    stems = _code_stems(code_files)
    all_targets: list[str] = []
    for cmd in test_commands:
        targets = _extract_test_targets(cmd)
        if not targets:
            return "related"  # 전체 시험 실행
        all_targets.extend(targets)
    if not stems:
        return "unknown"
    # 이름·경로 겹침 확인
    for target in all_targets:
        t_low = target.lower()
        if any(s in t_low for s in stems):
            return "related"
    # 대상 시험 파일을 읽을 수 있으면 바뀐 모듈 이름 참조 여부를 본다
    if root is not None:
        readable = 0
        for target in all_targets:
            p = root / target
            if p.is_file():
                readable += 1
                try:
                    text = p.read_text(encoding="utf-8", errors="ignore")[:100_000].lower()
                except OSError:
                    continue
                if any(re.search(rf"\b{re.escape(s)}\b", text) for s in stems):
                    return "related"
        if readable > 0:
            budget = [_IMPORT_FILES]
            for target in all_targets:
                start = _inside(root.resolve(), root / target)
                if start is not None and _reaches_changed(root.resolve(), start, code_files, stems, budget):
                    return "related"
            return "unrelated"
    return "unknown"


@dataclass(frozen=True)
class VerifyInput:
    """판정 함수 입력(도구 기록과 checks/ 결과만 받는다)."""

    type_id: int = 0
    done_source: str = ""  # "" | "사용자" | "기존 시험" | "모델"
    done_when: str = ""
    tools_used: bool = False
    checks_cleared: bool = False
    failed_check: str | None = None
    tests_passed_by_checks: int | None = None
    tests_unspecified: bool = False
    unverified_notes: tuple[str, ...] = ()
    last_edit_seq: int = 0
    last_test_ok_seq: int = 0
    last_test_fail_seq: int = 0
    last_build_ok_seq: int = 0
    file_reads: int = 0
    web_reads: int = 0
    test_diff: TestDiffReport = field(default_factory=TestDiffReport)
    test_relevance: str = "not_needed"  # not_needed | related | unrelated | unknown
    pre_edit_rerun_passed: bool | None = None  # 공통 시험 코드 변경 시 고치기 전 시험 재실행 결과
    ran_existing_tests: bool = True  # 새 시험만 더했을 때 기존 시험도 함께 돌렸는가
    changed_after_test: bool = False  # 시험 통과 시점 이후 작업 공간 파일 지문이 달라짐
    tests_forbidden: bool = False  # 이번 실행에서 사용자가 시험을 돌리지 말라고 함
    untested_names: tuple[str, ...] = ()  # 새로 만들었는데 어떤 시험도 부르지 않는 함수·클래스


@dataclass(frozen=True)
class VerifyResult:
    status: str  # VERIFIED | MODEL_ONLY | UNVERIFIED
    reason: str
    held: bool = False
    test_changed: bool = False
    has_code_check: bool = False


def judge_verification(inp: VerifyInput) -> VerifyResult:
    """도구 기록과 완료 검사 결과만으로 확인 상태(세 가지)와 까닭 한 줄을 정한다."""
    if inp.failed_check:
        return VerifyResult(UNVERIFIED, f"완료 검사 실패: {inp.failed_check[:120]}", has_code_check=True)

    if inp.unverified_notes:
        return VerifyResult(UNVERIFIED, inp.unverified_notes[0][:MAX_REASON], has_code_check=False)

    td = inp.test_diff
    has_code_edits = bool(td.changed_code_files) or bool(td.changed_test_files)
    # 코드가 수정되었거나 기존/사용자 시험 조건이 있는 경우
    if has_code_edits or inp.last_edit_seq > 0 or inp.changed_after_test:
        checkable = (
            bool(td.changed_code_files)
            or inp.done_source in ("사용자", "기존 시험")
            or bool(td.changed_test_files)
            or inp.changed_after_test
        )
        # 1) 마지막 수정 뒤에 통과한 시험이 있는가?
        ran_test_after_edit = (
            (inp.last_test_ok_seq > 0 and inp.last_test_ok_seq >= inp.last_edit_seq and not inp.changed_after_test)
            or (inp.tests_passed_by_checks is not None and inp.tests_passed_by_checks > 0)
        )
        ran_build_after_edit = (
            inp.last_build_ok_seq > 0
            and inp.last_build_ok_seq >= inp.last_edit_seq
            and not inp.changed_after_test
        )

        if not ran_test_after_edit:
            if inp.tests_forbidden:
                return VerifyResult(UNVERIFIED, "시험을 돌리지 말라고 하셔서 돌리지 않음, 직접 실행해 확인해 주세요", has_code_check=checkable)
            if ran_build_after_edit:
                return VerifyResult(UNVERIFIED, "빌드 통과, 동작 미확인", has_code_check=checkable)
            if inp.last_test_ok_seq > 0 and (inp.last_edit_seq > inp.last_test_ok_seq or inp.changed_after_test):
                return VerifyResult(UNVERIFIED, "마지막 수정 뒤에 시험을 돌리지 않음", has_code_check=checkable)
            if inp.tests_unspecified:
                return VerifyResult(UNVERIFIED, "시험 명령을 찾지 못해 동작 미확인, 직접 실행해 확인해 주세요", has_code_check=False)
            if not td.changed_code_files and not td.changed_test_files:
                # 문서·설정 파일 등 비코드 파일만 수정
                if inp.type_id in _NON_CHECKABLE_TYPES:
                    return VerifyResult(UNVERIFIED, "문서·글 품질은 코드로 확인할 수 없음, 직접 읽어 확인해 주세요", has_code_check=False)
                return VerifyResult(UNVERIFIED, "실행 시험 없음, 바뀐 파일을 직접 확인해 주세요", has_code_check=False)
            return VerifyResult(UNVERIFIED, "시험을 돌리지 않음, 직접 실행해 확인해 주세요", has_code_check=checkable)

        # 2) 관계없는 시험만 돌렸는가?
        if inp.test_relevance == "unrelated":
            return VerifyResult(
                UNVERIFIED, "바뀐 파일과 관계없는 시험만 돌림",
                test_changed=bool(td.changed_test_files), has_code_check=True,
            )

        if inp.untested_names:
            shown = ", ".join(inp.untested_names[:3]) + (" 등" if len(inp.untested_names) > 3 else "")
            return VerifyResult(
                UNVERIFIED, f"새로 만든 {shown}을(를) 부르는 시험이 없음, 직접 실행해 확인해 주세요",
                test_changed=bool(td.changed_test_files), has_code_check=True,
            )

        rel_suffix = " (바뀐 파일과 시험의 관계 모름)" if inp.test_relevance == "unknown" else ""

        # 3) 공통 시험 코드까지 바뀐 경우: 고치기 전 시험 재실행 통과 시에만 보류 해제
        if td.common_test_changed:
            if inp.pre_edit_rerun_passed is True:
                if inp.done_source == "모델":
                    return VerifyResult(
                        MODEL_ONLY, f"공통 시험 코드 변경됨(고치기 전 시험 통과), 모델이 만든 조건 기준{rel_suffix}",
                        held=False, test_changed=True, has_code_check=True,
                    )
                return VerifyResult(
                    VERIFIED, f"고치기 전 시험 재실행 통과{rel_suffix}",
                    held=False, test_changed=True, has_code_check=True,
                )
            why = "고치기 전 시험 실패" if inp.pre_edit_rerun_passed is False else "고치기 전 시험을 돌리지 못함"
            return VerifyResult(
                UNVERIFIED, f"시험도 바뀜(공통 시험 코드 변경, {why} — 보류){rel_suffix}",
                held=True, test_changed=True, has_code_check=True,
            )

        # 4) 기존 시험이 수정·삭제·건너뛰기 추가되었거나 변경 여부를 가릴 수 없는 경우: "시험도 바뀜" + 보류
        if td.existing_test_modified or td.skip_added or td.diff_uncertain:
            if td.skip_added:
                detail = "건너뛰기 추가"
            elif td.existing_test_modified:
                detail = "기존 시험 수정·삭제"
            else:
                detail = "기존 시험 변경 여부를 가릴 수 없음"
            return VerifyResult(
                UNVERIFIED, f"시험도 바뀜({detail} — 확인됨 보류){rel_suffix}",
                held=True, test_changed=True, has_code_check=True,
            )

        # 5) 새 시험을 더하기만 한 경우: 보류하지 않고 나눠 적는다
        if td.new_tests_only:
            if inp.done_source == "모델" or not inp.ran_existing_tests:
                return VerifyResult(
                    MODEL_ONLY, f"새 시험만 통과(모델 검사만 통과){rel_suffix}",
                    held=False, test_changed=True, has_code_check=True,
                )
            return VerifyResult(
                VERIFIED, f"기존 시험 확인됨 · 새 시험은 모델 검사만 통과{rel_suffix}",
                held=False, test_changed=True, has_code_check=True,
            )

        # 6) 모델이 만든 조건만 있는 경우: "확인됨" 금지!
        if inp.done_source == "모델":
            return VerifyResult(
                MODEL_ONLY, f"모델이 만든 조건·시험만 통과{rel_suffix}",
                has_code_check=True,
            )

        # 7) 기존 시험 통과 + 마지막 수정 뒤 실행 + 시험 변경 없음
        if inp.test_relevance == "unknown":
            return VerifyResult(
                VERIFIED, "시험 통과(바뀐 파일과 시험의 관계 모름)",
                has_code_check=True,
            )
        return VerifyResult(VERIFIED, "마지막 수정 뒤 기존 시험 통과", has_code_check=True)

    # ---- 코드 수정이 없는 경우 (조사, 검토, 글 가공, 바로 답, 읽기·실행)
    if inp.last_build_ok_seq > 0 and inp.last_test_ok_seq == 0:
        return VerifyResult(UNVERIFIED, "빌드 통과, 동작 미확인", has_code_check=True)

    if inp.last_test_ok_seq > 0:
        if inp.done_source == "모델":
            return VerifyResult(MODEL_ONLY, "모델이 만든 조건·시험만 통과", has_code_check=True)
        return VerifyResult(VERIFIED, "시험 실행 통과", has_code_check=True)

    if not inp.tools_used:
        return VerifyResult(UNVERIFIED, "도구로 확인하지 않음, 내용을 직접 확인해 주세요", has_code_check=False)

    sources = inp.web_reads + inp.file_reads
    if inp.type_id in _NON_CHECKABLE_TYPES:
        head = f"출처 {sources}곳을 열어 봄, " if sources else ""
        return VerifyResult(UNVERIFIED, f"{head}문체·품질은 미확인, 직접 읽어 확인해 주세요", has_code_check=False)

    if sources > 0 and inp.checks_cleared:
        if inp.done_source == "모델":
            return VerifyResult(MODEL_ONLY, f"출처 {sources}곳을 열어 봄(모델이 만든 조건 기준)", has_code_check=False)
        return VerifyResult(VERIFIED, f"출처 {sources}곳을 열어 봄", has_code_check=True)

    if sources > 0:
        return VerifyResult(UNVERIFIED, f"출처 {sources}곳을 열어 봄, 완료 조건 미확인", has_code_check=False)

    return VerifyResult(UNVERIFIED, "코드로 확인할 근거 없음, 결과를 직접 확인해 주세요", has_code_check=False)


# ------------------------------------------------------------------ 고치기 전 시험 다시 돌리기
def _git_untracked(git: SubprocessGit, repo_root: Path) -> tuple[str, ...]:
    status = git.run(["-c", "core.quotepath=false", "status", "--porcelain", "--untracked-files=all"], repo_root)
    if status.rc != 0:
        return ()
    out: list[str] = []
    for line in status.out.splitlines():
        if line.startswith("?? "):
            raw = line[3:].strip().strip('"').replace("\\", "/")
            if raw and raw not in out:
                out.append(raw)
    return tuple(out)


def _git_diff_for_run(workspace: Any) -> tuple[str, str | None, Path | None, tuple[str, ...]]:
    """(diff_text, base_commit, repo_root, untracked_files). git이 아니거나 실패하면 ('', None, None, ())."""
    wt = getattr(workspace, "worktree", None)
    git = SubprocessGit()
    if wt is not None:
        res = git.run(["diff", wt.base_commit, "--"], wt.path)
        return (res.out if res.rc == 0 else "", wt.base_commit, wt.path, _git_untracked(git, wt.path))
    root = getattr(workspace, "original_root", None)
    if root is None:
        return "", None, None, ()
    head = git.run(["rev-parse", "HEAD"], root)
    if head.rc != 0:
        return "", None, None, ()
    base = head.out.strip()
    res = git.run(["diff", base, "--"], root)
    return (res.out if res.rc == 0 else "", base, root, _git_untracked(git, root))



def _drop_escaping_symlinks(copy_root: Path) -> None:
    """복사본 밖(원본 포함)을 가리키는 심볼릭 링크를 지운다. 복사본 안의 상대 링크만 남긴다."""
    root = copy_root.resolve()
    for dirpath, dirnames, filenames in os.walk(copy_root, followlinks=False):
        base = Path(dirpath)
        for name in (*dirnames, *filenames):
            link = base / name
            if not link.is_symlink():
                continue
            try:
                target = Path(os.path.realpath(link))
                target.relative_to(root)
            except (OSError, ValueError):
                try:
                    link.unlink()
                except OSError:
                    pass


def rerun_pre_edit_tests(
    kernel: Any,
    run: Any,
    test_command: str,
    test_diff: TestDiffReport,
    *,
    base_commit: str | None,
    repo_root: Path | None,
) -> bool | None:
    """공통 시험 코드까지 바뀌었을 때만: 별도 임시 복사본에 고치기 전 시험 파일을 복원해
    모델이 돌린 것과 같은 시험 명령을 같은 승인 규칙(kernel._gate.review)으로 돌린다.
    승인 거절·git 없음·실행 불가 시 None(보류 유지)."""
    if not test_diff.common_test_changed or not test_command or not base_commit or repo_root is None:
        return None
    tool = kernel._tools.get("shell_run")
    if tool is None:
        return None
    # 새 승인 우회 경로 금지: 모델이 shell_run을 부를 때와 완전히 같은 게이트를 거친다.
    verdict = kernel._gate.review(
        tool, {"command": test_command}, kernel._env, run_id=run.run_id,
        user_texts=kernel._session.user_texts, model_note=kernel._model_note,
    )
    if not verdict.proceed:
        return None

    tmp_dir = Path(tempfile.mkdtemp(prefix="ohbuba-pretest-"))
    git = SubprocessGit()
    try:
        copy_root = tmp_dir / "work"
        child_tmp = tmp_dir / "tmp"
        child_tmp.mkdir(parents=True, exist_ok=True)
        shutil.copytree(repo_root, copy_root, ignore=_COPY_IGNORE, symlinks=True)
        _drop_escaping_symlinks(copy_root)
        for rel in test_diff.changed_test_files:
            dest = copy_root / rel
            shown = git.run(["show", f"{base_commit}:{rel}"], repo_root)
            if shown.rc == 0:
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.is_symlink():
                    dest.unlink()
                dest.write_text(shown.out, encoding="utf-8")
            elif dest.exists() or dest.is_symlink():
                dest.unlink()  # 고치기 전에는 없던 새 시험 파일은 제거
        timeout = max(5, int(getattr(kernel._config, "check_timeout_sec", 60)))
        argv = shell_argv(test_command)
        env = child_env(os.environ, child_tmp)
        proc = subprocess.Popen(
            argv,
            cwd=str(copy_root),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **proctree.group_kwargs(),
        )
        if proctree.communicate_bounded(proc, timeout) is None:
            return None
        return proc.returncode == 0
    except Exception as exc:  # noqa: BLE001 - 재실행 실패 시 보류로 둔다
        _log.debug("rerun_pre_edit_tests failed: %s", exc)
        return None
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ------------------------------------------------------------------ 저장(state.db)
SCHEMA = """
CREATE TABLE IF NOT EXISTS verify_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    conversation_id TEXT NOT NULL,
    item_id INTEGER NOT NULL DEFAULT 0,
    item_no INTEGER NOT NULL DEFAULT 0,
    type_id INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    held INTEGER NOT NULL DEFAULT 0,
    test_changed INTEGER NOT NULL DEFAULT 0,
    has_code_check INTEGER NOT NULL DEFAULT 0,
    knowhow_count INTEGER NOT NULL DEFAULT 0,
    ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS item_ratings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL,
    conversation_id TEXT NOT NULL DEFAULT '',
    item_id INTEGER NOT NULL DEFAULT 0,
    item_no INTEGER NOT NULL DEFAULT 0,
    type_id INTEGER NOT NULL DEFAULT 0,
    rating TEXT NOT NULL DEFAULT 'neutral',
    reasons TEXT NOT NULL DEFAULT '[]',
    note TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'button',
    ts REAL NOT NULL,
    UNIQUE(run_id, item_id)
);
"""


class VerifyStore:
    """기존 state.db에 새 표 둘만 더한다. 예전 DB는 그대로 열린다."""

    def __init__(self, db: Any) -> None:
        self._db = db
        db.executescript(SCHEMA)

    def save_results(self, run_id: int, conversation_id: str, rows: list[dict[str, Any]], ts: float) -> None:
        with self._db:
            self._db.execute("DELETE FROM verify_results WHERE run_id = ?", (run_id,))
            for row in rows:
                self._db.execute(
                    "INSERT INTO verify_results "
                    "(run_id, conversation_id, item_id, item_no, type_id, status, reason, held, test_changed, "
                    "has_code_check, knowhow_count, ts) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        run_id, conversation_id, int(row.get("item_id") or 0), int(row.get("item_no") or 0),
                        int(row.get("type_id") or 0), str(row["status"]),
                        redact(str(row.get("reason") or ""))[:MAX_REASON],
                        int(bool(row.get("held"))), int(bool(row.get("test_changed"))),
                        int(bool(row.get("has_code_check"))), int(row.get("knowhow_count") or 0), ts,
                    ),
                )

    def rate_item(
        self,
        run_id: int,
        item_id: int,
        rating: str,
        *,
        reasons: list[str] | tuple[str, ...] = (),
        note: str = "",
        source: str = "button",
        ts: float = 0.0,
        conversation_id: str = "",
        item_no: int = 0,
        type_id: int | None = None,
    ) -> dict[str, Any]:
        if rating not in RATINGS:
            raise ValueError(f"알 수 없는 평가 값: {rating}")
        clean_reasons = [r for r in reasons if r in BAD_REASONS] if rating == BAD else []
        clean_note = redact(" ".join(str(note or "").split()))[:MAX_NOTE] if rating == BAD else ""
        if type_id is None or not conversation_id:
            meta = self._db.execute(
                "SELECT conversation_id, item_no, type_id FROM verify_results WHERE run_id = ? AND item_id = ? LIMIT 1",
                (run_id, item_id),
            ).fetchone()
            if meta is not None:
                conversation_id = conversation_id or str(meta["conversation_id"])
                item_no = item_no or int(meta["item_no"])
                if type_id is None:
                    type_id = int(meta["type_id"])
        type_id = int(type_id or 0)
        with self._db:
            self._db.execute(
                "INSERT INTO item_ratings "
                "(run_id, conversation_id, item_id, item_no, type_id, rating, reasons, note, source, ts) "
                "VALUES (?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(run_id, item_id) DO UPDATE SET "
                "rating=excluded.rating, reasons=excluded.reasons, note=excluded.note, "
                "source=excluded.source, ts=excluded.ts, type_id=excluded.type_id",
                (run_id, conversation_id, item_id, item_no, type_id, rating,
                 json.dumps(clean_reasons, ensure_ascii=False), clean_note, source, ts),
            )
        return {
            "run_id": run_id, "item_id": item_id, "item_no": item_no, "type_id": type_id,
            "rating": rating, "reasons": clean_reasons, "note": clean_note, "source": source,
        }

    def rate_run(
        self,
        run_id: int,
        rating: str,
        *,
        reasons: list[str] | tuple[str, ...] = (),
        note: str = "",
        source: str = "command",
        ts: float = 0.0,
    ) -> list[dict[str, Any]]:
        """작업 전체를 평가할 때(/평가, 텔레그램 버튼): 이 실행의 모든 항목에 같은 값을 넣는다."""
        items = self._db.execute(
            "SELECT item_id, item_no, type_id, conversation_id FROM verify_results WHERE run_id = ? ORDER BY id",
            (run_id,),
        ).fetchall()
        if not items:
            # verify_results가 없어도 intent_items가 있으면 그 항목들에 넣는다
            try:
                intent_rows = self._db.execute(
                    "SELECT id, no, type, user_type, conversation_id FROM intent_items WHERE run_id = ? AND changed != '뺌' ORDER BY no",
                    (run_id,),
                ).fetchall()
            except Exception:  # noqa: BLE001
                intent_rows = []
            if intent_rows:
                items = [
                    {"item_id": r["id"], "item_no": r["no"],
                     "type_id": r["user_type"] if r["user_type"] is not None else r["type"],
                     "conversation_id": r["conversation_id"]}
                    for r in intent_rows
                ]
            else:
                items = [{"item_id": 0, "item_no": 0, "type_id": 0, "conversation_id": ""}]
        saved = []
        for row in items:
            saved.append(self.rate_item(
                run_id, int(row["item_id"]), rating, reasons=reasons, note=note, source=source, ts=ts,
                conversation_id=str(row["conversation_id"]), item_no=int(row["item_no"]), type_id=int(row["type_id"]),
            ))
        return saved

    def results_for_run(self, run_id: int) -> list[dict[str, Any]]:
        return [dict(r) for r in self._db.execute(
            "SELECT * FROM verify_results WHERE run_id = ? ORDER BY id", (run_id,),
        ).fetchall()]

    def ratings_for_run(self, run_id: int) -> list[dict[str, Any]]:
        out = []
        for r in self._db.execute("SELECT * FROM item_ratings WHERE run_id = ? ORDER BY id", (run_id,)).fetchall():
            d = dict(r)
            try:
                d["reasons"] = json.loads(d.get("reasons") or "[]")
            except ValueError:
                d["reasons"] = []
            out.append(d)
        return out

    def type_stats(self) -> dict[str, Any]:
        """유형별 건수, 확인 상태, 완료율(코드로 확인할 조건이 있는 항목만), 평가 집계."""
        rows = self._db.execute(
            "SELECT v.run_id, v.item_id, v.type_id, v.status, v.has_code_check, "
            "COALESCE(r.rating, 'neutral') AS rating, COALESCE(r.reasons, '[]') AS reasons "
            "FROM verify_results v "
            "LEFT JOIN item_ratings r ON r.run_id = v.run_id AND r.item_id = v.item_id"
        ).fetchall()
        buckets: dict[int, dict[str, Any]] = {}
        for row in rows:
            tid = int(row["type_id"])
            name = intent.TYPES[tid] if 0 <= tid < len(intent.TYPES) else f"유형#{tid}"
            b = buckets.setdefault(tid, {
                "type_id": tid, "type_name": name, "total": 0,
                "verified": 0, "model_only": 0, "unverified": 0,
                "checkable": 0, "checkable_verified": 0, "completion_rate": None,
                "good": 0, "bad": 0, "neutral": 0, "bad_reasons": {},
            })
            b["total"] += 1
            st = row["status"]
            if st == VERIFIED:
                b["verified"] += 1
            elif st == MODEL_ONLY:
                b["model_only"] += 1
            else:
                b["unverified"] += 1
            if row["has_code_check"]:
                b["checkable"] += 1
                if st == VERIFIED:
                    b["checkable_verified"] += 1
            rt = row["rating"]
            if rt == GOOD:
                b["good"] += 1
            elif rt == BAD:
                b["bad"] += 1
                try:
                    for why in json.loads(row["reasons"] or "[]"):
                        b["bad_reasons"][why] = b["bad_reasons"].get(why, 0) + 1
                except ValueError:
                    pass
            else:
                b["neutral"] += 1

        # verify_results 없이 /평가로만 남은 평가도 함께 보여 준다
        orphan_ratings = self._db.execute(
            "SELECT r.type_id, r.rating, r.reasons FROM item_ratings r "
            "LEFT JOIN verify_results v ON v.run_id = r.run_id AND v.item_id = r.item_id "
            "WHERE v.id IS NULL"
        ).fetchall()
        for row in orphan_ratings:
            tid = int(row["type_id"])
            name = intent.TYPES[tid] if 0 <= tid < len(intent.TYPES) else f"유형#{tid}"
            b = buckets.setdefault(tid, {
                "type_id": tid, "type_name": name, "total": 0,
                "verified": 0, "model_only": 0, "unverified": 0,
                "checkable": 0, "checkable_verified": 0, "completion_rate": None,
                "good": 0, "bad": 0, "neutral": 0, "bad_reasons": {},
            })
            b["total"] += 1
            b["unverified"] += 1
            rt = row["rating"]
            if rt == GOOD:
                b["good"] += 1
            elif rt == BAD:
                b["bad"] += 1
            else:
                b["neutral"] += 1

        items_out = []
        for tid in sorted(buckets):
            b = buckets[tid]
            if b["checkable"] > 0:
                b["completion_rate"] = round(b["checkable_verified"] / b["checkable"], 4)
            items_out.append(b)
        return {"types": items_out, "reasons": list(BAD_REASONS)}


# ------------------------------------------------------------------ 커널 연결
def enabled(kernel: Any) -> bool:
    return bool((kernel._config.raw.get("verify") or {}).get("enabled", True))


def store(kernel: Any) -> VerifyStore:
    if getattr(kernel, "_verify_store", None) is None:
        kernel._verify_store = VerifyStore(kernel._observer.db)
    return kernel._verify_store


def note_tool(
    run: Any,
    name: str,
    prepared: Any,
    result: Any,
    *,
    executed: bool,
    workspace_root: Path | None = None,
) -> None:
    """실행한 도구 호출을 run.verify에 기록한다(kernel/loop.py에서 한 줄로 부른다)."""
    if not executed or prepared is None:
        return
    trace: RunTrace = run.verify
    args = prepared.args or {}
    if name == "files_edit":
        trace.add(name, "edit", ok=bool(result.ok), path=str(args.get("path", "")))
    elif name == "shell_run":
        cmd = str(args.get("command", ""))
        if is_test_command(cmd):
            trace.add(name, "test", ok=bool(result.ok), command=cmd)
            if result.ok and workspace_root is not None:
                trace.last_test_ok_fingerprint = workspace_fingerprint(workspace_root)
        elif is_build_command(cmd):
            trace.add(name, "build", ok=bool(result.ok), command=cmd)
        else:
            trace.add(name, "other", ok=bool(result.ok), command=cmd)
    elif name == "files_read":
        trace.add(name, "read", ok=bool(result.ok), path=str(args.get("path", "")))
    elif name in ("web_fetch", "web_search"):
        trace.add(name, "web", ok=bool(result.ok), path=str(args.get("url", args.get("query", ""))))
    else:
        trace.add(name, "other", ok=bool(result.ok))


def finish_run(
    kernel: Any,
    run: Any,
    ending: Any,
    result_files: tuple[dict[str, str], ...],
    unverified_notes: tuple[str, ...],
) -> dict[str, Any] | None:
    """실행이 끝날 때 확인 상태를 판정·저장하고 답 아래 한 줄(footer)을 돌려준다.
    설정이 꺼져 있거나 오류/중단이면 None. 대화 문맥에는 절대 넣지 않는다."""
    if not enabled(kernel):
        return None
    if getattr(ending, "outcome", None) != "answer":
        return None
    try:
        return _finish_inner(kernel, run, ending, result_files, unverified_notes)
    except Exception as exc:  # noqa: BLE001 - 확인 상태 기록 실패가 답을 막지 않는다
        kernel._observer._log(f"확인 상태 기록 실패: {type(exc).__name__}")
        return None


def _finish_inner(
    kernel: Any,
    run: Any,
    ending: Any,
    result_files: tuple[dict[str, str], ...],
    unverified_notes: tuple[str, ...],
) -> dict[str, Any]:
    session = kernel._session
    trace: RunTrace = run.verify
    ws_root = session.workspace.primary if session.workspace.worktree is not None else session.workspace.original_root
    end_fp = workspace_fingerprint(ws_root)
    changed_after_test = False
    post_test_changed: list[str] = []
    if trace.last_test_ok_fingerprint is not None and end_fp is not None:
        diff_keys = sorted(
            p for p in (trace.last_test_ok_fingerprint.keys() | end_fp.keys())
            if trace.last_test_ok_fingerprint.get(p) != end_fp.get(p)
        )
        if diff_keys:
            changed_after_test = True
            post_test_changed = diff_keys

    diff_text, base_commit, repo_root, untracked_files = _git_diff_for_run(session.workspace)

    merged_changed: list[str] = []
    def _add_path(raw_path: str) -> None:
        norm = raw_path.replace("\\", "/").lstrip("./")
        if norm and norm not in merged_changed:
            merged_changed.append(norm)

    for p in run_changed_paths(session) or ():
        _add_path(p)
    for f in result_files:
        if f.get("path"):
            _add_path(f["path"])
    for p in trace.edited_paths:
        _add_path(p)
    for p in post_test_changed:
        _add_path(p)
    if base_commit is None and end_fp is not None:
        base_snap = getattr(session, "run_baseline", None)
        if isinstance(base_snap, dict):
            for p in sorted(base_snap.keys() | end_fp.keys()):
                if base_snap.get(p) != end_fp.get(p):
                    _add_path(p)

    changed = tuple(merged_changed)
    test_diff = classify_test_diff(
        diff_text,
        changed,
        diff_available=(base_commit is not None),
        known_new_files=untracked_files,
    )
    relevance = assess_test_relevance(test_diff.changed_code_files, tuple(trace.test_commands_ok), ws_root)

    pre_edit_ok: bool | None = None
    forbidden = tests_forbidden_now(session)
    untested = untested_new_names(diff_text, test_diff.changed_code_files, untracked_files, repo_root,
                                  getattr(session, "run_prior_names", frozenset()))
    if (test_diff.common_test_changed and trace.last_test_ok_seq > 0 and trace.last_test_command
            and not forbidden):
        pre_edit_ok = rerun_pre_edit_tests(
            kernel, run, trace.last_test_command, test_diff,
            base_commit=base_commit, repo_root=repo_root,
        )

    # 새 시험만 더했을 때 기존 시험도 함께 돌렸는지(전체 실행이거나 기존 시험 파일이 대상에 포함)
    ran_existing = True
    if test_diff.new_tests_only and trace.test_commands_ok:
        new_set = set(test_diff.changed_test_files)
        targeted_only_new = True
        for cmd in trace.test_commands_ok:
            targets = _extract_test_targets(cmd)
            if not targets or any(t not in new_set for t in targets):
                targeted_only_new = False
                break
        if targeted_only_new and getattr(session, "tests_passed", None) is None:
            ran_existing = False

    knowhow_count = sum(len(lines) for lines in run.knowhow_shown.shapes.values()) + len(run.link.added)
    live_items = intent_hooks.items(kernel).active() if intent_hooks.enabled(kernel) else []
    targets_list: list[dict[str, Any]] = []
    if live_items:
        for item in live_items:
            targets_list.append({
                "item_id": int(item.row_id or 0),
                "item_no": int(item.no),
                "goal": item.goal,
                "type_id": int(item.shown_type),
                "type_name": intent.TYPES[item.shown_type] if 0 <= item.shown_type < len(intent.TYPES) else "미정",
                "done_when": item.done_when,
                "done_source": item.done_source,
            })
    else:
        targets_list.append({
            "item_id": 0, "item_no": 1, "goal": "", "type_id": 0, "type_name": "미정",
            "done_when": "", "done_source": "",
        })

    rows: list[dict[str, Any]] = []
    for t in targets_list:
        res = judge_verification(VerifyInput(
            type_id=t["type_id"],
            done_source=t["done_source"],
            done_when=t["done_when"],
            tools_used=bool(ending.tools_used),
            checks_cleared=bool(ending.checks_cleared),
            failed_check=ending.failed_check,
            tests_passed_by_checks=getattr(session, "tests_passed", None),
            tests_unspecified=bool(getattr(session, "tests_unspecified", False)),
            unverified_notes=unverified_notes,
            last_edit_seq=trace.last_edit_seq,
            last_test_ok_seq=trace.last_test_ok_seq,
            last_test_fail_seq=trace.last_test_fail_seq,
            last_build_ok_seq=trace.last_build_ok_seq,
            file_reads=trace.file_reads,
            web_reads=trace.web_reads,
            test_diff=test_diff,
            test_relevance=relevance,
            pre_edit_rerun_passed=pre_edit_ok,
            ran_existing_tests=ran_existing,
            changed_after_test=changed_after_test,
            tests_forbidden=forbidden,
            untested_names=untested,
        ))
        rows.append({
            "item_id": t["item_id"],
            "item_no": t["item_no"],
            "goal": t["goal"],
            "type_id": t["type_id"],
            "type_name": t["type_name"],
            "status": res.status,
            "reason": res.reason,
            "held": res.held,
            "test_changed": res.test_changed,
            "has_code_check": res.has_code_check,
            "knowhow_count": knowhow_count,
            "rating": NEUTRAL,
            "reasons": [],
            "note": "",
        })

    now = kernel._clock.time()
    store(kernel).save_results(run.run_id, session.conversation_id, rows, now)
    return {
        "run_id": run.run_id,
        "knowhow_count": knowhow_count,
        "reasons": list(BAD_REASONS),
        "items": rows,
    }


def rate_item_api(kernel: Any, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """웹 버튼(POST /api/rating) 처리. 모델은 부를 수 없다."""
    if not isinstance(data, dict):
        return 400, {"error": "요청 형식이 맞지 않습니다"}
    run_id = data.get("run_id")
    item_id = data.get("item_id", 0)
    rating = str(data.get("rating") or "")
    if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0:
        return 400, {"error": "실행 번호(run_id)가 필요합니다"}
    if isinstance(item_id, bool) or not isinstance(item_id, int) or item_id < 0:
        return 400, {"error": "항목 번호(item_id)가 맞지 않습니다"}
    if rating not in RATINGS:
        return 400, {"error": "평가 값은 good, bad, neutral 중 하나여야 합니다"}
    reasons = data.get("reasons") if isinstance(data.get("reasons"), list) else []
    note = str(data.get("note") or "")
    saved = store(kernel).rate_item(
        run_id, item_id, rating, reasons=[str(r) for r in reasons], note=note,
        source="button", ts=kernel._clock.time(),
    )
    if rating in (GOOD, BAD):
        kernel._observer.set_success(run_id, rating == GOOD)
    return 200, {"ok": True, "saved": saved}


def rate_run_all(
    kernel: Any,
    run_id: int,
    rating: str,
    *,
    reasons: list[str] | tuple[str, ...] = (),
    note: str = "",
    source: str = "command",
) -> list[dict[str, Any]]:
    """/평가 명령과 텔레그램 버튼이 함께 쓰는 저장 함수. 모든 항목에 같은 값을 넣는다."""
    saved = store(kernel).rate_run(
        run_id, rating, reasons=reasons, note=note, source=source, ts=kernel._clock.time(),
    )
    if rating in (GOOD, BAD):
        kernel._observer.set_success(run_id, rating == GOOD)
    return saved


def type_stats_api(kernel: Any) -> dict[str, Any]:
    """유형별 화면(GET /api/type_stats) 데이터."""
    data = store(kernel).type_stats()
    if (kernel._config.raw.get("compare") or {}).get("enabled", False):  # 설정 번호가 다른 결과는 섞지 않는다
        from ohbuba.compare import signals

        data["methods"] = signals.by_method(kernel)
    return data
