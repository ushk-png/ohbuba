"""요청 출처 판정(2-C A-3): 도구 호출이 "사용자가 요청한 작업"인가 "에이전트가 만든 작업"인가를 **글자 비교로만** 정한다.

한 곳에 모은 판정 모듈이다. 입력은 이번 작업의 사용자 메시지(사용자가 직접 입력한 부분)와 도구 호출뿐이고, 모델의 말
("사용자가 시켰다")은 보지 않는다. 비교에서 뺀다: 코드 블록(```), 인용(`>` 줄), 첨부 안내 블록, 웹 페이지, 도구 결과, 기억
(메시지 전용 필드만 입력으로 받으므로 뒤의 셋은 애초에 들어오지 않는다).

- 경로: 정규화하고 링크를 푼 실제 경로로, 메시지에 쓰인 경로와 같거나 그 안쪽일 때만(구성요소 단위, 대소문자는 OS별).
  비교는 선행 수정(Rev 2.9)의 `pathcheck.is_within` 하나를 그대로 쓴다.
- 셸: 메시지에 쓰인 명령 문자열이 호출한 명령의 앞부분(공백 토큰 단위)과 같을 때. 고위험 명령과, 파이프·`&&`·`;`·서브셸·
  변수 확장이 든 명령은 전체 문자열이 메시지에 그대로 있어야 한다(앞부분만 쓴 "rm 어떻게 써?"로 인정되지 않게).
- 애매하면 에이전트가 만든 작업이다(승인 쪽으로 기운다).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ohbuba.safety.pathcheck import is_within, real_path

USER = "사용자 요청"
AGENT = "에이전트가 만든 작업"
_ATTACH_MARK = re.compile(r"^\[첨부\]\s*$", re.MULTILINE)
_FENCE = re.compile(r"```.*?(?:```|\Z)", re.DOTALL)
_PUNCT = "\"'`()[]{}<>,;:!?“”‘’「」『』"
_TAIL_HANGUL = re.compile(r"^(.*?[^가-힣\s])[가-힣]+$")  # "logs/a.tmp를" → "logs/a.tmp"
_COMPOUND = re.compile(r"\|\||&&|[|;]|\$\(|`|\$\{|\$[A-Za-z_]|\n")
_DRIVE_PATH = re.compile(r"^[A-Za-z]:(/|$)")  # 정리한 Windows 모양 경로(`D:`, `D:/data`)


@dataclass(frozen=True)
class Origin:
    user: bool
    basis: str = ""  # 근거가 된 글자(요청 출처 판정 결과)

    @property
    def label(self) -> str:
        return USER if self.user else AGENT

    @property
    def text(self) -> str:
        """카드와 알림에 보이는 판정 결과 문구."""
        return f"{USER}(근거: “{self.basis}”)" if self.user else f"{AGENT}(사용자 메시지에 이 대상이 적혀 있지 않음)"


AGENT_MADE = Origin(False)


def user_text(message: str | None, *, exclude_code_blocks: bool = True) -> str:
    """판정에 쓸 글자: 첨부 안내 블록은 항상 빼고, 코드 블록·인용 줄은 설정에 따라 뺀다."""
    text = message or ""
    mark = _ATTACH_MARK.search(text)
    if mark:
        text = text[: mark.start()]
    if exclude_code_blocks:
        text = _FENCE.sub(" ", text)
        text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">"))
    return text


def _candidates(text: str) -> list[str]:
    """메시지에서 경로 후보를 뽑는다(공백으로 나눈 낱말, 따옴표·괄호·조사를 뗀 것까지)."""
    out: list[str] = []
    for word in text.split():
        cleaned = word.strip(_PUNCT)
        for form in (cleaned, _strip_particle(cleaned)):
            if form and form not in out:
                out.append(form)
    return out


def _strip_particle(word: str) -> str:
    found = _TAIL_HANGUL.match(word)
    return found.group(1) if found else word


def _too_broad(real: str, workspace: str) -> bool:
    """`/`, 홈, 작업 폴더 자신과 그 위쪽은 후보가 될 수 없다(모든 것을 인정하게 되므로).

    루트 바로 아래 한 단계(`/mnt`)도 너무 넓다. Windows 모양 경로는 드라이브 루트(`D:`)와 그 바로 아래(`D:/data`)가
    같은 경우다(어느 OS에서 판정해도 같다)."""
    home = real_path(Path.home())
    if real in ("", "/", "."):
        return True
    if _DRIVE_PATH.match(real):
        return real == home or is_within(workspace, real) or len(real[2:].strip("/").split("/")) <= 1
    return real == home or is_within(workspace, real) or len(real.strip("/").split("/")) <= 1 and real.startswith("/")


def _resolve(word: str, workspace: str) -> str | None:
    if not word or word in (".", "..", "~", "/"):
        return None
    expanded = os.path.expanduser(word) if word.startswith("~") else word
    full = expanded if (expanded.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", expanded)) else f"{workspace}/{expanded}"
    real = real_path(full)
    return None if _too_broad(real, workspace) else real


def path_basis(target: str, text: str, workspace: str) -> str | None:
    """target(도구가 다루는 경로)이 메시지에 쓰인 어떤 경로와 같거나 그 안쪽이면 그 글자, 아니면 None."""
    full = target if (target.startswith(("/", "~")) or re.match(r"^[A-Za-z]:[\\/]", target)) else f"{workspace}/{target}"
    full = os.path.expanduser(full) if full.startswith("~") else full
    real_target = real_path(full)
    for word in _candidates(text):
        resolved = _resolve(word, workspace)
        if resolved is not None and is_within(real_target, resolved):
            return word
    return None


def _norm(text: str) -> str:
    return " ".join(str(text).split())


def shell_basis(command: str, text: str, *, high_risk: bool) -> str | None:
    """메시지에 쓰인 명령 문자열이 호출한 명령의 앞부분(토큰 단위)과 같으면 그 글자."""
    called = _norm(command)
    message = _norm(text)
    if not called:
        return None
    if called in message:  # 전체 문자열이 그대로 적혀 있다
        return called
    if high_risk or _COMPOUND.search(command):
        return None
    tokens = called.split(" ")
    for k in range(len(tokens) - 1, 0, -1):  # 긴 앞부분부터
        prefix = " ".join(tokens[:k])
        if len(prefix) >= 3 and prefix in message:
            return prefix
    return None


def judge(tool: Any, args: dict[str, Any], message: str | None, *, workspace: str, high_risk: bool = False,
          exclude_code_blocks: bool = True, override: Origin | None = None) -> Origin:
    """도구 호출의 요청 출처. `override`는 도구가 직접 판정한 결과(예: 말 명령 도구가 확인한 인용)."""
    if override is not None:
        return override
    text = user_text(message, exclude_code_blocks=exclude_code_blocks)
    if not text.strip():
        return AGENT_MADE
    name = getattr(tool, "name", "")
    literal = getattr(tool, "origin_basis", None)
    if callable(literal):  # 사용자 도구: 도구 이름과 모든 경로 인자가 글자 그대로 있어야 한다
        basis = literal(args, text)
        return Origin(True, basis) if basis else AGENT_MADE
    # 파일 도구: 경로 하나
    for key in ("path", "file", "target"):
        value = args.get(key)
        if isinstance(value, str) and value.strip() and name in ("files_edit", "files_delete", "files_read", "files_search"):
            basis = path_basis(value, text, workspace)
            return Origin(True, basis) if basis else AGENT_MADE
    command_param = getattr(tool, "shell_command_param", None)
    if command_param:
        basis = shell_basis(str(args.get(command_param, "")), text, high_risk=high_risk)
        return Origin(True, basis) if basis else AGENT_MADE
    if name == "git_push":
        remote, branch = str(args.get("remote", "")).strip(), str(args.get("branch", "")).strip()
        words = {w for w in _candidates(text)}
        if remote and branch and remote in words and branch in words:
            return Origin(True, f"{remote} {branch}")
        return AGENT_MADE
    return AGENT_MADE
