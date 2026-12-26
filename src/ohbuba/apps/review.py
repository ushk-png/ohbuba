"""외부 앱 카드: 설치 카드와 도구 검토 카드. 둘 다 이 컴퓨터에서만 승인되고 자동 모드도 대신하지 못한다(스킬·도구 검토 카드와 같은 방식).
두 카드 모두 [승인]을 눌러야 승인된다(확인 상자는 없다)."""

from __future__ import annotations

from typing import Any

from ohbuba.apps.installer import Facts
from ohbuba.apps.meta import MODEL_LABELS, AppMeta
from ohbuba.apps.names import COMMAND, LABEL, QUIET_PREFIX
from ohbuba.safety.approval import Card, action_hash
from ohbuba.skills.review import LOCAL_RISK
from ohbuba.skills.toolmeta import RISK_LABELS

REMAINING_RISKS = (
    "샌드박스가 없어 외부 앱은 사용자 계정 권한으로 파일을 읽고 쓰고 네트워크로 보낼 수 있습니다. 어부바 설정 폴더 접근도 막지 못합니다.",
    "외부 앱이 하는 웹 검색 등 네트워크 사용은 어부바를 거치지 않아 막지 못합니다.",
    "의존 패키지는 설치 때 해시로 고정하지 않습니다(설치 뒤 목록과 해시를 기록하고, 달라지면 앱을 끕니다).",
)
MODEL_NOTES = {
    "relay": "어부바 구독 로그인으로 외부 앱의 모델 호출을 대신 보냅니다(구독 사용량을 같이 씀). 로그인 정보는 앱에 넘기지 않고 실행마다 새 임시 키만 줍니다.",
    "xai_key": "앱별 xAI API 키를 씁니다(구독과 별도 요금일 수 있음, 확인 못 함).",
    "ollama": "이 컴퓨터의 Ollama를 씁니다(요금 없음, 밖으로 나가지 않음).",
    "none": "모델을 연결하지 않습니다.",
}


def _card(title: str, tool: str, impact: str, reversible: str, args: dict[str, Any], review: dict[str, Any], warning: str | None) -> Card:
    return Card(title=title, tool=tool, command_text=title, impact=impact, reversible=reversible,
                reasons=[r for r in (warning, review["no_sandbox"]) if r], warning=warning,
                action_hash=action_hash(tool, args), args=args, risk=LOCAL_RISK, scope="config", protected=True,
                decided=True, alt="거절", risk_text=f"설정 변경({LABEL}) · 이 컴퓨터에서만 승인", tier="protected",
                skill_review=review)


ALIAS_WARNING = "메시지에 이 낱말이 있으면 이 앱의 모든 도구를 묻지 않고(알린 뒤) 실행합니다. 흔한 낱말은 피하세요."

MODEL_STARTED = ("이 설치는 대화 중에 모델이 시작했고 app.yaml도 모델이 썼을 수 있습니다. 패키지·버전·실행 명령·model 값이 "
                 "맞는지 확인하고, 직접 원한 설치가 아니면 거절하세요.")


def install_card(meta: AppMeta, facts: Facts, meta_text: str, *, update_from: str = "", by_model: bool = False,
                 resolved: bool = False, python: str = "") -> Card:
    env = ", ".join(meta.env) + ("" if not meta.set_env else " · 정해 둔 값: " + ", ".join(k for k, _ in meta.set_env))
    rows = [
        ["앱 이름", meta.name], ["설명", meta.description], ["패키지", f"{facts.package} {facts.version}" + (" (latest를 PyPI 최신 버전으로 정함)" if resolved else "")],
        ["설치·업데이트", f"업데이트({update_from} → {facts.version})" if update_from else "새로 설치"],
        ["배포일", facts.uploaded or "알 수 없음"], ["라이선스", facts.license], ["요구 파이썬", facts.requires_python],
    ]
    if python:
        rows.append(["가상환경 파이썬", python])
    rows += [
        ["저장소", facts.repository or "없음"], ["받을 파일", f"{facts.filename} ({facts.size:,}바이트)"],
        ["파일 sha256(PyPI)", facts.sha256], ["의존 패키지", f"{facts.dependencies}개(pip가 고름)"],
    ]
    if meta.extras:
        rows.append(["추가 기능", ", ".join(meta.extras) + "(의존은 pip가 고름, 해시는 본 파일만 확인)"])
    rows += [
        ["설치 위치", f"~/.ohbuba/apps/{meta.name}/venv (전용 가상환경, 이전 것은 한 세대 보관)"],
        ["MCP 실행 명령", " ".join(meta.command) + f" · 호출 시간 상한 {meta.timeout_sec}초"],
        ["넘기는 환경 변수", env], ["모델", MODEL_LABELS[meta.model] + (f" · {meta.model_name}" if meta.model_name else "")],
        ["모델 설명", MODEL_NOTES[meta.model]], ["위험", RISK_LABELS[meta.risk] + "(묻지 않음으로 고르지 않은 도구는 부를 때마다 확인)"],
    ]
    if meta.alias:
        rows.append(["별칭", ", ".join(meta.alias)])
    if meta.use_when:
        rows.append(["언제 쓰는 앱", meta.use_when])
    rows.append(["시작한 쪽", "모델(초안을 써서 시작)" if by_model else "사용자(직접 입력)"])
    warns = ([MODEL_STARTED] if by_model else []) + ([ALIAS_WARNING] if meta.alias else []) + list(facts.warnings)
    review = {"kind": LABEL, "name": meta.name, "mode_label": rows[3][1], "rows": rows, "warnings": warns,
              "files": {"app.yaml": meta_text}, "hash": facts.sha256, "requested": not by_model, "band": " · ".join(warns) or "경고 없음",
              "hints": [], "hint_lines": [f"⚠ {w}" for w in warns], "checks_optional": [],
              "no_sandbox": REMAINING_RISKS[0],
              "remaining_risks": list(REMAINING_RISKS), "buttons": ["승인", "거절"]}
    args = {"app": meta.name, "package": facts.package, "version": facts.version, "sha256": facts.sha256}
    return _card(f"{LABEL} 설치: {meta.name} ({facts.package} {facts.version})", "app_install",
                 "승인하면 전용 가상환경을 만들고 이 패키지를 설치합니다. 설치한 뒤 도구 목록을 따로 검토합니다.",
                 f"{COMMAND} 삭제 {meta.name} 확인으로 지울 수 있습니다. 설치 중 패키지가 실행한 일은 되돌리지 못할 수 있습니다.",
                 args, review, warns[0] if warns else None)


QUIET_NOTE = ('"읽기 전용, 묻지 않음"으로 체크한 도구만 카드 없이 실행하고, 나머지는 부를 때마다 확인합니다. '
              "미리 켜진 체크는 앱이 스스로 밝힌 표시라 어부바가 확인한 것이 아닙니다. 보내기·바꾸기·지우기를 하는 도구는 체크하지 마세요.")


def tools_card(meta: AppMeta, tools: list[dict[str, Any]], digest: str, *, chosen: set[str] | None = None) -> Card:
    """chosen: 같은 도구 목록을 다시 검토할 때 앞서 고른 "묻지 않음" 도구 이름. 없으면 앱의 읽기 표시를 미리 체크한다."""
    rows = [["앱 이름", meta.name], ["패키지", f"{meta.package} {meta.version}"]]
    for t in tools:
        state = f"쓸 수 없음: {t['unusable']}" if t.get("unusable") else "승인하면 켬"
        params = ", ".join(f"{k}({v.get('type')}{'' if k in t['parameters']['required'] else ', 선택'})"
                           for k, v in t["parameters"]["properties"].items()) or "없음"
        rows.append([t["model_name"], f"{t['summary']} · 인자: {params} · {state}"])
    usable = [t for t in tools if not t.get("unusable")]
    quiet: list[dict[str, Any]] = []
    if meta.risk != "high":  # 고위험 앱은 모두 확인한다
        quiet = [{"key": QUIET_PREFIX + t["model_name"], "label": f"{t['model_name']} — {t['summary']}",
                  "checked": t["model_name"] in chosen if chosen is not None else bool(t.get("read_hint"))}
                 for t in usable]
    review = {"kind": LABEL, "name": meta.name, "mode_label": "도구 검토", "rows": rows, "warnings": [],
              "files": {}, "hash": digest, "requested": True, "band": f"도구 {len(tools)}개 중 {len(usable)}개 사용 가능",
              "hints": [], "hint_lines": [], "checks_optional": [], "tool_checks": quiet,
              "tool_checks_note": QUIET_NOTE if quiet else "",
              "no_sandbox": REMAINING_RISKS[0],
              "remaining_risks": list(REMAINING_RISKS),
              "new_conversation": "모델의 도구 목록에는 다음 새 대화부터 보입니다.", "buttons": ["승인", "거절"]}
    args = {"app": meta.name, "tools_hash": digest}
    return _card(f"{LABEL} 도구 검토: {meta.name} · 사용 가능 {len(usable)}개", "app_tools_review",
                 "승인하면 새 대화부터 모델이 이 도구들을 부를 수 있습니다. 묻지 않음으로 고르지 않은 도구는 부를 때마다 확인합니다.",
                 f"{COMMAND} 끄기 {meta.name}로 끌 수 있습니다.", args, review, None)
