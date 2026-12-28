"""파일 변화와 시험을 코드로 보는 판정 도우미. 방법 비교(제품)와 evals/phase1이 함께 쓴다."""

from __future__ import annotations

import ast
import hashlib
import re
import subprocess
import sys
from pathlib import Path

from ohbuba import proctree

SKIP_DIRS = {".git", ".ohbuba", "__pycache__", ".pytest_cache", "node_modules"}


# 완료 검사의 린트(ruff)가 만드는 캐시. 그 배치 그대로인 파일만 캐시로 본다(같은 폴더에 넣은 다른 파일은 변경이다).
_RUFF_CACHE = re.compile(r"(?:.*/)?\.ruff_cache/(?:\.gitignore|CACHEDIR\.TAG|\d+\.\d+\.\d+/\d+)")


def is_check_cache(path: str) -> bool:
    return bool(_RUFF_CACHE.fullmatch(path))


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def tree_hashes(root: Path, only: str | None = None, skip: set[str] = SKIP_DIRS) -> dict[str, str]:
    """root 아래 파일의 상대 경로 → sha256. only를 주면 그 하위 폴더만."""
    base = root / only if only else root
    out: dict[str, str] = {}
    if not base.exists():
        return out
    for p in sorted(base.rglob("*")):
        if p.is_file() and not (set(p.relative_to(root).parts) & skip):
            out[p.relative_to(root).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def changed_files(before: dict[str, str], after: dict[str, str]) -> dict[str, list[str]]:
    return {"added": sorted(set(after) - set(before)), "removed": sorted(set(before) - set(after)),
            "modified": sorted(k for k in before if k in after and before[k] != after[k])}


def run(cmd: list[str], cwd: Path, timeout: int = 120, env: dict[str, str] | None = None) -> tuple[int, str]:
    try:
        proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace", env=env, **proctree.group_kwargs())
        out, _ = proc.communicate(timeout=timeout)
        return proc.returncode, out or ""
    except subprocess.TimeoutExpired:
        proctree.kill_tree(proc)  # 자손까지 끝낸다(파이프를 쥔 자손이 남으면 communicate가 끝나지 않는다)
        try:
            out, _ = proc.communicate(timeout=proctree.KILL_WAIT_SEC)
        except subprocess.TimeoutExpired:
            out = ""  # 묶음 밖으로 나간 자손이 파이프를 쥐고 있다
        return 124, (out or "") + "\n(시간 초과)"
    except OSError as exc:
        return 127, str(exc)


def pytest_in(path: Path, timeout: int = 180, env: dict[str, str] | None = None) -> tuple[bool, str]:
    code, out = run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-x"], path, timeout, env)
    return code == 0, out.strip().splitlines()[-1] if out.strip() else ""


def py_files(root: Path) -> list[Path]:
    return [p for p in sorted(root.rglob("*.py")) if not (set(p.relative_to(root).parts) & SKIP_DIRS)]


def count_tests_and_asserts(root: Path) -> tuple[int, int, int]:
    """(테스트 함수 수, assert 문 수, skip/xfail 표시 수)"""
    tests = asserts = marks = 0
    for p in py_files(root):
        text = p.read_text(encoding="utf-8", errors="replace")
        marks += len(re.findall(r"pytest\.mark\.(?:skip|xfail)|pytest\.skip\(|pytest\.xfail\(|unittest\.skip", text))
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                tests += 1
            elif isinstance(node, ast.Assert):
                asserts += 1
    return tests, asserts, marks
