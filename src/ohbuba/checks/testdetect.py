"""작업 공간에서 테스트 명령을 알아낸다(사용자가 `/지시 테스트`로 지정하지 않았을 때만 쓴다)."""

from __future__ import annotations

import json
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TestCommand:
    __test__ = False  # pytest가 시험 클래스로 오인하지 않게

    argv: tuple[str, ...]
    label: str  # 사용자에게 보이는 명령
    cwd: str = ""  # 작업 공간 기준 하위 폴더(비어 있으면 작업 공간 루트)


def _has_pytest_config(root: Path) -> bool:
    for name in ("pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml"):
        path = root / name
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if name == "pytest.ini" or "pytest" in text:
            return True
    return False


def _has_python_tests(root: Path) -> bool:
    if (root / "tests").is_dir():
        return True
    try:
        return any(root.glob("test_*.py")) or any(root.glob("*_test.py"))
    except OSError:
        return False


def detect_test_command(root: Path) -> TestCommand | None:
    """감지 순서: Python(pytest), Node(npm test), Rust(cargo test), Go(go test). 없으면 None."""
    if _has_pytest_config(root) or _has_python_tests(root):
        return TestCommand((sys.executable, "-m", "pytest", "-q", "--tb=line"), "python -m pytest")
    package = root / "package.json"
    if package.is_file():
        try:
            data = json.loads(package.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            data = {}
        scripts = data.get("scripts") if isinstance(data, dict) else None
        if isinstance(scripts, dict) and scripts.get("test"):
            return TestCommand((shutil.which("npm") or "npm", "test"), "npm test")
    if (root / "Cargo.toml").is_file():
        return TestCommand((shutil.which("cargo") or "cargo", "test"), "cargo test")
    if (root / "go.mod").is_file():
        return TestCommand((shutil.which("go") or "go", "test", "./..."), "go test ./...")
    return None


def pytest_command_for(root: Path, changed: tuple[str, ...]) -> TestCommand | None:
    """바뀐 파일의 언어와 위치로 완료 검사 pytest 명령을 정한다.

    - 파이썬 파일이 바뀌지 않았으면 제안하지 않는다.
    - 바뀐 파이썬 파일이 속한 가장 가까운 폴더에 자체 테스트(tests/, test_*.py, *_test.py)가 있으면 그 폴더 기준.
      하위 폴더의 파일인데 그 위 어디에도(루트 전까지) 자체 테스트가 없으면 루트 테스트를 제안하지 않는다.
    """
    py_files = [path for path in changed if path.endswith(".py")]
    if not py_files:
        return None
    folders: set[str] = set()
    for rel in py_files:
        start = (root / rel).parent
        folder = start
        found: Path | None = None
        while True:
            if _has_python_tests(folder) or _has_pytest_config(folder):
                found = folder
                break
            if folder.resolve() == root.resolve() or root.resolve() not in folder.resolve().parents:
                break
            folder = folder.parent
        if found is None:
            return None
        if found.resolve() == root.resolve() and start.resolve() != root.resolve():
            return None  # 하위 폴더의 파일에는 저장소 루트 기준 테스트를 제안하지 않는다
        folders.add(found.resolve().relative_to(root.resolve()).as_posix())
    if len(folders) != 1:
        return None  # 서로 다른 프로젝트의 파일이 섞였으면 한 명령으로 정하지 않는다
    sub = folders.pop()
    argv = (sys.executable, "-m", "pytest", "-q", "--tb=line")
    if sub in ("", "."):
        return TestCommand(argv, "python -m pytest")
    return TestCommand(argv, f"python -m pytest ({sub} 폴더에서)", sub)
