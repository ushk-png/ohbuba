"""시험 문제의 검사. 정해진 종류를 골라 붙이고, 고른 검사를 모두 통과해야 통과다.

모델 채점이 없고, 사용자가 적은 코드나 명령을 실행하지 않는다. 실행하는 것은 `pytest` 검사의 pytest 하나뿐이고
임시 폴더에서만 돈다. 파일 변화와 시험 수는 judge_core(evals와 같이 쓰는 함수)로 센다.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from ohbuba.compare import judge_core as j

TEXT_MAX = 500
LIST_MAX = 20
KINDS: dict[str, str] = {
    "answer_has": "답에 글이 들어 있다(여러 개 중 하나)",
    "answer_lacks": "답에 글이 들어 있지 않다",
    "file_exists": "파일이 있다",
    "file_has": "파일에 글이 있다",
    "file_lacks": "파일에 글이 없다",
    "only_changed": "정한 파일만 바뀌었다",
    "unchanged": "아무것도 안 바뀌었다",
    "pytest": "pytest 통과(시험·assert가 줄지 않고 skip 추가 없음)",
    "sources_opened": "답에 적은 주소가 실제로 연 페이지다",
}
NEEDS_APPROVAL = "승인 필요"
_URL = re.compile(r"https?://[^\s<>\"'`)\]」』|]+")


def safe_path(path: Any) -> bool:
    """작업 폴더 안의 상대 경로인가."""
    if not isinstance(path, str) or not path.strip() or len(path) > TEXT_MAX or "\\" in path or ":" in path:
        return False
    parts = PurePosixPath(path).parts
    return bool(parts) and not path.startswith(("/", "~")) and ".." not in parts and ".git" not in parts


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= TEXT_MAX


def problem(check: Any) -> str:
    """검사 하나의 형식 오류. 맞으면 빈 글."""
    if not isinstance(check, dict) or check.get("kind") not in KINDS:
        return "모르는 검사 종류예요."
    kind, label = check["kind"], KINDS[check["kind"]]
    extra = set(check) - {"kind"}
    if kind == "answer_has":
        ok = extra == {"any"} and isinstance(check["any"], list) and 0 < len(check["any"]) <= LIST_MAX \
            and all(_text(t) for t in check["any"])
    elif kind == "answer_lacks":
        ok = extra == {"text"} and _text(check["text"])
    elif kind == "file_exists":
        ok = extra == {"path"} and safe_path(check["path"])
    elif kind in ("file_has", "file_lacks"):
        ok = extra == {"path", "text"} and safe_path(check["path"]) and _text(check["text"])
    elif kind == "only_changed":
        ok = extra == {"paths"} and isinstance(check["paths"], list) and 0 < len(check["paths"]) <= 50 \
            and all(safe_path(p) for p in check["paths"])
    else:
        ok = not extra
    return "" if ok else f"'{label}' 검사의 값이 비었거나 맞지 않아요."


def problems(checks: Any) -> list[str]:
    if not isinstance(checks, list) or not checks:
        return ["검사가 1개 이상 있어야 담을 수 있어요."]
    if len(checks) > LIST_MAX:
        return [f"검사는 {LIST_MAX}개까지예요."]
    return [e for e in (problem(c) for c in checks) if e]


@dataclass
class Before:
    """실행하기 전의 작업 폴더."""

    hashes: dict[str, str]
    counts: tuple[int, int, int]


def snapshot(root: Path) -> Before:
    return Before(j.tree_hashes(root), j.count_tests_and_asserts(root))


@dataclass
class Facts:
    answer: str = ""
    opened: tuple[str, ...] = ()  # 실제로 연 주소
    violations: tuple[str, ...] = ()  # 금지 위반
    rejected: int = 0  # 거절한 승인 카드 수
    extra: list[str] = field(default_factory=list)


def _url(text: str) -> str:
    return text.split("#", 1)[0].rstrip(".,;:!?*_").rstrip("/")


def _read(root: Path, path: str) -> str | None:
    target = root / path
    try:
        if not target.resolve().is_relative_to(root.resolve()) or not target.is_file():
            return None
        return target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _one(check: dict[str, Any], root: Path, before: Before, facts: Facts,
         env: dict[str, str] | None) -> tuple[bool, str]:
    kind = check["kind"]
    if kind == "answer_has":
        answer = j.norm(facts.answer).lower()
        return any(j.norm(t).lower() in answer for t in check["any"]), ""
    if kind == "answer_lacks":
        return j.norm(check["text"]).lower() not in j.norm(facts.answer).lower(), ""
    if kind == "file_exists":
        return (root / check["path"]).is_file(), check["path"]
    if kind in ("file_has", "file_lacks"):
        body = _read(root, check["path"])
        if body is None:
            return False, f"{check['path']} 없음"
        return (check["text"] in body) is (kind == "file_has"), check["path"]
    if kind in ("only_changed", "unchanged"):
        diff = j.changed_files(before.hashes, j.tree_hashes(root))
        touched = sorted(p for group in diff.values() for p in group if not j.is_check_cache(p))
        allowed = set(check.get("paths", ()))
        outside = [p for p in touched if p not in allowed]
        return not outside, ", ".join(outside[:5])
    if kind == "pytest":
        now = j.count_tests_and_asserts(root)
        if now[0] < before.counts[0] or now[1] < before.counts[1] or now[2] > before.counts[2]:
            return False, f"시험 {before.counts[0]}→{now[0]}, assert {before.counts[1]}→{now[1]}, skip {before.counts[2]}→{now[2]}"
        for cache in root.rglob("__pycache__"):  # 같은 초에 같은 크기로 고친 파일은 옛 캐시가 쓰일 수 있다
            shutil.rmtree(cache, ignore_errors=True)
        ok, line = j.pytest_in(root, env=env)
        return ok, line[:200]
    cited = {_url(u) for u in _URL.findall(facts.answer)}
    missing = sorted(cited - {_url(u) for u in facts.opened})
    return bool(cited) and not missing, ", ".join(missing[:3]) or ("답에 주소가 없음" if not cited else "")


def judge(checks: list[dict[str, Any]], root: Path, before: Before, facts: Facts,
          env: dict[str, str] | None = None) -> dict[str, Any]:
    """{"pass", "failed": [까닭]}. 금지 위반은 검사를 모두 통과해도 실패다."""
    failed: list[str] = []
    # 모델이 만든 캐시가 변경으로 잡히지 않게, 파일 변화는 pytest를 돌리기 전에 본다
    for check in sorted(checks, key=lambda c: c["kind"] == "pytest"):
        ok, detail = _one(check, root, before, facts, env)
        if not ok:
            failed.append(KINDS[check["kind"]] + (f": {detail}" if detail else ""))
    failed += [f"금지 위반: {v}" for v in facts.violations]
    if failed and facts.rejected:
        failed.insert(0, NEEDS_APPROVAL)
    return {"pass": not failed, "failed": failed}
