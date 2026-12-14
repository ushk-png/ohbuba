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
