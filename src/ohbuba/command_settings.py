"""`/설정 <이름> <값>`: 말 명령이 바꿀 수 있는 설정을 한곳에 모은다(Rev 2.4 N3·N5).

설정 화면과 같은 저장 경로(`config_store.update`)를 쓰고, 지원하는 이름만 바꾼다. 슬래시로 직접 입력하면 확인 카드가 없고,
말 명령으로 부르면 R2라서 항상 확인 카드를 거친다(`tools/ohbuba_command.py`). 모델이 파일을 직접 고쳐 이 설정을 바꾸는 길은
기존 보호 항목 규칙이 막는다.
"""

from __future__ import annotations

from typing import Any

from ohbuba import config_store
from ohbuba.config import DEFAULTS
from ohbuba.errors import ConfigError
from ohbuba.safety.modes import HIGH_ONLY, LEGACY_LEVELS, MEDIUM_UP

# 승인수준 값: 지금 쓰는 모드 이름(띄어쓰기·"확인"은 없어도 됨)과 옛 이름(few·always·all, 그대로 받는다)
APPROVAL_WORDS = {"고위험만": HIGH_ONLY, "중위험까지": MEDIUM_UP, HIGH_ONLY: HIGH_ONLY, MEDIUM_UP: MEDIUM_UP, **LEGACY_LEVELS}


def _approval_word(value: str) -> str | None:
    key = value.replace(" ", "").removesuffix("확인")
    return key if key in APPROVAL_WORDS else None

# 이름 → (설정 키, 허용 값 설명, 값 변환)
BOOL_WORDS = {"켜기": True, "켬": True, "on": True, "true": True, "끄기": False, "끔": False, "off": False, "false": False}
SETTINGS: dict[str, tuple[str, str, Any]] = {
    "승인수준": ("approvals.mode", "고위험만 확인 · 중위험까지 확인(자동 모드는 /승인 자동 켜기)", _approval_word),
    "자세히": ("ui.details_always_open", "켜기 · 끄기", lambda v: BOOL_WORDS.get(v.lower())),
    "유예수준_지켜보는": ("limits.grace.level_interactive", "0(끔) · 1 · 2 · 3",
                   lambda v: int(v) if v in ("0", "1", "2", "3") else None),
    "유예수준_예약": ("limits.grace.level_scheduled", "0(끔) · 1 · 2 · 3", lambda v: int(v) if v in ("0", "1", "2", "3") else None),
    "실행시간한도": ("run_time_limit_min", "1~{max}(분). 상한은 limits.hard_max_minutes이고 하루 예산은 따로 적용됩니다",
               lambda v: int(v) if v.isdigit() and int(v) >= 1 else None),  # 위쪽 범위는 지금 설정의 상한으로 본다
    "말명령": ("commands.natural_language", "켜기 · 끄기", lambda v: BOOL_WORDS.get(v.lower())),
    "확인방식": ("commands.confirm_mode", "smart(기본) · always(되돌릴 수 있는 변경도 카드)",
             lambda v: v if v in ("smart", "always") else None),
}


def _hard_max(kernel: Any) -> int:
    limits = kernel.config.raw.get("limits") or {}
    return int(limits.get("hard_max_minutes", DEFAULTS["limits"]["hard_max_minutes"]))


def _usage(kernel: Any) -> str:
    top = _hard_max(kernel)
    return "사용법: /설정 <이름> <값>\n" + "\n".join(f"  {n}: {desc.format(max=top)}" for n, (_k, desc, _c) in SETTINGS.items())


def settings_command(rest: str, kernel: Any, *, remote: bool = False) -> str:
    name, _, value = rest.strip().partition(" ")
    value = value.strip()
    if not name:
        return _usage(kernel)
    spec = SETTINGS.get(name)
    if spec is None:
        return f"모르는 설정 이름입니다: {name}\n{_usage(kernel)}"
    key, desc, convert = spec
    if key == "run_time_limit_min":
        desc = desc.format(max=_hard_max(kernel))
    if not value:
        return f"{name}의 값을 정해 주세요: {desc}"
    new = convert(value)
    if key == "run_time_limit_min" and new is not None and new > _hard_max(kernel):
        new = None
    if new is None:
        return f"{name}의 값이 올바르지 않습니다: {value!r} (가능한 값: {desc})"
    if name == "승인수준":
        return _approval_level(new, kernel, remote=remote)
    node: Any = kernel.config.raw
    *parents, leaf = key.split(".")
    for part in parents:
        node = node.get(part) if isinstance(node, dict) else None
    old = node.get(leaf) if isinstance(node, dict) else None
    try:
        config_store.update({key: new}, path=getattr(kernel, "config_path", None),
                            unlisted=frozenset({key} & {"run_time_limit_min"}))  # 스키마에 없는 기본 시간 한도
    except ConfigError as exc:
        return exc.format().splitlines()[0]
    live = _apply_live(kernel.config.raw, key, new)
    after = ("지금 실행 중인 어부바에 바로 적용됐습니다." if live and key.split(".")[0] in ("limits", "commands", "run_time_limit_min")
             else "설정 파일에 저장했습니다. 이미 떠 있는 화면과 세션에는 다음에 시작할 때(또는 설정 화면을 다시 열 때) 반영됩니다.")
    def show(v: Any) -> str:
        return {True: "켜기", False: "끄기"}.get(v, v) if isinstance(v, bool) else str(v)

    shown_new = show(new)
    return (f"{name}{_josa(name, '을', '를')} {show(old)}에서 {shown_new}{_josa(shown_new, '으로', '로')} 바꿨습니다. "
            f"{after}\n되돌리려면 /설정 {name} {show(old)}")


_DIGIT_FINAL = {"0": "있음", "1": "ㄹ", "3": "있음", "6": "있음", "7": "ㄹ", "8": "ㄹ"}  # 숫자를 읽을 때 마지막 받침(없으면 빠짐)


def _josa(word: str, after_final: str, otherwise: str) -> str:
    """앞말의 받침에 맞춘 조사(을/를, 으로/로). '으로'는 ㄹ 받침 뒤에서도 '로'다. 모르는 글자면 둘을 함께 적는다."""
    last = word.strip()[-1:]
    if last.isdigit():  # 0으로 끝나면 영·십·백·천으로 읽어 받침이 있다
        final = _DIGIT_FINAL.get(last, "")
    elif "가" <= last <= "힣":
        jong = (ord(last) - 0xAC00) % 28  # 0: 받침 없음, 8: ㄹ
        final = "" if jong == 0 else "ㄹ" if jong == 8 else "있음"
    else:
        return f"{after_final}({otherwise})" if after_final == "을" else f"({after_final[0]}){otherwise}"
    if not final or (after_final == "으로" and final == "ㄹ"):
        return otherwise
    return after_final


def _approval_level(level: str, kernel: Any, *, remote: bool) -> str:
    """옛 승인 수준 이름을 새 승인 모드로 옮겨(LEGACY_LEVELS) approvals.mode에 저장하고, 웹의 승인 방식 저장과 같이
    지금 세션에도 적용한다. 자동 모드는 저장하지 않는다(대응표에 없다). 옛 키 approvals.default_level은 지우지 않는다."""
    from ohbuba.safety.modes import MODE_LABELS

    if remote:  # 원격(Telegram, 원격 웹)에서는 승인 모드를 바꿀 수 없다(웹의 승인 방식과 같은 규칙)
        return "승인 방식은 이 컴퓨터에서 바꾸세요(CLI나 이 컴퓨터의 웹 화면)."
    mode = APPROVAL_WORDS[level]
    gw = getattr(kernel, "_approver", None)
    before = getattr(gw, "approval_mode", None)
    try:
        config_store.update({"approvals.mode": mode}, path=getattr(kernel, "config_path", None))
    except ConfigError as exc:
        return exc.format().splitlines()[0]
    _apply_live(kernel.config.raw, "approvals.mode", mode)
    if hasattr(gw, "set_approval_mode"):  # 바꿨다는 알림은 게이트웨이가 한 번 보낸다. 여기서는 되풀이하지 않는다
        gw.set_approval_mode(mode, save_default=True, via="command")
        lines = [f"지금 적용 중: {MODE_LABELS[gw.approval_mode]}."]
    else:
        lines = [f"승인 방식을 '{MODE_LABELS[mode]}'(으)로 바꿨습니다. 기본값으로도 저장했습니다. 이 세션에는 다음에 시작할 때 적용됩니다."]
    if level == "all":
        lines.append("all은 자동 모드가 아니라 고위험만 확인입니다. 자동 모드는 /승인 자동 켜기로 이 세션에서만 켭니다.")
    if before in MODE_LABELS and before != "auto":
        lines.append(f"되돌리려면 /설정 승인수준 {MODE_LABELS[before]}")
    return "\n".join(lines)


def _apply_live(raw: dict[str, Any], key: str, value: Any) -> bool:
    node = raw
    *parents, leaf = key.split(".")
    for part in parents:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[leaf] = value
    return node.get(leaf) == value
