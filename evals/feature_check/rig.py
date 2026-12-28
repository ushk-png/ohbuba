# ruff: noqa: I001 - 가져오는 순서에 뜻이 있다(evals/phase1 경로를 넣은 뒤에 가져온다)
"""기능 작동 확인의 실행 환경: evals/phase1의 하네스와 격리를 그대로 쓰고, 증거를 모으는 것만 더한다."""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "evals" / "phase1", ROOT / "tests"):
    sys.path.insert(0, str(_p))

import harness  # noqa: E402 - 가져올 때 실제 홈(로그인 위치)을 잡는다. 격리 환경에 들어가기 전이어야 한다
from gitrepo import make_repo  # noqa: E402

TOTAL_LIMIT = 5.0
_TOKEN: list[str] = []


def real_model() -> Any:
    """하네스의 실제 모델과 같되, 토큰은 처음 한 번(다른 스레드가 없을 때) 받아 메모리에만 둔다.

    하네스는 토큰을 읽는 동안 OHBUBA_HOME을 실제 홈으로 바꾼다. 여기서는 웹 서버와 감독 스레드가 함께 돌아,
    그 사이에 다른 스레드가 실제 ~/.ohbuba를 보지 않게 한다. 거부당했을 때(갱신)만 하네스의 길을 다시 탄다.
    """
    from ohbuba.models.xai import XaiModel

    inner = harness.real_model()

    def provider(force: bool) -> str:
        if force or not _TOKEN:
            _TOKEN[:] = [inner._token_provider(force)]
        return _TOKEN[0]

    return XaiModel(provider)


def fetch_token() -> None:
    real_model()._token_provider(False)

WORKSPACE = {
    "config.py": "TIMEOUT = 3\nRETRIES = 1\n",
    "server.py": "from config import TIMEOUT\n\n\ndef wait_seconds():\n    return TIMEOUT * 1\n",
    "util.py": "def add(a, b):\n    return a - b\n",
    "calc.py": "def total(values):\n    return sum(values)\n",
    "test_calc.py": "from calc import total\n\n\ndef test_total():\n    assert total([1, 2]) == 3\n",
    "memo.txt": "회의는 화요일 열 시\n발표 자료는 금요일까지\n커피 원두를 주문할 것\n",
    "todo.txt": "1. 화분에 물 주기\n2. 우산 말리기\n3. 책 반납\n",
    "old.bak": "지워도 되는 옛 백업\n",
    "logs/app.log": "INFO start\nERROR timeout after 3s\nINFO retry\nERROR timeout after 3s\n",
    "logs/app.log.1": "INFO old\n",
}


class Budget:
    """모든 시나리오에 걸친 누적 비용(홈마다 마지막으로 본 값)."""

    def __init__(self, limit: float = TOTAL_LIMIT) -> None:
        self.limit, self.homes, self.calls = limit, {}, {}

    def total(self) -> float:
        return sum(self.homes.values())

    def others(self, home: str) -> float:
        return sum(v for k, v in self.homes.items() if k != home)


class Recorder:
    """모델 앞에 끼워 요청, 고른 도구, 시각을 남긴다. before(번호, 요청)는 '작업 중에 온 말'을 만드는 데 쓴다."""

    def __init__(self, inner: Any) -> None:
        self.inner, self.log, self.before = inner, [], None

    def complete(self, request: Any) -> Any:
        row = {"purpose": request.purpose, "messages": json.loads(json.dumps(request.messages, default=str)),
               "tools": json.dumps(request.tools, sort_keys=True, default=str), "tool_calls": [], "start": time.time()}
        self.log.append(row)
        if self.before is not None:
            self.before(len(self.log), request)
        response = self.inner.complete(request)
        row["end"] = time.time()
        row["tool_calls"] = [(c.name, c.arguments) for c in (response.tool_calls or ())]
        return response


class Rig:
    """대화 하나. 같은 base를 다시 쓰면 같은 홈의 '새 대화'다."""

    def __init__(self, budget: Budget, base: Path, settings: dict[str, Any], model: Any, *,
                 files: dict[str, str] | None = None, rules: list[tuple[str, str]] | None = None) -> None:
        self.budget, self.base = budget, base
        self.ws = base / "ws"
        if not self.ws.exists():
            make_repo(self.ws, files or WORKSPACE)
        extra = yaml.safe_dump(settings, allow_unicode=True) if settings else ""
        inner = model if model is not None else real_model()
        self.recorder = Recorder(inner)
        home = str(base / "home")
        self.env = harness.Env(base, self.ws, time_min=10, cost_limit=TOTAL_LIMIT, total_limit=budget.limit,
                               prior_spend=lambda: budget.others(home), rules=rules or [], model=self.recorder,
                               config_extra=extra)
        self.env.gateway.midrun_wired = True
        self.env.gateway.midrun_apply = self.env.config.queue_midrun_apply
        self.kernel = self.env.kernel
        self.home = home

    def say(self, text: str) -> str:
        return self.env.say(text).text

    def rows(self, table: str) -> list[dict[str, Any]]:
        conn = self.kernel._observer.db
        return [dict(r) for r in conn.execute(f"SELECT * FROM {table}").fetchall()]  # noqa: S608 - 표 이름은 코드가 정한다

    def has_table(self, table: str) -> bool:
        return bool(self.kernel._observer.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())

    def table(self, table: str) -> list[dict[str, Any]]:
        return self.rows(table) if self.has_table(table) else []

    @property
    def root(self) -> Path:
        """모델이 일하는 곳. git 폴더에서는 첫 수정부터 작업 복사본이다(원본은 바뀌지 않는다)."""
        work = self.kernel._session.workspace.worktree
        return work.effective_root if work is not None else self.ws

    def copies(self) -> list[Path]:
        """원본과 모든 작업 복사본(예약 실행은 제 세션의 복사본을 쓴다)."""
        return [self.ws, *sorted((self.ws / ".ohbuba" / "worktrees").glob("*"))]

    def read(self, name: str) -> str | None:
        path = self.root / name
        return path.read_text(encoding="utf-8") if path.is_file() else None

    def snapshot(self) -> dict[str, str]:
        root, skip = self.root, {".git", ".ohbuba", "__pycache__", ".pytest_cache"}
        return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(root.rglob("*")) if p.is_file() and not skip & set(p.relative_to(root).parts)}

    def called(self, start: int = 0) -> list[tuple[str, str]]:
        """모델이 부른 도구(감독 호출 제외), 순서대로."""
        return [c for row in self.recorder.log[start:] if row["purpose"] != "supervisor" for c in row["tool_calls"]]

    def close(self) -> None:
        self.budget.homes[self.home] = self.env.spent()
        self.budget.calls[self.home] = len(self.env.calls())
        self.env.close()


def clean(text: str, base: Path) -> str:
    """결과 파일에 홈 경로와 임시 경로가 남지 않게 한다."""
    for path, mark in ((str(base.resolve()), "<tmp>"), (str(base), "<tmp>"), (str(harness.REAL_HOME.parent), "~")):
        text = text.replace(path, mark)
    return text


def remove(base: Path) -> None:
    shutil.rmtree(base, ignore_errors=True)
