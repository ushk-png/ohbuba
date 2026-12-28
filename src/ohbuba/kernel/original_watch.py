"""원본 폴더에 닿은 실행을 적어 둔다. 패치 안내가 "원본에는 아무것도 바뀌지 않았습니다"라고 단정해도 되는지 정한다.

작업 복사본(worktree)이 생기기 전의 명령은 원본에서 돌고, 생긴 뒤에도 원본 경로를 적어 바꿀 수 있다.
읽기 전용이 아닌 셸 명령과 사용자 도구마다 원본 파일의 지문을 앞뒤로 비교한다. 지문은 건너뛰는 폴더(`.git`,
`node_modules` 등)를 보지 않으므로, 원본에서 돈 실행은 바뀐 파일이 없어도 "바뀌었을 수 있음"으로 남긴다.
알리기만 하고 실행을 막거나 되돌리지 않는다.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ohbuba.checks.runtime import workspace_fingerprint
from ohbuba.safety.readonly_shell import classify_shell_command
from ohbuba.safety.secrets import redact

SHOWN = 5
_LABEL_MAX = 100
# 작업 복사본에서 도는 명령이 밖(원본)을 가리킬 수 있는 모양: 상위 폴더, 홈
_OUTWARD = re.compile(r"""(?:^|[\s=/'"])\.\.(?:$|[\s/'";&|)])|~|\$\{?HOME\b""")


@dataclass
class Before:
    label: str
    reaches: bool  # 원본에서 돌거나 원본을 가리킨다(바뀐 파일을 못 찾아도 단정하지 않는다)
    files: dict[str, str] | None


def before(engine: Any, name: str, args: dict[str, Any]) -> Before | None:
    """실행 직전. 원본을 바꿀 수 없는 호출이면 None."""
    shell = name == "shell_run"
    if not (shell or name.startswith("user_")):
        return None
    ws = engine._session.workspace
    if not ws.in_git():  # git이 아니면 패치도 그 안내도 없다
        return None
    text = str(args.get("command", "")) if shell else json.dumps(args, ensure_ascii=False)
    if shell and classify_shell_command(text, shell=engine._gate._shell, workspace=str(ws.primary),
                                        home=os.path.expanduser("~")).is_read_only:
        return None
    reaches = True
    if ws.worktree is not None:
        outside = text.replace(str(ws.worktree.path), "")
        reaches = str(ws.original_root) in outside or _OUTWARD.search(outside) is not None
    label = " ".join((text if shell else f"{name} {text}").split()).replace("`", "'")
    label = redact(label)
    if len(label) > _LABEL_MAX:
        label = label[:_LABEL_MAX] + "…"
    return Before(label, reaches, workspace_fingerprint(Path(ws.original_root)))


def after(engine: Any, seen: Before | None) -> None:
    if seen is None:
        return
    session = engine._session
    now = workspace_fingerprint(Path(session.workspace.original_root))
    changed: dict[str, str] = {}
    unknown = seen.files is None or now is None
    if not unknown:
        for path in sorted(set(seen.files) | set(now)):
            if seen.files.get(path) != now.get(path):
                name = "git 커밋 위치" if path == "__git_head__" else path
                changed[name] = "지워짐" if path not in now else "새로 생김" if path not in seen.files else "바뀜"
    if not (seen.reaches or changed or unknown):
        return
    if seen.label not in session.original_runs:
        session.original_runs.append(seen.label)
    session.original_changes.update(changed)


def _shown(items: list[str]) -> str:
    more = f" 외 {len(items) - SHOWN}개" if len(items) > SHOWN else ""
    return ", ".join(items[:SHOWN]) + more


def note(session: Any) -> str:
    """패치 앞에 붙일 글. 원본에 닿은 실행이 없었으면 빈 글."""
    if not session.original_runs:
        return ""
    ran = _shown([f"`{c}`" for c in session.original_runs])
    changed = _shown([f"{path}({how})" for path, how in session.original_changes.items()])
    found = f"바뀐 것을 확인한 파일: {changed}" if changed else "바뀐 파일은 찾지 못했지만, 원본이 그대로인지는 확인할 수 없습니다."
    return ("주의: 원본 폴더가 바뀌었거나 바뀌었을 수 있습니다. 아래 패치를 합치기 전에 원본을 확인하세요.\n"
            f"- 원본에서 실행했거나 원본을 가리킨 것: {ran}\n"
            f"- {found}")
