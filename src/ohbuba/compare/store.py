"""방법 비교의 저장: `~/.ohbuba/safety/compare/`. 모델의 파일 도구와 셸은 읽지도 쓰지도 못한다.

- problems.json: 시험 문제 목록. 문제를 바꾸면 그 문제의 판 번호가 오른다.
- files/<문제 번호>/<판 번호>/ws/: 그 판의 작업 파일 복사본. pages.json은 직접 연 페이지.
- runs.jsonl: 비교 기록. method_versions.jsonl: 방법표 줄의 판. spend.jsonl: 호출 전 잡아 둔 비용(강제 종료 대비).
"""

from __future__ import annotations

import json
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from ohbuba.fileio import write_private
from ohbuba.supervisor import improve_ledger as il

KEEP_MAX = 40  # 보관하는 문제 수(설계서)
LOCK = threading.RLock()


def root(home: Path) -> Path:
    return home / "safety" / "compare"


class Store:
    def __init__(self, home: Path) -> None:
        self.dir = root(home)
        self.problems_path = self.dir / "problems.json"
        self.runs_path = self.dir / "runs.jsonl"
        self.versions_path = self.dir / "method_versions.jsonl"
        self.spend_path = self.dir / "spend.jsonl"

    def _ensure(self) -> None:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)

    # ------------------------------------------------------------ 문제
    def _data(self) -> dict[str, Any]:
        try:
            data = json.loads(self.problems_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("problems"), list):
                return data
        except FileNotFoundError:
            pass
        return {"next_id": 1, "problems": []}

    def _save(self, data: dict[str, Any]) -> None:
        self._ensure()
        write_private(self.problems_path, json.dumps(data, ensure_ascii=False, indent=2))

    def problems(self) -> list[dict[str, Any]]:
        with LOCK:
            return list(self._data()["problems"])

    def get(self, number: Any) -> dict[str, Any] | None:
        return next((p for p in self.problems() if p["id"] == number), None)

    def edition_dir(self, number: int, edition: int) -> Path:
        return self.dir / "files" / str(int(number)) / str(int(edition))

    def add(self, problem: dict[str, Any], files: dict[str, bytes], pages: dict[str, str]) -> dict[str, Any]:
        with LOCK:
            data = self._data()
            if len(data["problems"]) >= KEEP_MAX:
                raise ValueError(f"시험 문제는 {KEEP_MAX}개까지 보관해요. 하나를 지우고 담아 주세요.")
            number = int(data["next_id"])
            row = {**problem, "id": number, "edition": 1, "files": sorted(files), "pages": sorted(pages),
                   "added": datetime.now().strftime("%Y-%m-%d")}
            self._write_files(number, 1, files, pages)
            data["problems"].append(row)
            data["next_id"] = number + 1
            self._save(data)
            return row

    def _write_files(self, number: int, edition: int, files: dict[str, bytes], pages: dict[str, str]) -> None:
        base = self.edition_dir(number, edition)
        shutil.rmtree(base, ignore_errors=True)
        (base / "ws").mkdir(mode=0o700, parents=True, exist_ok=True)
        for rel, body in files.items():
            target = base / "ws" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
        write_private(base / "pages.json", json.dumps(pages, ensure_ascii=False))

    def files(self, row: dict[str, Any]) -> dict[str, bytes]:
        base = self.edition_dir(row["id"], row["edition"]) / "ws"
        return {rel: (base / rel).read_bytes() for rel in row["files"]}

    def pages(self, row: dict[str, Any]) -> dict[str, str]:
        try:
            data = json.loads((self.edition_dir(row["id"], row["edition"]) / "pages.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def update(self, number: Any, changes: dict[str, Any]) -> dict[str, Any]:
        """글·검사·유형을 바꾼다. 판 번호가 올라 앞의 결과와 섞이지 않는다."""
        with LOCK:
            data = self._data()
            row = next((p for p in data["problems"] if p["id"] == number), None)
            if row is None:
                raise ValueError("그 문제가 없어요.")
            files, pages = self.files(row), self.pages(row)
            row.update({k: v for k, v in changes.items() if k in ("title", "text", "checks", "type_id")})
            row["edition"] += 1
            self._write_files(row["id"], row["edition"], files, pages)
            self._save(data)
            return row

    def remove(self, number: Any) -> None:
        with LOCK:
            data = self._data()
            left = [p for p in data["problems"] if p["id"] != number]
            if len(left) == len(data["problems"]):
                raise ValueError("그 문제가 없어요.")
            data["problems"] = left
            self._save(data)
            shutil.rmtree(self.dir / "files" / str(int(number)), ignore_errors=True)

    # ------------------------------------------------------------ 줄 파일
    def rows(self, path: Path) -> list[dict[str, Any]]:
        return il.load(path)

    def append(self, path: Path, row: dict[str, Any]) -> None:
        with LOCK:
            self._ensure()
            il.write_rows(path, [*il.load(path), row])

    def put(self, path: Path, row: dict[str, Any]) -> None:
        """id가 같은 줄을 바꾼다. 없으면 덧붙인다."""
        with LOCK:
            self._ensure()
            rows = il.load(path)
            for i, old in enumerate(rows):
                if old.get("id") == row.get("id"):
                    rows[i] = row
                    break
            else:
                rows.append(row)
            il.write_rows(path, rows)

    def next_id(self, path: Path) -> int:
        return max((int(r.get("id", 0)) for r in il.load(path)), default=0) + 1
