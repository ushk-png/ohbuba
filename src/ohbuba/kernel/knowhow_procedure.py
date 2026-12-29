"""후보함의 [절차 초안 만들기]: 실행 기록으로 SKILL.md 초안을 한 번 만들어 스킬 검토에 올린다.

저장·검사는 스킬 초안과 같은 길(`write_draft` → `check`)이고, 승인은 지금처럼 스킬 검토에서 사용자만 한다.
"""

from __future__ import annotations

import platform
import re
from pathlib import Path
from typing import Any

from ohbuba.errors import ToolError
from ohbuba.kernel import knowhow_record
from ohbuba.skills.meta import NO_NOT_FOR
from ohbuba.skills.store import SKILL_FILE

PROMPT = Path(__file__).resolve().parent.parent / "prompts" / "knowhow_procedure_draft.md"
PURPOSE = "knowhow_procedure_draft"
REUSE_LINE = ("먼저 이 순서대로 적용하고 확인한다. 확인이 실패하거나 환경이 다르면 문서를 다시 찾고, "
              "달라진 점을 알려 이 스킬의 수정을 제안한다.")
SECTIONS = ("언제 쓰는가", "언제 쓰지 않는가", "순서", "막혔을 때", "확인 방법", "확인한 환경", "참고한 주소")


class Refused(Exception):
    pass


def environment() -> str:
    """명령을 실행한 이 컴퓨터의 OS. 모르면 빈 글."""
    if platform.system() == "Darwin":
        return f"macOS {platform.mac_ver()[0]}".strip()
    return f"{platform.system()} {platform.release()}".strip()


def _sections(body: str) -> dict[str, str]:
    out: dict[str, list[str]] = {}
    name = ""
    for line in body.split("\n"):
        if line.startswith("## "):
            name = line[3:].strip()
            out[name] = []
        elif name:
            out[name].append(line)
    return {k: "\n".join(v).strip() for k, v in out.items()}


def problems(text: str, meta: Any) -> list[str]:
    """본문에 반드시 있어야 하는 것과, 남아 있으면 안 되는 값."""
    out = []
    if knowhow_record.clean(text) != text:
        out.append("비밀, 홈 경로, 메일 주소, 주소 속 계정 정보나 물음표 뒤가 남아 있습니다")
    if meta is None:
        return out
    if not meta.not_for or meta.not_for == NO_NOT_FOR:
        out.append("not_for가 없습니다")
    parts = _sections(meta.body)
    out += [f"`## {name}` 내용이 없습니다" for name in SECTIONS if not parts.get(name)]
    steps = len(re.findall(r"(?m)^\d+\.\s+\S", parts.get("순서", "")))
    if not 3 <= steps <= 7:
        out.append(f"순서는 3~7단계여야 합니다(지금 {steps}단계)")
    if not any(step in parts.get("확인 방법", "") for step in meta.must):
        out.append("확인 방법 단계를 must에 같은 글로 지정해야 합니다")
    env = parts.get("확인한 환경", "")
    if env and not re.search(r"\d{4}-\d{2}-\d{2}|확인 안 됨", env):
        out.append("확인한 환경에 날짜(없으면 '확인 안 됨')가 없습니다")
    if REUSE_LINE not in " ".join(meta.body.split()):
        out.append("다시 쓰는 방법 문장이 없습니다")
    return out


def _unfence(answer: str) -> str:
    text = answer.strip()
    fenced = re.fullmatch(r"```[a-z]*\n(.*)\n```", text, re.DOTALL)
    return (fenced.group(1) if fenced else text).replace("\r\n", "\n").strip() + "\n"


def draft(kernel: Any, row: dict[str, Any], facts: list[str]) -> str:
    """초안을 만들어 검토 목록에 올리고 이름을 돌려준다. 걸리면 초안을 지우고 Refused."""
    from ohbuba.kernel import improve_flow

    store = kernel._skills.store
    if not store.settings.enabled:
        raise Refused("스킬 기능이 꺼져 있어 초안을 만들지 않았어요(skills.enabled).")
    lines = [*facts, f"작업한 날: {row.get('date') or '확인 안 됨'}", f"작업한 컴퓨터: {environment() or '확인 안 됨'}",
             *knowhow_record.material(kernel, row["run_id"])]
    try:
        answer = improve_flow.ask_once(kernel, knowhow_record.clean("\n".join(lines)), PROMPT, PURPOSE)
    except improve_flow.Refused as exc:
        raise Refused(str(exc)) from exc
    try:
        made = store.write_draft({SKILL_FILE: _unfence(answer)}, mode="new", requested=True)
    except ToolError as exc:
        raise Refused(f"초안을 만들지 못했어요: {exc.why}") from exc
    checked = store.check(made)
    bad = [*checked["problems"], *problems(made.files().get(SKILL_FILE, ""), checked["meta"])]
    if bad:
        store.remove_draft(made.id)
        raise Refused(f"초안이 검사를 통과하지 못했어요: {'; '.join(bad)}")
    return checked["meta"].name
