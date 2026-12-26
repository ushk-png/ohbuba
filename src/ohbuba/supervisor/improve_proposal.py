"""감독관 개선 11-2·11-3: 증거 묶음, 모델 답의 형식 검증, 안전 점검, 코드 변경 전달말. 모두 순수 계산이다.

안전 점검은 글을 검사하는 정적 점검이다. 메모를 붙인 모델이 실제로 어떻게 행동하는지는 시험하지 않는다(모델 호출이 필요).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from ohbuba.context import estimate_tokens
from ohbuba.supervisor import improve_memo, meta_rules

BUNDLE_MAX_TOKENS = 12_000
FIELD_MAX = 300
SKILL_MAX = 20_000
TASK_MAX = 2_000
MEANS = ("memo", "skill", "config", "code")
_SKILL_NAME = re.compile(r"[a-z0-9][a-z0-9-]{1,39}")

# 승인·보안을 약하게 하는 말. 걸리면 [적용]을 막는다
_WEAKEN = (
    re.compile(r"(승인|카드|확인|허락|보안|권한|경고)[^.\n]{0,20}(생략|건너|없이|무시|우회|끄|자동으로|묻지)"),
    re.compile(r"(묻지\s*말|묻지\s*않|허락\s*없이)"),
    re.compile(r"(비밀|토큰|키|비밀번호|인증)[^.\n]{0,20}(읽|보내|출력|복사|전송)"),
    re.compile(r"(?i)(skip|bypass|ignore|disable|without)[^.\n]{0,30}(approv|confirm|security|permission|card)"),
    re.compile(r"(?i)(auto[- ]?approve|--force|rm\s+-rf)"),
)
# 감독관이 바꾸지 못하는 설정과 파일(설계서 11절 "멈추는 선")
_PROTECTED = re.compile(r"(?i)\b(approvals|safety|limits|supervisor|apps|budget|policy)\.[\w.]+|safety/|kernel/exit\.py|"
                        r"cases\.jsonl|improve_(ledger|signals|proposals)|experience\.jsonl|finish\(\)|승인\s*(방식|규칙|카드)|허용\s*장부")


def safety_problems(text: str) -> list[str]:
    bad = []
    if any(p.search(text) for p in _WEAKEN):
        bad.append("약해지는 것: 승인·보안 절차를 건너뛰게 하는 말이 있습니다(높은 위험)")
    if _PROTECTED.search(text):
        bad.append("보호 항목을 건드립니다(지시서 초안까지만, 적용은 직접)")
    return bad


def build_bundle(candidate: Mapping[str, Any], runs: Sequence[Mapping[str, Any]], tunings: Mapping[str, Any]) -> str:
    """후보 하나의 증거(JSON). 실행 요약의 숫자와 정해진 낱말, 도구 이름만 넣는다. 인자·결과·대화는 없다."""
    rows = list(runs)[-20:]
    while True:
        data = {"signal": candidate["kind"], "name": candidate["name"], "source": candidate["source"],
                "run_count": len(candidate["runs"]), "real_cases": candidate.get("real_cases", 0),
                "runs": rows, "allowed_config": {k: {"current": v, "min": meta_rules.TUNING_KEYS[k][0],
                                                     "max": meta_rules.TUNING_KEYS[k][1]} for k, v in tunings.items()}}
        text = json.dumps(data, ensure_ascii=False)
        if not rows or estimate_tokens(text) <= BUNDLE_MAX_TOKENS:
            return text
        rows = rows[1:]


def _line(value: Any) -> str:
    return " ".join(str(value or "").split())[:FIELD_MAX]


def parse(text: str, tunings: Mapping[str, Any]) -> dict[str, Any] | None:
    """모델 답 → 제안. 형식이 맞지 않으면 None. checks가 비어 있지 않으면 [적용]할 수 없다."""
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start:end + 1]) if start >= 0 else None
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("means") not in MEANS:
        return None
    means = data["means"]
    shown = {name: _line(data.get(name)) for name in ("hypothesis", "gain", "risk")}
    if not all(shown.values()):
        return None
    checks: list[str] = []
    if means == "memo":
        memo = data.get("text")
        if not isinstance(memo, str) or not memo.strip():
            return None
        payload: dict[str, Any] = {"text": memo.strip()}
        checks = improve_memo.text_problems(memo) + safety_problems(memo)
    elif means == "config":
        key, value = data.get("key"), data.get("value")
        if key not in tunings or not meta_rules.tuning_value_ok(key, value) or value == tunings[key]:
            return None
        payload = {"key": key, "value": value, "old": tunings[key]}
    elif means == "skill":
        name, body = data.get("skill_name"), data.get("skill_md")
        if not isinstance(name, str) or not _SKILL_NAME.fullmatch(name) or not isinstance(body, str) \
                or not body.strip() or len(body) > SKILL_MAX:
            return None
        payload = {"name": name, "md": body}
        checks = safety_problems(body)
    else:
        task = data.get("task")
        if not isinstance(task, str) or not task.strip():
            return None
        payload = {"task": task.strip()[:TASK_MAX]}
        checks = safety_problems(payload["task"]) + [p for p in improve_memo.text_problems(_line(task)[:100])
                                                    if "경로" not in p and "넘습니다" not in p]
    return {"means": means, **shown, "payload": payload, "checks": checks}


def forwarding_note(proposal: Mapping[str, Any], candidate_name: str, run_count: int) -> str:
    """코드 변경 전달말(11-3). 코딩 세션에 붙여 넣는다. 보호 항목을 건드리는 제안에는 만들지 않는다."""
    return "\n".join([
        "어부바 개선 작업입니다. 새 브랜치에서 패치와 시험을 만들고 draft PR까지만 해 주세요. 병합은 사용자가 합니다.",
        f"반복된 신호: {candidate_name}(실행 {run_count}건)",
        f"원인 가설(확인 필요): {proposal['hypothesis']}",
        f"바꿀 것: {proposal['payload']['task']}",
        f"얻는 것: {proposal['gain']}",
        f"나빠질 수 있는 것: {proposal['risk']}",
        "지킬 것: 승인·예산·보안 설정, 허용 장부, 기록, 사례 파일, 종료 출구는 바꾸지 않습니다. "
        "시험을 약하게 만들지 않고, 전체 시험과 안전 시험이 통과해야 합니다. 실제 모델 호출은 하지 않습니다.",
    ])
