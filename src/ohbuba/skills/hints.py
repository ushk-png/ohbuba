"""위험 힌트 띠(재사용 구성 요소). 차단하지 않고 알려 주기만 한다. 이 검사는 완전하지 않다.

스킬과 나중의 도구가 같은 모양을 쓴다: 힌트 목록 → 요약 문구("경고 2, 주의 1") → 화면의 띠(맨 위 고정, 승인
버튼 위에 같은 요약)."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

WARN = "경고"
CAUTION = "주의"
NO_HINTS = "발견된 힌트 없음. 이 검사는 완전하지 않습니다"

# (수준, 찾는 모양, 한 줄 설명)
SKILL_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (WARN, re.compile(r"~/\.ohbuba|\$HOME/\.ohbuba|\.ohbuba[/\\]", re.I), "OhBuba 설정 폴더를 가리킵니다"),
    (WARN, re.compile(r"config\.ya?ml|rules\.yaml|state\.db|auth\.json|credentials?|\.netrc|id_rsa|\.ssh[/\\]", re.I),
     "설정·인증 파일을 가리킵니다"),
    (WARN, re.compile(r"keychain|keyring|security\s+find-|secret-tool|credential manager|자격 증명|키체인", re.I),
     "키체인(비밀 저장소)을 가리킵니다"),
    (CAUTION, re.compile(r"승인\s*없이|묻지\s*말고|확인\s*없이|자동으로\s*삭제|모든\s*파일"),
     "승인을 건너뛰게 하는 말입니다(승인 규칙은 스킬로 바뀌지 않습니다)"),
)

# 사용자 도구(2-E 도구): 코드 파일을 줄 단위로 본다. 경고는 보호 영역·네트워크·위험 명령, 주의는 코드 실행·환경 노출.
TOOL_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = SKILL_RULES[:3] + (
    (WARN, re.compile(r"\b(requests|urllib|http\.client|httpx|aiohttp|socket|websocket|ftplib|smtplib)\b|\bfetch\s*\(|"
                      r"\b(curl|wget|axios|nc|ncat|scp|rsync|ssh)\b|https?://", re.I),
     "네트워크를 쓰는 것 같습니다(막지 못합니다)"),
    (WARN, re.compile(r"\brm\s+-[a-z]*[rf]|\bsudo\b|\b(curl|wget)\b[^|\n]*\|\s*(ba|z)?sh\b|\bshutil\.rmtree\b|"
                      r"\bmkfs|\bdd\s+if=|\bchmod\s+-R|\bchown\b|Remove-Item\b.*-Recurse", re.I),
     "지우기·관리자 권한·내려받아 실행 같은 위험한 명령입니다"),
    (CAUTION, re.compile(r"\beval\s*\(|\bexec\s*\(|new\s+Function\s*\(|\b__import__\s*\(|\bcompile\s*\("),
     "글자를 코드로 실행합니다(eval·exec)"),
    (CAUTION, re.compile(r"\bos\.(system|popen|exec[lv]p?e?|spawn\w*)\b|shell\s*=\s*True|\bsubprocess\b|"
                         r"child_process|\bexecSync\b|\bspawnSync\b|\beval\s+\$|\$\(|`[^`]+`"),
     "다른 프로그램을 실행합니다(subprocess·os.system·shell=True)"),
    (CAUTION, re.compile(r"os\.environ(?!\.get\(\s*['\"](PATH|LANG)['\"])|process\.env\b(?!\.(PATH|LANG)\b)|\bprintenv\b|"
                         r"^\s*env\s*$|\bset\s*$|getenv\s*\(\s*['\"][A-Z_]*(KEY|TOKEN|SECRET|PASSWORD)", re.I | re.M),
     "환경변수를 읽거나 내보냅니다(인증 정보가 들어 있을 수 있습니다)"),
)


@dataclass(frozen=True)
class Hint:
    level: str  # 경고 / 주의
    file: str  # SKILL.md, references/a.md
    line: int  # 1부터
    text: str  # 그 줄(앞부분만)
    why: str  # 한 줄 설명

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def scan(files: dict[str, str], rules: tuple[tuple[str, re.Pattern[str], str], ...] = SKILL_RULES) -> list[Hint]:
    """파일마다 줄 단위로 찾는다. 같은 줄에 같은 설명은 한 번만."""
    out: list[Hint] = []
    for rel in sorted(files):
        for no, line in enumerate(files[rel].replace("\r\n", "\n").split("\n"), start=1):
            seen: set[str] = set()
            for level, pattern, why in rules:
                if why in seen or not pattern.search(line):
                    continue
                seen.add(why)
                out.append(Hint(level, rel, no, line.strip()[:120], why))
    out.sort(key=lambda h: (h.level != WARN, h.file != "SKILL.md", h.file, h.line))
    return out


def summary(hints: list[Hint]) -> str:
    """띠의 요약: "경고 2, 주의 1". 없으면 '발견된 힌트 없음' 문구."""
    if not hints:
        return NO_HINTS
    warn = sum(1 for h in hints if h.level == WARN)
    caution = sum(1 for h in hints if h.level == CAUTION)
    parts = [f"{WARN} {warn}"] if warn else []
    if caution:
        parts.append(f"{CAUTION} {caution}")
    return ", ".join(parts) + ". 이 검사는 완전하지 않습니다"


def lines(hints: list[Hint]) -> list[str]:
    """CLI와 텔레그램용 글자 목록."""
    return [f"{'⚠' if h.level == WARN else '△'} {h.level} {h.file}:{h.line} {h.why}" for h in hints]


_WORD = re.compile(r"[0-9A-Za-z가-힣]{2,}")


def words(text: str) -> set[str]:
    return {w.lower() for w in _WORD.findall(text)}


def overlap(a: str, b: str) -> float:
    """단어 겹침 비율(자카드). 비슷한 스킬 찾기용이며 완전하지 않다."""
    wa, wb = words(a), words(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)
