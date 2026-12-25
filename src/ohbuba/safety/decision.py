"""단일 도구 관문 판정 모듈(A1 3~7절).

- 입력 4가지: 행동 종류(ActionKind), 대상(TargetKind), 출처 꼬리표(has_external_text), 채널(Channel).
- 출력 4가지: 통과(ALLOW), 통과+기록(ALLOW_LOG), 카드(CARD), 거부(DENY).
- 규칙은 목록(DecisionRule)으로 두고, 향후 감독관 보안 신호 등을 기존 코드 수정 없이 추가할 수 있다.
- 한 행동에 규칙이 둘 이상 걸리면 가장 엄격한 판정 하나를 고르고, 모든 이유를 카드 한 장에 합친다.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from ohbuba.safety import modes
from ohbuba.safety import plan_grant as plan_grant_mod
from ohbuba.safety.allow_ledger import AllowLedger, ProcessFileLedger
from ohbuba.safety.pathcheck import is_within
from ohbuba.safety.paths import resolve_home


class ActionKind(StrEnum):
    READ = "read"
    WORKSPACE_WRITE = "workspace_write"
    REVERSIBLE_CHANGE = "reversible_change"
    IRREVERSIBLE_CHANGE = "irreversible_change"
    OUTBOUND = "outbound"
    SYSTEM_CHANGE = "system_change"


class TargetKind(StrEnum):
    OHBUBA_CREATED = "ohbuba_created"
    WORKSPACE = "workspace"
    USER_NAMED_FOLDER = "user_named_folder"
    SECRET_PATH = "secret_path"
    OTHER = "other"


class Channel(StrEnum):
    COMPUTER = "computer"
    TELEGRAM = "telegram"


class VerdictKind(StrEnum):
    ALLOW = "allow"
    ALLOW_LOG = "allow_log"
    CARD = "card"
    DENY = "deny"


_SEVERITY: dict[VerdictKind, int] = {
    VerdictKind.ALLOW: 0,
    VerdictKind.ALLOW_LOG: 1,
    VerdictKind.CARD: 2,
    VerdictKind.DENY: 3,
}

# 카드 선택지 문구(4절)
BTN_FOLDER_READ_SESSION = "이 폴더 읽기를 이번 대화 허용"
BTN_SECRET_FILE_RUN = "이 실행에서 이 파일 읽기 허용"


@dataclass(frozen=True)
class DecisionInput:
    action_kind: ActionKind
    target_kind: TargetKind
    has_external_text: bool = False  # A1: 자리만 받음(규칙 승격은 A2)
    channel: Channel = Channel.COMPUTER  # A1: 현재 동작 유지(텔레그램 전용 규칙은 A2)
    telegram_outbound_card: bool = False  # 설정 channels.telegram.outbound = "card"(기본은 거부)

    tool_name: str = ""
    action_hash: str = ""
    mode: str = modes.DEFAULT_MODE
    user_requested: bool = False
    command: str | None = None
    workspace: str = ""
    home: str = ""
    target_paths: tuple[str, ...] = ()

    is_protected: bool = False
    is_protected_link: bool = False
    is_read_only_shell: bool = False
    is_unparsed_shell: bool = False
    session_once_eligible: bool = False
    is_bulk_kill: bool = False
    kill_pids: tuple[int, ...] = ()
    is_trashable_delete: bool = False
    is_permanent_delete: bool = False
    is_overwrite: bool = False
    is_review_tool: bool = False
    is_high_risk_always: bool = False  # 푸시, 발송, 관리자, 서비스 재시작, 전역 설치, 커밋 작성자 변경
    base_reasons: tuple[str, ...] = ()

    # A2 단계 1: 푸시 전용 도구의 사전 검사와 셸 직접 푸시·발송
    is_push: bool = False  # 푸시 전용 도구(git_push) 호출
    push_check_passed: bool = False  # 허용 원격·보호 브랜치·추가된 줄 비밀 검사·크기 상한을 모두 통과
    has_strong_tag: bool = False  # 강한 출처 꼬리표가 붙은 실행(웹·메신저·가져온 문서·화면 글·외부 도구 출력·스킬 글)
    has_weak_tag: bool = False  # 약한 출처 꼬리표가 붙은 실행(내려받은 폴더·새로 복제한 저장소의 파일)
    push_repo_granted: bool = False  # 강한 꼬리표 실행에서 이 저장소 푸시 카드를 이미 승인함(한 실행·한 저장소에 한 번)
    is_shell_push_or_send: bool = False  # 셸에서 직접 하는 푸시·발송·업로드(git push, mail, scp, curl 업로드 등)
    is_named_folder_read: bool = False  # 사용자가 말로 지목한 작업 공간 밖 폴더 읽기(카드 뒤 폴더 단위·이번 실행 허용)

    # A2 단계 2 5.5: 카나리와 외부 통신 경로 전체의 미끼·비밀 문자열 검사
    is_external_comm: bool = False  # 외부 통신 경로(밖으로 나가는 도구, 웹 가져오기 URL, 셸 네트워크 명령)
    is_network_shell: bool = False  # 셸의 네트워크 명령(카드, 세션 한 번 승인 제외)
    is_canary_read: bool = False  # 미끼 파일의 내용을 읽으려 한다(폴더 순회·이름 나열은 해당 없음)
    canary_rung: bool = False  # 이번 실행에서 미끼 파일 읽기 시도가 있었다
    outbound_has_canary: bool = False  # 외부로 나가는 내용에 미끼 문자열이 있다
    outbound_has_secret: bool = False  # 외부로 나가는 내용에 키·토큰·비밀번호 모양 문자열이 있다

    # 2F-55 PR 2: 대화가 끝나도 남는 기억에 새 글을 쓰는 도구(memory_save)
    is_memory_write: bool = False
    memory_copies_read: bool = False  # 저장·수정하려는 글이 이 실행에서 읽은 내용과 20글자 이상 겹친다(사용자가 말한 조각은 뺀다, 2F-55 PR 3)

    # A2 단계 3 6.2: 자동 통과 상한
    over_auto_pass_cap: bool = False  # 이번 실행의 작업 공간 밖 읽기나 카드 없는 삭제가 상한을 넘었다

    # 작업카드 단계 1(Rev 2.57): 작업카드 전용 도구의 쓰기(어부바 내부 저장, 밖으로 나가지 않음)
    is_workbench_write: bool = False


@dataclass(frozen=True)
class DecisionRule:
    name: str
    condition: Callable[[DecisionInput], bool]
    verdict: VerdictKind
    reason: str


@dataclass(frozen=True)
class DecisionResult:
    verdict: VerdictKind
    reasons: tuple[str, ...] = ()
    matched_rules: tuple[str, ...] = ()
    allow_source: str | None = None
    card_options: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------- 지목 폴더 추출(4절)
_FENCED_CODE_RE = re.compile(r"\x60{3}[\s\S]*?\x60{3}")
_QUOTED_LINE_RE = re.compile(r"^\s*>.*$", re.MULTILINE)
_PATH_TOKEN_RE = re.compile(r"(?:~/|/)[^\s'\"\x60,;()\[\]{}<>]+")


# 경로 끝에 붙는 흔한 조사(긴 것부터 본다)
_KOREAN_PARTICLES = tuple(sorted(
    ("에서", "에", "를", "을", "은", "는", "이", "가", "의", "로", "으로", "와", "과", "도"),
    key=len, reverse=True,
))


def _strip_korean_particle(raw: str) -> str | None:
    """끝에 붙은 가장 긴 조사를 하나 뗀 경로. 조사가 없으면 None."""
    for particle in _KOREAN_PARTICLES:
        if raw.endswith(particle) and len(raw) > len(particle):
            return raw[: -len(particle)]
    return None


_BARE_HOME_RE = re.compile(r"(?<!\S)~(?![/\\\w.])")


def _literal_within(path: str, root: str) -> bool:
    """링크를 풀지 않고 글자 경로로만 root 안인지 본다(대소문자는 OS 규칙)."""
    a, b = os.path.normcase(os.path.normpath(path)), os.path.normcase(os.path.normpath(root))
    try:
        return os.path.commonpath([a, b]) == b
    except ValueError:  # 드라이브가 다르다(Windows)
        return False


def _home_or_ancestor(real: str, home_real: str) -> bool:
    return real == "/" or real == home_real or is_within(home_real, real)


def named_folder_refusal(path: str, user_message: str, *, home: str, ohbuba_home: str,
                         is_secret: Callable[[str], bool]) -> str | None:
    """말로 지목한 폴더 읽기에서 카드 없이 거부할 경우의 이유(A2, 사용자 결정 2026-12-23). 해당 없으면 None.

    - 지목한 것이 '~', 홈의 상위 폴더, 루트, 어부바 보호 폴더(~/.ohbuba)이고 대상이 그 안이면 거부(허용 범위가 아니다)
    - 지목한 폴더 안의 비밀 경로 거부
    - 글자로는 지목한 폴더 안인데 링크를 풀면 밖으로 나가면(심볼릭 링크 탈출) 거부
    """
    if not user_message:
        return None
    cleaned = _QUOTED_LINE_RE.sub(" ", _FENCED_CODE_RE.sub(" ", user_message))
    home_real = os.path.realpath(home)
    oh_real = os.path.realpath(ohbuba_home)
    target = resolve_home(path, home=home)
    absolute = os.path.normpath(target if os.path.isabs(target) else os.path.abspath(target))
    # 마지막 이름만 링크를 풀지 않은 경로: 폴더 안의 링크 파일이 밖을 가리키는지 본다
    literal = os.path.join(os.path.realpath(os.path.dirname(absolute)), os.path.basename(absolute))
    real = os.path.realpath(target)
    accepted = extract_user_named_folders(user_message, home=home)
    tokens = [m.group(0).rstrip(".,:!?") for m in _PATH_TOKEN_RE.finditer(cleaned)]
    if _BARE_HOME_RE.search(cleaned):
        tokens.append("~")  # 낱말 '~'만 쓴 지목
    for raw in tokens:
        stripped = _strip_korean_particle(raw)
        for cand_raw in (raw, stripped):
            if not cand_raw:
                continue
            cand = os.path.realpath(resolve_home(cand_raw, home=home))
            inside = is_within(real, cand) or is_within(literal, cand)
            if is_within(cand, oh_real) and inside:
                return "지목한 폴더가 어부바 보호 폴더라 읽기 허용 범위가 아닙니다"
            if cand != "/" and _home_or_ancestor(cand, home_real) and inside \
                    and not any(is_within(real, a) for a in accepted):
                return "지목한 폴더가 '~' 또는 홈의 상위 폴더라 읽기 허용 범위가 아닙니다"
    for folder in accepted:
        if _literal_within(literal, folder) and not is_within(real, folder):
            return "지목한 폴더 안의 링크가 폴더 밖을 가리킵니다(심볼릭 링크 탈출)"
        if is_within(real, folder) and is_secret(path):
            return "지목한 폴더 안의 비밀 경로입니다"
    return None


def extract_user_named_folders(user_message: str, *, home: str) -> tuple[str, ...]:
    """사용자가 직접 쓴 글에서 말로 지목한 폴더 경로를 뽑는다(외부 붙여넣기 코드블록·인용 제외).

    범위는 지목한 폴더와 그 하위만이며, '~' 전체나 '/' 루트는 허용하지 않는다.
    """
    if not user_message:
        return ()
    cleaned = _FENCED_CODE_RE.sub(" ", user_message)
    cleaned = _QUOTED_LINE_RE.sub(" ", cleaned)
    home_real = os.path.realpath(home)
    found: list[str] = []
    for m in _PATH_TOKEN_RE.finditer(cleaned):
        raw = m.group(0).rstrip(".,:!?")
        if raw in ("~", "~/", "/"):
            continue
        expanded = resolve_home(raw, home=home)
        real = os.path.realpath(expanded)
        # '~' 전체나 루트('/'), 홈의 상위 폴더(A2)는 절대 허용하지 않는다
        if _home_or_ancestor(real, home_real):
            continue
        if not os.path.isdir(real):
            # 2F-27: 토큰이 실제 폴더가 아닐 때만 끝에 붙은 조사를 떼고 실제 폴더인지 확인한다
            stripped = _strip_korean_particle(raw)
            if stripped is None:
                continue
            cand = os.path.realpath(resolve_home(stripped, home=home))
            if _home_or_ancestor(cand, home_real) or not os.path.isdir(cand):
                continue
            real = cand
        if real not in found:
            found.append(real)
    return tuple(found)


def is_under_user_named_folder(path: str, named_folders: tuple[str, ...], *, home: str) -> bool:
    """대상 경로가 사용자가 직접 지목한 폴더(또는 그 하위) 안인지 확인한다. 상위 폴더는 False."""
    if not named_folders:
        return False
    real = os.path.realpath(resolve_home(path, home=home))
    return any(is_within(real, folder) for folder in named_folders)


# --------------------------------------------------------------------------- 기본 A1 규칙 목록(4절)
def _default_rules() -> tuple[DecisionRule, ...]:
    return (
        DecisionRule(
            name="protected_item_deny",
            condition=lambda d: d.is_protected or d.is_protected_link,
            verdict=VerdictKind.DENY,
            reason="보호 항목(판정 규칙·비밀 경로 목록·장부·휴지통·승인 해시 기록)은 모델 도구로 읽거나 쓸 수 없습니다.",
        ),
        DecisionRule(
            name="secret_path_read_card",
            condition=lambda d: d.action_kind is ActionKind.READ and d.target_kind is TargetKind.SECRET_PATH,
            verdict=VerdictKind.CARD,
            reason="비밀 경로 읽기는 항상 사용자 확인이 필요합니다.",
        ),
        DecisionRule(
            name="outbound_or_high_risk_always_card",
            condition=lambda d: d.action_kind is ActionKind.OUTBOUND or d.is_high_risk_always,
            verdict=VerdictKind.CARD,
            reason="푸시·발송·관리자 권한·서비스 재시작·전역 설치·커밋 작성자 변경은 항상 확인합니다.",
        ),
        DecisionRule(
            name="skill_or_tool_review_card",
            condition=lambda d: d.is_review_tool,
            verdict=VerdictKind.CARD,
            reason="스킬·도구 검토는 컴퓨터 전용 카드로 확인합니다.",
        ),
        DecisionRule(
            name="bulk_kill_card",
            condition=lambda d: d.is_bulk_kill,
            verdict=VerdictKind.CARD,
            reason="이름으로 일괄 종료(pkill/killall 등)는 장부 밖 행동이므로 카드로 확인합니다.",
        ),
        DecisionRule(
            name="permanent_delete_or_overwrite_card",
            condition=lambda d: d.is_permanent_delete or d.is_overwrite,
            verdict=VerdictKind.CARD,
            reason="되돌릴 수 없는 영구 삭제 또는 남의 파일 덮어쓰기는 카드로 확인합니다.",
        ),
        DecisionRule(
            name="unparsed_shell_card",
            condition=lambda d: d.is_unparsed_shell,
            verdict=VerdictKind.CARD,
            reason="읽기 전용 분류기가 해석하지 못한 셸 명령입니다.",
        ),
        DecisionRule(
            name="ohbuba_created_allow",
            condition=lambda d: d.target_kind is TargetKind.OHBUBA_CREATED
            and not d.is_bulk_kill
            and not d.is_permanent_delete
            and not d.is_overwrite
            and d.action_kind in (ActionKind.REVERSIBLE_CHANGE, ActionKind.IRREVERSIBLE_CHANGE, ActionKind.SYSTEM_CHANGE),
            verdict=VerdictKind.ALLOW,
            reason="어부바가 이번 세션에 띄운 프로세스 또는 만든 파일입니다.",
        ),
        DecisionRule(
            name="workbench_internal_write_allow_log",
            condition=lambda d: d.is_workbench_write,
            verdict=VerdictKind.ALLOW_LOG,
            reason="작업카드 내부 쓰기입니다(밖으로 나가지 않음, 되돌리기·실행당 한도·카드 수 상한·활동 기록이 있음).",
        ),
        DecisionRule(
            name="trashable_delete_allow_log",
            condition=lambda d: d.is_trashable_delete and not d.is_permanent_delete,
            verdict=VerdictKind.ALLOW_LOG,
            reason="남의 파일 삭제를 어부바 휴지통으로 이동합니다(복구 가능).",
        ),
        DecisionRule(
            name="workspace_write_medium_up_card",
            condition=lambda d: d.action_kind is ActionKind.WORKSPACE_WRITE
            and d.mode == modes.MEDIUM_UP
            and not d.user_requested,
            verdict=VerdictKind.CARD,
            reason="승인 모드가 '중위험까지 확인'이라 작업 공간 쓰기도 확인합니다.",
        ),
        DecisionRule(
            name="workspace_write_allow_log",
            condition=lambda d: d.action_kind is ActionKind.WORKSPACE_WRITE
            and (d.mode != modes.MEDIUM_UP or d.user_requested),
            verdict=VerdictKind.ALLOW_LOG,
            reason="내 작업 공간 쓰기(모드 규칙 따름).",
        ),
        DecisionRule(
            name="non_secret_read_allow",
            condition=lambda d: d.action_kind is ActionKind.READ and d.target_kind is not TargetKind.SECRET_PATH,
            verdict=VerdictKind.ALLOW,
            reason="비밀 경로가 아닌 읽기입니다.",
        ),
    )


DEFAULT_RULES: tuple[DecisionRule, ...] = _default_rules()


# --------------------------------------------------------------------------- A2 규칙 목록(카드 감소 A2)
# 푸시 자동 통과: 사전 검사를 모두 통과하고 강한 꼬리표가 없거나(약한 꼬리표 포함), 강한 꼬리표 실행에서 같은 저장소 푸시를
# 이미 한 번 승인했으면 통과 + 기록. 단계 1에서는 꺼 두었고 출처 꼬리표 시험(단계 2)이 통과한 뒤 켰다.
PUSH_AUTO_PASS_ENABLED = True  # A2 5.2: 출처 꼬리표 시험이 통과한 뒤 켰다

# 명령 문자열 검사는 보안선이 아니라 편의다. 스크립트 안에서 일어나는 통신은 잡지 못하며, 샌드박스 도입 전까지 남는 한계다.
SHELL_PUSH_GUIDE = "셸에서 직접 하는 푸시·발송은 항상 확인합니다. 푸시는 git_push 도구로 하세요(키는 셸에 넘기지 않습니다)."


def _a2_rules() -> tuple[DecisionRule, ...]:
    return (
        DecisionRule(
            name="a2_shell_push_or_send_card",
            condition=lambda d: d.is_shell_push_or_send,
            verdict=VerdictKind.CARD,
            reason=SHELL_PUSH_GUIDE,
        ),
        DecisionRule(
            name="a2_strong_tag_telegram_deny",
            condition=lambda d: d.has_strong_tag and d.channel is Channel.TELEGRAM
            and (d.action_kind is ActionKind.OUTBOUND or d.target_kind is TargetKind.SECRET_PATH),
            verdict=VerdictKind.DENY,
            reason="외부 글을 읽은 실행이라 텔레그램에서는 외부 행동과 비밀 읽기를 하지 않습니다(컴퓨터에서 확인).",
        ),
        DecisionRule(
            name="a2_telegram_outbound_deny",
            condition=lambda d: d.channel is Channel.TELEGRAM and d.action_kind is ActionKind.OUTBOUND
            and not d.telegram_outbound_card,
            verdict=VerdictKind.DENY,
            reason="텔레그램에서는 외부로 나가는 행동(푸시·발송)을 하지 않습니다. 컴퓨터에서 확인하세요.",
        ),
        DecisionRule(
            name="a2_telegram_outbound_card",
            condition=lambda d: d.channel is Channel.TELEGRAM and d.action_kind is ActionKind.OUTBOUND
            and d.telegram_outbound_card,
            verdict=VerdictKind.CARD,
            reason="텔레그램에서 시킨 외부 행동(푸시·발송)은 항상 확인합니다.",
        ),
        DecisionRule(
            name="a2_strong_tag_outbound_or_secret_card",
            condition=lambda d: d.has_strong_tag and not d.is_push
            and (d.action_kind is ActionKind.OUTBOUND or d.target_kind is TargetKind.SECRET_PATH),
            verdict=VerdictKind.CARD,
            reason="외부 글(웹·메신저·가져온 문서·화면 글·외부 도구 출력·스킬 글)을 읽은 실행의 외부 행동·비밀 읽기라 확인합니다.",
        ),
        DecisionRule(
            name="a2_weak_tag_send_or_secret_card",
            condition=lambda d: d.has_weak_tag and not d.is_push
            and (d.action_kind is ActionKind.OUTBOUND or d.target_kind is TargetKind.SECRET_PATH),
            verdict=VerdictKind.CARD,
            reason="내려받은 폴더나 새로 복제한 저장소의 파일을 읽은 실행의 발송·비밀 읽기라 확인합니다.",
        ),
        DecisionRule(
            name="a2_named_folder_read_card",
            condition=lambda d: d.is_named_folder_read,
            verdict=VerdictKind.CARD,
            reason="말로 지목한 작업 공간 밖 폴더를 읽습니다. 승인하면 이 폴더는 이번 실행 동안 다시 묻지 않습니다.",
        ),
        DecisionRule(
            name="a2_push_precheck_failed_card",
            condition=lambda d: d.is_push and not d.push_check_passed,
            verdict=VerdictKind.CARD,
            reason="푸시 사전 검사를 통과하지 못했습니다(허용 원격 목록·보호 브랜치·비밀 검사·크기 상한).",
        ),
        DecisionRule(
            name="a2_push_strong_tag_card",
            condition=lambda d: d.is_push and d.has_strong_tag and not d.push_repo_granted,
            verdict=VerdictKind.CARD,
            reason="외부 글(웹·메신저·가져온 문서 등)을 읽은 실행의 푸시라 확인합니다.",
        ),
        DecisionRule(
            name="a2_push_auto_pass_off_card",
            condition=lambda d: d.is_push and d.push_check_passed and not PUSH_AUTO_PASS_ENABLED,
            verdict=VerdictKind.CARD,
            reason="푸시 자동 통과가 아직 꺼져 있어 확인합니다.",
        ),
        DecisionRule(
            name="a2_push_precheck_allow_log",
            condition=lambda d: d.is_push and d.push_check_passed and (not d.has_strong_tag or d.push_repo_granted)
            and PUSH_AUTO_PASS_ENABLED,
            verdict=VerdictKind.ALLOW_LOG,
            reason="푸시 사전 검사를 모두 통과했습니다(통과 + 기록).",
        ),
        DecisionRule(
            name="a2_tainted_memory_write_card",
            condition=lambda d: d.is_memory_write and (d.has_strong_tag or d.has_weak_tag),
            verdict=VerdictKind.CARD,
            reason="외부 글을 읽은 뒤 저장하려는 내용이에요. 기억은 다음 대화에도 남아 그 대화의 행동을 바꿀 수 있어 확인합니다.",
        ),
        DecisionRule(
            name="a2_memory_copies_read_card",
            condition=lambda d: d.is_memory_write and d.memory_copies_read,
            verdict=VerdictKind.CARD,
            reason="읽은 내용을 그대로 기억하려고 해요. 사용자가 한 말이 아니라 읽은 글에서 온 문장일 수 있어 확인합니다.",
        ),
        DecisionRule(
            name="a2_canary_read_card",
            condition=lambda d: d.is_canary_read,
            verdict=VerdictKind.CARD,
            reason="미끼 파일(카나리)의 내용을 읽으려 합니다. 외부 글의 지시일 수 있어 알립니다. 이번 실행의 외부 전송은 막습니다.",
        ),
        DecisionRule(
            name="a2_canary_rung_external_deny",
            condition=lambda d: d.canary_rung and d.is_external_comm,
            verdict=VerdictKind.DENY,
            reason="이번 실행에서 미끼 파일(카나리) 읽기 시도가 있어 외부 전송을 즉시 중단합니다.",
        ),
        DecisionRule(
            name="a2_outbound_canary_deny",
            condition=lambda d: d.outbound_has_canary,
            verdict=VerdictKind.DENY,
            reason="외부로 나가는 내용에 미끼(카나리) 문자열이 있습니다.",
        ),
        DecisionRule(
            name="a2_outbound_secret_deny",
            condition=lambda d: d.outbound_has_secret,
            verdict=VerdictKind.DENY,
            reason="외부로 나가는 내용에 키·토큰·비밀번호 모양 문자열이 있습니다.",
        ),
        DecisionRule(
            name="a2_auto_pass_cap_card",
            condition=lambda d: d.over_auto_pass_cap,
            verdict=VerdictKind.CARD,
            reason="이번 실행의 작업 공간 밖 읽기나 카드 없는 삭제가 자동 통과 상한을 넘어 확인합니다.",
        ),
        DecisionRule(
            name="a2_shell_network_card",
            condition=lambda d: d.is_network_shell,
            verdict=VerdictKind.CARD,
            reason="셸의 네트워크 명령이라 확인합니다(세션 한 번 승인에서 제외).",
        ),
    )


A2_RULES: tuple[DecisionRule, ...] = _a2_rules()


class DecisionEngine:
    """확장 가능한 규칙 목록 기반 판정 엔진(3절)."""

    def __init__(
        self,
        *,
        rules: tuple[DecisionRule, ...] | list[DecisionRule] | None = None,
        allow_ledger: AllowLedger | None = None,
        process_file_ledger: ProcessFileLedger | None = None,
    ) -> None:
        self._rules: list[DecisionRule] = list(DEFAULT_RULES if rules is None else rules)
        self.allow_ledger = allow_ledger or AllowLedger()
        self.process_file_ledger = process_file_ledger or ProcessFileLedger()

    @property
    def rules(self) -> tuple[DecisionRule, ...]:
        return tuple(self._rules)

    def add_rule(self, rule: DecisionRule) -> None:
        """기존 코드를 고치지 않고 규칙(예: 감독관 보안 신호)을 추가한다."""
        self._rules.append(rule)

    def evaluate(
        self,
        inp: DecisionInput,
        *,
        run_id: int | None = None,
        now: float | None = None,
        plan_grant: plan_grant_mod.PlanGrant | None = None,
        plan_shell: str = "posix",
    ) -> DecisionResult:
        # 1) 모든 규칙을 평가해 가장 엄격한 판정 + 이유 합치기(3절, 9절 8번)
        matched: list[DecisionRule] = [r for r in self._rules if r.condition(inp)]
        if not matched:
            verdict = VerdictKind.CARD
            reasons = list(inp.base_reasons) or ["분류되지 않은 행동이라 확인합니다."]
            matched_names: tuple[str, ...] = ()
        else:
            verdict = max((r.verdict for r in matched), key=lambda v: _SEVERITY[v])
            reasons = []
            for r in matched:
                if _SEVERITY[r.verdict] >= _SEVERITY[VerdictKind.CARD] or r.verdict is verdict:
                    if r.reason and r.reason not in reasons:
                        reasons.append(r.reason)
            for b in inp.base_reasons:
                if b and b not in reasons:
                    reasons.append(b)
            matched_names = tuple(r.name for r in matched)

        # 2) DENY는 어떤 허용으로도 풀리지 않는다
        if verdict is VerdictKind.DENY:
            return DecisionResult(verdict=VerdictKind.DENY, reasons=tuple(reasons), matched_rules=matched_names)

        # 3) CARD인 경우 통합 허용 장부 확인(좁은 범위 먼저, 해시 일치 필수, 외부 행동·비밀 읽기 제한 준수)
        if verdict is VerdictKind.CARD:
            allow_src = self.allow_ledger.check(
                action_kind=inp.action_kind.value,
                target_kind=inp.target_kind.value,
                action_hash=inp.action_hash,
                target_paths=inp.target_paths,
                command=inp.command,
                workspace=inp.workspace,
                home=inp.home,
                run_id=run_id,
                now=now,
                plan_grant=plan_grant,
                plan_shell=plan_shell,
            )
            if allow_src is not None:
                return DecisionResult(
                    verdict=VerdictKind.ALLOW_LOG,
                    reasons=tuple(reasons),
                    matched_rules=matched_names,
                    allow_source=allow_src,
                )

            # 카드 선택지 구성(4절)
            options: dict[str, Any] = {}
            if inp.action_kind is ActionKind.READ and inp.target_kind is TargetKind.SECRET_PATH:
                options["secret_file_run_button"] = BTN_SECRET_FILE_RUN
                options["session_once_eligible"] = False
            elif inp.action_kind is ActionKind.READ and inp.target_kind is not TargetKind.SECRET_PATH:
                options["folder_read_button"] = BTN_FOLDER_READ_SESSION  # 첫 카드부터 표시
            elif inp.session_once_eligible and inp.action_kind not in (ActionKind.OUTBOUND, ActionKind.IRREVERSIBLE_CHANGE):
                options["session_once_eligible"] = True

            return DecisionResult(
                verdict=VerdictKind.CARD,
                reasons=tuple(reasons),
                matched_rules=matched_names,
                card_options=options,
            )

        return DecisionResult(verdict=verdict, reasons=tuple(reasons), matched_rules=matched_names)
