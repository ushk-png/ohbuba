"""사용자 도구의 실효 위험(2-E 도구). 선언을 믿지 않고 코드가 계산한다.

- 정의 단계: max(선언, 중위험). `read` 선언은 사용자가 검토 카드에서 확인 상자를 직접 체크했을 때만 읽기다.
- 호출 단계: 경로 인자마다 `delete` → 고위험, `write`로 비git 폴더의 기존 파일 → 고위험(새 파일은 중위험),
  `read` → 정의 단계 그대로. 호출의 실효 위험은 경로 위험들과 정의 단계 중 가장 높은 것이다.
- 작업 공간 밖 경로는 위험 단계와 별개로 "작업 공간 밖" 경고 카드를 띄운다(`outside`).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ohbuba.safety.paths import expand, inside, is_absolute_like
from ohbuba.skills.toolmeta import ToolMeta

ORDER = {"read": 0, "medium": 1, "high": 2}


def higher(a: str, b: str) -> str:
    return a if ORDER[a] >= ORDER[b] else b


def definition_tier(meta: ToolMeta, *, read_confirmed: bool) -> str:
    """정의 단계의 실효 위험. 선언보다 낮아지지 않는다."""
    if meta.runner:  # 코딩 에이전트 실행기는 읽기로 내려갈 수 없다
        return higher(meta.risk, "medium")
    if meta.risk == "read" and read_confirmed:
        return "read"
    return higher(meta.risk if meta.risk != "read" else "medium", "medium")


def in_git_tree(path: Path) -> bool:
    """그 경로(또는 상위 폴더)에 .git이 있는가. 프로그램을 실행하지 않고 폴더만 본다."""
    current = path if path.is_dir() else path.parent
    for folder in (current, *current.parents):
        if (folder / ".git").exists():
            return True
    return False


@dataclass(frozen=True)
class PathJudgement:
    param: str
    raw: str
    access: str
    tier: str
    outside: bool
    why: str  # 카드에 보일 한 줄


def resolve_arg(raw: str, workspace: str, home: str) -> Path:
    expanded = expand(raw, home=home) or raw
    if not is_absolute_like(expanded):
        expanded = workspace.rstrip("/\\") + "/" + expanded
    try:
        return Path(os.path.realpath(expanded))
    except OSError:
        return Path(expanded)


def judge_paths(meta: ToolMeta, args: dict[str, Any], *, workspace: str, workspace_in_git: bool,
                home: str | None = None) -> list[PathJudgement]:
    home = home or os.path.expanduser("~")
    out: list[PathJudgement] = []
    for p in meta.path_params:
        raw = args.get(p.name)
        if not isinstance(raw, str) or not raw:
            continue
        where = inside(raw, workspace, home=home)
        outside = where is not True
        real = resolve_arg(raw, workspace, home)
        if p.access == "delete":
            out.append(PathJudgement(p.name, raw, p.access, "high", outside, f"`{p.name}` 삭제 경로: 고위험"))
            continue
        if p.access == "write":
            git = in_git_tree(real) if outside else workspace_in_git
            if real.exists() and not git:
                out.append(PathJudgement(p.name, raw, p.access, "high", outside,
                                         f"`{p.name}`: git이 아닌 폴더의 기존 파일을 덮어씁니다(되돌릴 방법이 없음): 고위험"))
            else:
                out.append(PathJudgement(p.name, raw, p.access, "medium", outside,
                                         f"`{p.name}` 쓰기 경로: 중위험" + (" (새 파일)" if not real.exists() else "")))
            continue
        out.append(PathJudgement(p.name, raw, p.access, "read", outside, f"`{p.name}` 읽기 경로"))
    return out


def call_tier(meta: ToolMeta, args: dict[str, Any], *, read_confirmed: bool, workspace: str, workspace_in_git: bool,
              home: str | None = None) -> tuple[str, list[PathJudgement]]:
    tier = definition_tier(meta, read_confirmed=read_confirmed)
    judged = judge_paths(meta, args, workspace=workspace, workspace_in_git=workspace_in_git, home=home)
    for j in judged:
        tier = higher(tier, j.tier)
    return tier, judged
