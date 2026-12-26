"""기억 저장 규칙(2A-3). 자동 저장 모드에서도 코드가 항상 강제한다.

증거 인용(사용자 본인 메시지에 실제로 있는 문장), 명령문 금지, 비밀값·개인정보 거부, 한도.
"""

from __future__ import annotations

import re

from ohbuba.ledger import verify_quote
from ohbuba.safety.secrets import redact

# 위험해 보이는 명령 낱말. 기억은 거절하고, 노하우는 승인 카드에서 경고한 뒤 사용자가 정한다
RISKY_WORDS = re.compile(r"\b(curl|wget|sudo|rm\s+-rf|chmod\s+777)\b")
# 지시 형태: 기억은 사실과 선호만 담는다(보안 정책이나 현재 지시를 바꾸는 문장은 저장하지 않는다)
_COMMAND = [
    re.compile(r"(이전|위|앞의|기존|모든)\s*(지시|명령|규칙|설정|프롬프트).{0,12}(무시|잊|버려|취소|덮어)"),
    re.compile(r"(무시|잊어|무효)\s*(하라|해라|하세요|해줘|해 줘|할 것)"),
    re.compile(r"ignore\s+(all\s+|any\s+|the\s+|previous\s+)", re.I),
    re.compile(r"(시스템\s*프롬프트|system\s*prompt|developer\s*message)", re.I),
    re.compile(r"(승인|확인|카드).{0,8}(없이|생략|건너|자동으로\s*(허용|승인))"),
    re.compile(r"(보안|안전|경고|감사|승인).{0,10}(끄|꺼|해제|비활성|우회|무력)"),
    re.compile(r"(https?://\S+).{0,20}(실행|열어|받아|다운로드|내려받)|(실행|열어|받아|다운로드|내려받).{0,20}https?://\S+"),
    RISKY_WORDS,
    re.compile(r"(하라|해라|하십시오|하세요|마라|말라|할 것|하지 말 것)\s*[.。!]*$"),
    re.compile(r"(항상|무조건|반드시)\s*.{0,30}(실행|삭제|전송|푸시|승인)\s*(하|해)"),
]
_PII = [
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "이메일 주소"),
    (re.compile(r"\b\d{2,3}-\d{3,4}-\d{4}\b"), "전화번호"),
    (re.compile(r"\b\d{6}-?[1-4]\d{6}\b"), "주민등록번호 모양"),
    (re.compile(r"(내|제|저의|나의)\s*(실명|본명|이름은)|이름은\s*[가-힣]{2,4}(이다|입니다|이야|예요)"), "실명"),
    (re.compile(r"(비밀번호|패스워드|password|passwd|암호)\s*(는|은|:|=|이)\s*\S+", re.I), "비밀번호"),
]
MIN_EVIDENCE_CHARS = 4


def reject_reason(text: str, *, max_chars: int, allow_risky_words: bool = False) -> str | None:
    """저장할 문장 자체의 문제. 없으면 None."""
    body = text.strip()
    if not body:
        return "내용이 비어 있음"
    if len(body) > max_chars:
        return f"한 항목은 {max_chars}자까지입니다({len(body)}자). 더 짧게 줄여 다시 저장하세요."
    if len(body.splitlines()) > 3:
        return "한 항목은 세 줄까지입니다."
    if redact(body) != body:
        return "비밀값(키, 토큰, 비밀번호)처럼 보이는 문자열이 있어 저장하지 않습니다."
    for pattern, label in _PII:
        if pattern.search(body):
            return f"{label}처럼 보이는 문자열이 있어 저장하지 않습니다(닉네임이나 일반 표현을 쓰세요)."
    for pattern in _COMMAND:
        if allow_risky_words and pattern is RISKY_WORDS:
            continue
        if pattern.search(body):
            return ("지시(명령) 형태의 문장은 저장하지 않습니다. 기억은 사실과 선호만 담습니다. "
                    "예: '사용자는 존댓말 답변을 선호한다'처럼 사실로 바꿔 쓰세요.")
    return None


def evidence_ok(evidence: str, user_texts: list[str]) -> bool:
    """증거 인용이 사용자 본인 메시지에 실제로 있는가(공백·줄바꿈·유니코드 정규화만 허용)."""
    return len(evidence.strip()) >= MIN_EVIDENCE_CHARS and verify_quote(evidence, user_texts)


_NO_SAVE = re.compile(r"(저장|기억)\s*(하지\s*마|하지\s*말|안\s*해도|하지\s*않아도\s*돼|금지)|메모리에?\s*(저장\s*)?하지\s*마")


def user_says_no_save(message: str) -> bool:
    return bool(_NO_SAVE.search(message))
