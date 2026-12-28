"""승인 카드와 해시 잠금.

카드는 명령 전문, 예상 영향, 되돌릴 수 있는지, 이유(경고 포함)를 그대로 보여 주고 가능하면
미리 돌려 보기 결과를 붙인다. 승인한 내용의 해시와 실행할 내용의 해시가 같을 때만 실행한다.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, TextIO

from ohbuba.safety.secrets import redact


def canonical_json(args: dict[str, Any]) -> str:
    return json.dumps(args, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def action_hash(tool: str, args: dict[str, Any]) -> str:
    """승인 대상의 해시: 도구 이름과 인자 전체(키 순서와 무관)."""
    return hashlib.sha256(f"{tool}\n{canonical_json(args)}".encode()).hexdigest()


NO_ANSWER = "응답 없음"
# 승인자의 last_skip: 사용자의 답이 없는 이유. 카드를 띄우지 않았거나(auto·limit) 띄웠는데 만료됐다(expired, 예약 실행)
_UNANSWERED = {"auto": "자동 모드라 묻지 않고 하지 않음", "limit": "상한에 닿아 묻지 않고 하지 않음", "expired": NO_ANSWER}
_UNANSWERED_WHY = {
    NO_ANSWER: "사용자가 답하지 않아 실행하지 않았습니다",
    _UNANSWERED["auto"]: "자동 모드라 묻지 않고 하지 않았습니다",
    _UNANSWERED["limit"]: "승인 상한에 닿아 묻지 않고 하지 않았습니다",
}


def unanswered(approver: Any) -> str:
    """방금 거부된 확인에 사용자가 답한 적이 없으면 그 분류, 사용자가 답했으면 빈 글."""
    skip = getattr(approver, "last_skip", "")
    if skip in _UNANSWERED:
        return _UNANSWERED[skip]
    return NO_ANSWER if getattr(approver, "last_outcome", None) == "expired" else ""


def unanswered_text(why: str) -> str:
    """`unanswered()`가 값을 돌려줄 때 모델에게 주는 말."""
    return (f"오류: {_UNANSWERED_WHY[why]}.\n이유: 사용자의 답이 없었습니다. 사용자가 거절한 것은 아닙니다.\n"
            "다음: 같은 행동을 바로 다시 시도하지 말고, 다른 길로 같은 결과를 내지도 마세요. "
            "이 일을 빼고 할 수 있는 일을 이어 한 뒤, 못 한 일을 답에 적으세요.")


@dataclass
class Card:
    title: str
    tool: str
    command_text: str
    impact: str
    reversible: str
    reasons: list[str]  # 이 카드가 뜬 이유(분류, 경고, 출처)
    dry_run: str | None = None
    action_hash: str = ""
    args: dict[str, Any] = field(default_factory=dict)  # 승인 대상 인자(실행 때 다시 해시로 대조)
    warning: str | None = None  # 맨 위에 크게 보일 경고. reasons의 첫 줄에도 들어가 모든 채널에 보인다
    risk: str = "warning"  # warning(경고) / external(외부 행동) / high(고위험): 채널별 승인 정책이 읽는다
    scope: str = "unknown"  # 승인 분류(safety.scope.Scope 값). 분류가 없으면 unknown(카드가 뜨는 쪽)
    protected: bool = False  # 승인 수준과 상관없이 항상 카드(설정·승인·인증·보안)
    user_tool: bool = False  # 사용자 도구(2-E) 호출 카드. skills.tools_remote_any면 고위험이어도 원격에서 승인할 수 있다
    nongit: bool = False  # 비git 폴더의 편집·기존 파일 덮어쓰기(Rev 1.6/2.5): 모두 허용에서도 카드와 백업
    spends: bool = False  # 비용이 늘어나는 확인(한도 연장, 맥락 상한): 승인 방식이 대신 승인하지 않는다
    alt: str | None = None  # 세 번째 선택지의 버튼 이름. 누르면 거절로 처리되고 `choice`가 "alt"로 남는다(웹 화면)
    ok_label: str = ""  # 승인·거절 버튼의 이름(비면 기본 이름, 웹 화면)
    no_label: str = ""
    # --- 2-C 카드 개선(코드가 만든 사실). 모델이 쓴 말은 model_note에만 담긴다 ---
    risk_text: str = ""  # 읽기 / 되돌릴 수 있음 / 되돌릴 수 없음(글자로도 표시)
    plain: str = ""  # 쉬운 한 줄 설명(코드가 명령에서 뽑은 표시 문구, 판정에 쓰지 않음)
    model_note: str | None = None  # "모델의 설명(참고)". 어떤 판단에도 쓰지 않는다
    mismatch: str | None = None  # 모델 설명과 실제 동작이 다를 때의 경고(차단하지 않는다)
    diff: list[str] = field(default_factory=list)  # 변경 미리보기(최대 diff_max_lines줄)
    diff_more: int = 0  # 미리보기에서 못 보인 줄 수("자세히")
    redacted: bool = False  # 화면에 나오는 명령·경로에서 비밀을 가렸는가
    origin_text: str = ""  # 요청 출처 판정 결과(코드가 정한 문구)
    items: list[dict[str, Any]] = field(default_factory=list)  # 묶음 카드의 항목(제목, 미리보기)
    tier: str = ""  # 위험 단계(read/medium/high/protected). 게이트가 정한다
    decided: bool = False  # 게이트가 승인 모드와 요청 출처를 이미 적용해 띄운 카드(승인자가 다시 걸러 내지 않는다)
    remember_scopes: tuple[str, ...] = ()  # 카드에 보일 규칙 버튼(session·folder·global). 비면 버튼 없음(2C-4)
    can_remember: bool = False  # 규칙 버튼(이번 세션/이 폴더 허용)을 보일 수 있는 등급인가(2C-4)
    skill_review: dict[str, Any] | None = None  # 스킬 검토 카드(2-E)의 내용: 힌트 띠, 메타, 파일 전문, 차이
    plan_grant: dict[str, Any] | None = None  # 계획 단위 승인 카드(2F-13): 코드 생성 허용 범위·체크박스
    knowhow: dict[str, str] | None = None  # 노하우 저장 카드: 웹 화면에서 글을 고쳐 승인할 수 있다

    def render(self) -> str:
        lines = ["┌─ 승인이 필요합니다 ─────────────────────────"]
        if self.warning:
            lines.append(f"│ ⚠ {self.warning}")
        if self.mismatch:
            lines.append(f"│ ⚠ {self.mismatch}")
        if self.skill_review:  # 위험 힌트 띠는 카드 맨 위에 고정(승인 답 바로 위에 한 번 더 나온다)
            lines.append(f"│ [위험 힌트: {self.skill_review.get('band', '')}]")
        lines += [
            f"│ {self.title}",
            f"│ 위험 표시: {self.risk_text}" if self.risk_text else "│ 위험 표시: (분류 없음)",
            "│ 명령: " + redact(self.command_text).replace("\n", "\n│       "),
            f"│ 예상 영향: {self.impact}",
            f"│ 되돌릴 수 있나: {self.reversible}",
        ]
        if self.origin_text:
            lines.append(f"│ 요청 출처: {self.origin_text}")
        if self.redacted:
            lines.append("│ (비밀 값처럼 보이는 부분은 가렸습니다)")
        if self.diff:
            lines.append("│ 변경 미리보기:")
            lines += [f"│   {d}" for d in self.diff]
            if self.diff_more:
                lines.append(f"│   … 외 {self.diff_more}줄(자세히)")
        from ohbuba.safety.scope import label

        lines.append(f"│ 분류: {label(self.scope)}" + (" · 보호 항목(승인 수준과 상관없이 확인)" if self.protected else ""))
        lines += [f"│ 이유: {reason}" for reason in self.reasons if reason != self.warning]
        if self.dry_run:
            lines.append("│ 미리 돌려 본 결과:\n│   " + redact(self.dry_run).strip().replace("\n", "\n│   "))
        if self.model_note:
            lines.append(f"│ 모델의 설명(참고): {self.model_note}")
        if self.skill_review:
            lines += ["│ " + line for line in skill_review_lines(self.skill_review)]
        lines.append(f"│ 확인 코드(해시): {self.action_hash[:12]}")
        lines.append("└─────────────────────────────────────────────")
        return "\n".join(lines)


def skill_review_lines(review: dict[str, Any], *, full: bool = False) -> list[str]:
    """스킬 검토 카드의 CLI 글자(웹은 같은 내용을 띠와 펼침으로 그린다).

    full(Telegram): 파일과 차이를 줄 수로 자르지 않고, 터미널 답 안내 줄은 뺀다."""
    file_lines, diff_lines = (None, None) if full else (200, 80)
    out = [f"  {h}" for h in review.get("hint_lines", [])]
    if review.get("rows"):  # 외부 앱 카드: 코드가 만든 (이름, 값) 줄
        out += [f"{label}: {value}" for label, value in review["rows"]]
        out.append("남는 위험(그대로 적습니다):")
        out += [f"  - {r}" for r in review.get("remaining_risks", [])]
        if review.get("new_conversation"):
            out.append(str(review["new_conversation"]))
        for rel, text in (review.get("files") or {}).items():
            out.append(f"--- {rel} ---")
            out += [f"  {n:>3} {line}" for n, line in enumerate(str(text).splitlines()[:file_lines], start=1)]
        boxes = review.get("tool_checks") or []
        if boxes:
            out.append(str(review.get("tool_checks_note", "")))
            out += [f"  {n}. [{'x' if box['checked'] else ' '}] {box['label']}" for n, box in enumerate(boxes, start=1)]
            if full:
                out.append("여기서 승인하면 체크 없이 승인합니다(이 도구들은 쓸 때마다 확인).")
            else:
                out.append("답: y 위 체크대로 승인 / y 1,3 → 1·3번만 묻지 않음 / y 0 → 모두 확인 / n → 거절")
            return out
        if not full:
            out.append("답: y 승인 / n → 거절")
        return out
    tool = review.get("kind") == "도구"
    fields = (("name", "이름"), ("kind", "종류"), ("description", "설명"), ("summary", "목록 한 줄"),
              ("summary_change", "목록 한 줄 바뀜"), ("not_for", "쓰지 말 상황"), ("apps", "쓰는 외부 앱"),
              ("mode_label", "새로 만들기·수정"), ("similar_text", "비슷한 도구" if tool else "비슷한 스킬"),
              ("request_text", "만들기 요청"))
    if tool:
        fields += (("model_name", "모델이 부르는 이름"), ("effective_risk", "실효 위험"), ("declared_risk", "선언 위험"),
                   ("inputs", "입력"), ("path_params", "경로 인자"), ("command", "실행 명령"), ("env", "넘기는 환경변수"),
                   ("network", "네트워크"), ("schedule_remote", "예약·원격"), ("timeout", "시간 제한"),
                   ("no_sandbox", "샌드박스"))
    for key, label in fields:
        if review.get(key):
            out.append(f"{label}: {review[key]}")
    if tool:
        out.append("남는 위험(그대로 적습니다):")
        out += [f"  - {r}" for r in review.get("remaining_risks", [])]
        if review.get("new_conversation"):
            out.append(str(review["new_conversation"]))
    if review.get("source"):
        out.append(f"가져온 곳: {review['source']} (해시 {str(review.get('source_hash', ''))[:12]})")
    if review.get("diff"):
        out.append("이전 버전과의 차이:")
        out += [f"  {d}" for d in str(review["diff"]).splitlines()[:diff_lines]]
    for rel, text in (review.get("files") or {}).items():
        out.append(f"--- {rel} ---")
        out += [f"  {n:>3} {line}" for n, line in enumerate(str(text).splitlines()[:file_lines], start=1)]
    out.append(f"[위험 힌트: {review.get('band', '')}]")
    if tool and review.get("read_check_text"):
        out.append(f"[ ] {review['read_check_text']} ← 체크하지 않으면 읽기 선언은 중위험으로 다룹니다")
    if full:
        return out
    if tool:
        read = " / 읽기 y 승인(읽기 확인 체크)" if review.get("read_check_text") else ""
        out.append(f"답: y 승인{read} / n 이유 → 수정 요청 / n → 거절(초안 삭제)")
    else:
        out.append("답: y 승인 / n 이유 → 수정 요청(이유는 모델에게 데이터로 전달) / n → 거절(초안 삭제)")
    return out


class Approver(Protocol):
    def ask(self, card: Card) -> bool: ...


class DenyApprover:
    """사용자에게 물을 수 없는 환경의 기본값: 전부 거절."""

    def ask(self, card: Card) -> bool:
        return False


def _picked_boxes(boxes: list[dict[str, Any]], numbers: str) -> set[str] | None:
    """터미널 답의 번호를 확인 상자 값으로. 번호가 없으면 미리 켜진 것, `0`은 없음. 틀린 입력이면 None."""
    parts = numbers.replace(",", " ").split()
    if not parts:
        return {str(box["key"]) for box in boxes if box.get("checked")}
    if parts == ["0"]:
        return set()
    if not all(part.isdigit() and 1 <= int(part) <= len(boxes) for part in parts):
        return None
    return {str(boxes[int(part) - 1]["key"]) for part in parts}


class CliApprover:
    """CLI에서 카드를 보여 주고 y/N을 받는다. 입력이 끊기면 거절이다."""

    def __init__(self, inp: TextIO, out: TextIO, readline: Callable[[], str] | None = None) -> None:
        self._inp, self._out = inp, out
        self._readline = readline or inp.readline
        self.last_reason = ""
        self.last_checks: tuple[str, ...] = ()
        self.last_local = True  # 터미널에서 답한 것은 이 컴퓨터의 승인이다

    def ask(self, card: Card) -> bool:
        self.last_checks = ()
        self._out.write(card.render() + "\n승인할까요? [y/N] ")
        self._out.flush()
        answer = self._readline().strip()
        if getattr(card, "skill_review", None):  # "읽기 y": 읽기 확인 체크 + 승인. 예전 "확인 y"도 승인으로 받는다(거절로 새지 않게)
            tokens = answer.split()
            checks: set[str] = set()
            while tokens and tokens[0] in ("확인", "읽기"):
                if tokens.pop(0) == "읽기":
                    checks.add("read")
            answer = " ".join(tokens)
            boxes = card.skill_review.get("tool_checks") or []
            if boxes:  # "y", "y 1,3", "y 0": 묻지 않을 도구. 번호를 잘못 쓰면 승인하지 않는다
                head, _, numbers = answer.partition(" ")
                picked = _picked_boxes(boxes, numbers)
                if picked is not None:
                    checks |= picked
                    answer = head
            self.last_checks = tuple(sorted(checks))
        approved = answer.lower() in ("y", "yes", "예", "네", "ㅇ")
        head, _, rest = answer.partition(" ")
        # 거절 이유: "n 이유 한 줄"처럼 거절 낱말 뒤에 적는다. 이유는 모델에게 데이터로만 전달된다
        self.last_reason = "" if approved or head.lower() not in ("n", "no", "아니", "아니오", "거절", "ㄴ") else rest.strip()
        self._out.write("승인했습니다.\n" if approved else "거절했습니다.\n")
        return approved


@dataclass(frozen=True)
class Grant:
    """승인의 증표. 게이트만 만든다. 승인한 도구와 인자의 해시가 들어 있다."""

    tool: str
    hash: str

    def matches(self, tool: str, args: dict[str, Any]) -> bool:
        return self.tool == tool and self.hash == action_hash(tool, args)
