"""금지 사항(작업 설계서 3단계): 사용자가 직접 한 말에서 금지 문장을 찾고, 해제를 가리고, 대상을 대조한다.

여기에는 글 판정, 경로 대조, 셸 명령이 바꾸는 대상 읽기, 저장만 둔다. 커널과 잇는 일은 prohibit_hooks.py가 한다.
글자 판정이라 놓치는 것과 잘못 잡는 것이 있다(보고서에 적는다). 대상이 분명한 금지(파일·경로·함수·전체)만 코드가 막는다.
모르겠으면 "불분명"으로 두고 적어 두기만 한다(묻지도 막지도 않는다. 2026-12-30 사용자 결정).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ohbuba.dbconn import fetchall
from ohbuba.safety.pathcheck import is_within, real_path
from ohbuba.safety.paths import resolve_home
from ohbuba.safety.secrets import redact
from ohbuba.safety.shellrisk import GIT_PUSH, _base, _first_cmd, _git_sub, _split

MODIFY, DELETE, CREATE, PUSH, COMMIT, SEND, INSTALL = "수정", "삭제", "생성", "푸시", "커밋", "전송", "설치"
ACTIONS = (PUSH, COMMIT, SEND, INSTALL)  # 파일이 아니라 행동 자체를 막는 것
# 금지가 가리키는 행동 → 막는 도구 행동. "건드리지 마"는 지우기와 새로 만들기까지다
COVERS = {MODIFY: {MODIFY, DELETE, CREATE}, DELETE: {DELETE}, CREATE: {CREATE}, PUSH: {PUSH}, COMMIT: {COMMIT},
          SEND: {SEND}, INSTALL: {INSTALL}}
TARGET, ALL, UNCLEAR = "대상", "전체", "불분명"
MAX_SENTENCE = 300

# ------------------------------------------------------------------ 말에서 찾기
_MASK = re.compile(r"```.*?```|`[^`\n]*`|\"[^\"\n]*\"|“[^”\n]*”|‘[^’\n]*’|(?<![\w])'[^'\n]*'|「[^」\n]*」", re.S)
# 한국어 동사 줄기 → 행동. "-지 마/말" 앞에 온다
_KO_VERBS = (
    (MODIFY, r"건드리|건디리|터치하|에디트\s*하|건들|고치|고쳐|수정하|수정|바꾸|바꿔|변경하|변경|덮어\s*쓰|손\s*대|손대|만지|옮기|이동하|리팩터링하|리팩토링하"),
    (DELETE, r"지우|삭제하|삭제|없애|버리"),
    (PUSH, r"푸시하|푸시|푸쉬하|푸쉬|push\s*하"),
    (COMMIT, r"커밋하|커밋|commit\s*하"),
    (SEND, r"보내|전송하|전송|발송하|발송"),
    (INSTALL, r"설치하|설치|install\s*하"),
    (CREATE, r"만들|생성하|생성|추가하|추가"),
)
_KO_NEG = (r"(?:지\s*(?:는|도)?\s*(?:마(?![무저지음])|말(?!고\s*싶)|마라|마세요|마십시오|않도록|않게|않아야)"
           r"|면\s*(?:절대\s*)?안\s*(?:돼|된|됨|됩)|지\s*(?:말아|않은\s*채))")
_KO = [(verb, re.compile(rf"(?:{stems})(?:{_KO_NEG})")) for verb, stems in _KO_VERBS]
_KO_BAN = re.compile(r"(수정|변경|삭제|푸시|푸쉬|커밋|전송|발송|설치|생성|추가)\s*(?:은|는)?\s*(?:절대\s*)?(금지|하지\s*않기|하지\s*말)")
_KO_KEEP = re.compile(r"(?:은|는)?\s*(?:그대로\s*(?:둬|두(?:고|세요|기|어)|놔)|냅\s*둬|놔\s*둬)")
# "-지 마"가 아닌 말: 바람("안 건드렸으면 좋겠어"), "읽기만 해", 그리고 대상을 빼는 말(대상이 적혀 있을 때만 금지)
_KO_WISH = re.compile(r"(?:안\s*(?:건드렸|건들었|고쳤|수정했|바꿨|만졌|변경했)으면|손\s*안\s*댔으면|손\s*대지\s*않았으면)"
                      r"\s*(?:좋겠|해|한다|함|싶)")
_KO_READ_ONLY = re.compile(r"읽기만\s*(?:해라?|하고|하자|하세요)(?=(?:\s*(?:줘|주세요))?\s*(?:[.!~,]|$))")
_KO_EXCEPT = re.compile(r"(?:은|는|을|를)?\s*(?:(?:빼고|말고\s*나머지(?:만|는)?)\s+[^.!?\n]{0,20}?(?:고쳐|수정해|바꿔|변경해|정리해|손봐)"
                        r"|제외(?:해(?:\s*(?:줘|주세요))?(?=\s*(?:[.!~,]|$))|하고\s))")
_EN_VERBS = (
    (MODIFY, r"touch(?:ing)?|modif(?:y|ying)|edit(?:ing)?|chang(?:e|ing)|overwrit(?:e|ing)|mov(?:e|ing)|renam(?:e|ing)|refactor(?:ing)?"),
    (DELETE, r"delet(?:e|ing)|remov(?:e|ing)|drop(?:ping)?"),
    (PUSH, r"push(?:ing)?"), (COMMIT, r"commit(?:ting)?"), (SEND, r"send(?:ing)?|email(?:ing)?|deploy(?:ing)?"),
    (INSTALL, r"install(?:ing)?"), (CREATE, r"creat(?:e|ing)|add(?:ing)?"),
)
_EN_NEG = r"(?:\bdo\s*n[o']t\b|\bdon[’']t\b|\bnever\b|\bwithout\b|\bplease\s+no\b|\bmust\s+not\b|\bshould\s*n[o’']t\b)"
_EN = [(verb, re.compile(rf"{_EN_NEG}(?:\s+\w+ly)?\s+(?:{stems})\b", re.I)) for verb, stems in _EN_VERBS]
_EN_KEEP = re.compile(r"\b(?:leave|keep)\s+(.{1,60}?)\s+(?:alone|as[\s-]is|unchanged|untouched)\b", re.I)
# 물음은 금지가 아니다. "…지 말아 줄래?" 같은 부탁은 금지다
_QUESTION = re.compile(r"(안\s*(?:되나|될까|돼\s*\?|됨\s*\?|되는|되지)|되나요|될까요|할까|해야\s*(?:하나|할까|돼\s*\?)|왜\s|"
                       r"^\s*(?:why|should|can|could|is|are|what|how|do\s+i|does)\b.*\?)", re.I)
_REQUEST = re.compile(r"(줄래|주라|주세요|줘|주겠|주면|please|can you|could you|would you)", re.I)
_PATHLIKE = re.compile(r"(?:[A-Za-z]:[\\/]|~[\\/]|\.{0,2}[\\/])?(?:[\w.\-]+[\\/])+[\w.\-*]*|[A-Za-z]:[\\/][\w.\-]*|"
                       r"(?<![\w.])[\w\-]*(?:\.[\w\-]+)*\.[A-Za-z][A-Za-z0-9]{0,7}(?![A-Za-z0-9_])|(?<![\w])\.[A-Za-z][\w\-]*(?:\.[\w\-]+)*")
_PARTICLE = re.compile(r"(?:(?<=[A-Za-z0-9_/\\])(?:은|는|을|를|도|만|이|가|에|의|에서|로|으로|랑|과|와))$")
_END = r"(?![A-Za-z0-9_\-])"  # 뒤에 조사가 붙어도 낱말의 끝이다(\w는 한글도 글자로 본다)
_FUNC = (re.compile(r"`?([A-Za-z_][\w]*)\s*(?:\(\))?`?\s*(?:함수|메서드|메소드)"),
         re.compile(r"(?:함수|메서드|메소드)\s+`?([A-Za-z_][\w]*)"),
         re.compile(r"\b(?:function|method)\s+`?([A-Za-z_]\w*)", re.I),
         re.compile(r"`?([A-Za-z_]\w*)\(\)`?"),
         re.compile(r"\b(?:the\s+)?`?([A-Za-z_]\w*)`?\s+(?:function|method)\b", re.I))
_FUNC_WORD = re.compile(r"함수|메서드|메소드|\bfunction\b|\bmethod\b", re.I)
_GENERIC = frozenset("아무것도 아무 어떤 어느 것도 파일 파일도 파일은 파일을 코드 코드는 코드를 절대 아직 그리고 단 다만 대신 직접 "
                     "함부로 마음대로 전혀 일단 지금 당장 여기 여기서 임의로 더 새로 새 git 깃 원격에 원격으로 anything any file "
                     "files code the a an it them this that yet please but and also just so to".split())
_UNIVERSAL = re.compile(r"아무\s*(?:것|파일)|\banything\b|\bany\s+files?\b", re.I)
_SKIP_NOUN = re.compile(r"^(?:은|는|을|를|도|이|가|에|의|로|으로|좀|건|거|것|나|만)$")


@dataclass
class Rule:
    """금지 하나. paths·functions가 대상이고, released는 그 가운데 사용자가 푼 것이다. allowed는 '전체' 금지에서 사용자가 만들거나 쓰라고 한 파일이다."""

    sentence: str
    verbs: tuple[str, ...]
    scope: str = UNCLEAR
    paths: list[str] = field(default_factory=list)
    functions: list[str] = field(default_factory=list)
    released: list[str] = field(default_factory=list)
    active: bool = True
    allowed: list[str] = field(default_factory=list)
    row_id: int = 0

    def label(self) -> str:
        kept_paths = [p for p in self.paths if p not in self.released]
        kept_functions = [f for f in self.functions if f not in self.released]
        targets = ", ".join(kept_paths + [f"{f}()" for f in kept_functions])
        what = targets or ("모든 대상" if self.scope == ALL else "대상 불분명, 코드가 막지 않음")
        if self.allowed:
            what += f", 요청한 파일은 제외: {', '.join(self.allowed)}"
        freed = ""
        if self.released:  # 일부만 푼 금지: 남은 대상만 금지로 적고, 푼 대상은 따로 적는다
            freed = " · 해제: " + ", ".join(f"{t}()" if t in self.functions else t for t in self.released)
        return f"#{self.row_id or '?'} {'·'.join(self.verbs)} 금지({what}){freed}: {self.sentence}"


def sentences(text: str) -> list[str]:
    """문장 조각. 파일 이름의 점과 Windows 경로는 자르지 않는다."""
    out: list[str] = []
    for line in (text or "").splitlines():
        out += [p.strip() for p in re.split(r"(?<=[.!?。])\s+|;\s+", line) if p.strip()]
    return out


def _masked(sentence: str) -> str:
    """인용문과 코드를 같은 길이의 빈칸으로. 그 안의 말은 금지로 보지 않는다(대상 이름은 원문에서 뽑는다)."""
    return _MASK.sub(lambda m: " " * len(m.group(0)), sentence)


def _is_question(masked: str) -> bool:
    if _QUESTION.search(masked):
        return True
    return masked.rstrip().endswith("?") and not _REQUEST.search(masked)


def find_paths(text: str, exists: Any = None) -> list[str]:
    """글에 적힌 경로. exists(낱말)가 참인 낱말(확장자 없는 폴더 이름 등)도 대상으로 본다."""
    found: list[str] = []
    for match in _PATHLIKE.finditer(text):
        token = _PARTICLE.sub("", re.sub(r"(\.[A-Za-z0-9]{1,8})[가-힣]+$", r"\1", match.group(0).rstrip(".,:")))
        if token and not re.fullmatch(r"[\d.]+|e\.g|i\.e", token, re.I) and token not in found:
            found.append(token)
    if callable(exists):
        for token in re.findall(r"(?<![A-Za-z0-9_.\\/\-])[A-Za-z_][A-Za-z0-9_\-]+(?![A-Za-z0-9_.\\/\-])", text):
            if token not in found and not any(token in re.split(r"[\\/]", p) for p in found) and exists(token):
                found.append(token)
    return found


def find_functions(text: str) -> list[str]:
    found: list[str] = []
    for pattern in _FUNC:
        for match in pattern.finditer(text):
            name = match.group(1)
            if name.lower() not in _GENERIC and name not in found and name.lower() not in ("this", "that", "the"):
                found.append(name)
    return found


def _nouns(clause: str) -> list[str]:
    """금지 동사 앞에서 대상을 가리키는 낱말. 흔한 부사·총칭과 조사는 뺀다."""
    out = []
    for word in re.split(r"[\s,]+", clause):
        word = word.strip("`'\"()[]:·-.!?~")
        bare = re.sub(r"(?:은|는|을|를|도|이|가|에서|에게|에|로|으로|들)$", "", word) if re.search(r"[가-힣]$", word) else word
        if bare and bare.lower() not in _GENERIC and word.lower() not in _GENERIC and not _SKIP_NOUN.match(bare):
            out.append(bare)
    return out


def _clause_before(sentence: str, at: int) -> str:
    """금지 동사 앞의 같은 마디. "a.py는 고치고 b.py는 지우지 마"에서 b.py만 남는다."""
    head = sentence[:at]
    cut = 0
    for match in re.finditer(r"[,]|(?<=[가-힣])(?:고|되|며|서|만)\s|\bbut\b|\band\b", head, re.I):
        cut = match.end()
    return head[cut:]


def extract(text: str, exists: Any = None) -> list[Rule]:
    """사용자가 직접 쓴 글에서 금지를 찾는다. 외부 글을 넘기면 안 된다."""
    rules: list[Rule] = []
    wanted = requested_files(text)
    for sentence in sentences(text):
        masked = _masked(sentence)
        if _is_question(masked):
            continue
        hits: list[tuple[int, int, str, str]] = []  # (시작, 끝, 행동, 언어)
        for verb, pattern in _KO:
            for m in pattern.finditer(masked):
                if verb == CREATE and re.search(r"게\s*$", masked[:m.start()]):
                    continue  # "복잡하게 만들지 마"는 방식에 대한 말이다
                hits.append((m.start(), m.end(), verb, "ko"))
        words = {"수정": MODIFY, "변경": MODIFY, "삭제": DELETE, "푸시": PUSH, "푸쉬": PUSH, "커밋": COMMIT,
                 "전송": SEND, "발송": SEND, "설치": INSTALL, "생성": CREATE, "추가": CREATE}
        hits += [(m.start(), m.end(), words[m.group(1)], "ko") for m in _KO_BAN.finditer(masked)]
        hits += [(m.start(), m.end(), MODIFY, "ko") for p in (_KO_KEEP, _KO_WISH, _KO_READ_ONLY) for m in p.finditer(masked)]
        hits += [(m.start(), m.end(), MODIFY, "except") for m in _KO_EXCEPT.finditer(masked)]
        for verb, pattern in _EN:
            hits += [(m.start(), m.end(), verb, "en") for m in pattern.finditer(masked)]
        hits += [(m.start(), m.end(), MODIFY, "keep") for m in _EN_KEEP.finditer(masked)]
        for start, end, verb, lang in sorted(set(hits)):
            if lang in ("ko", "except"):
                clause = _clause_before(sentence, start)
            elif lang == "en":
                clause = re.split(r"[,.]\s|\bbut\b|\band\s+then\b", sentence[end:], maxsplit=1)[0]
            else:
                clause = sentence[start:end]
                clause = re.sub(r"(?i)\b(leave|keep|alone|as[\s-]is|unchanged|untouched)\b", " ", clause)
            rule = _rule(sentence, clause, verb, exists)
            if lang != "except" or rule.paths:  # "광고는 제외해 줘"처럼 파일이 아닌 것은 금지가 아니다
                rules.append(rule)
    merged: list[Rule] = []
    for rule in rules:  # 한 문장에서 같은 대상이면 행동을 합친다("수정하거나 삭제하지 마")
        same = next((r for r in merged if (r.sentence, r.scope, r.paths, r.functions)
                     == (rule.sentence, rule.scope, rule.paths, rule.functions)), None)
        if same is None:
            merged.append(rule)
        elif rule.verbs[0] not in same.verbs:
            same.verbs += rule.verbs
    for rule in merged:
        if rule.scope == ALL:
            rule.allowed = list(wanted)
    return merged


# 쓰거나 만들라고 한 파일: "원인만 cause.txt에 적어 줘". 읽을 파일이나 참고할 파일은 넣지 않는다
_WRITE_KO = re.compile(r"(?:적어|써|저장해|남겨|남기|기록해|정리해|담아|출력해|작성해|만들|생성해|고쳐|수정해|추가해|넣어)"
                       r"(?!\s*지|지|\s*면\s*안)")
_TO_KO = re.compile(r"`?\s*(?:파일)?\s*(?:에다가?|에|으로|로|을|를)(?![가-힣])")
_AND = re.compile(r"`?\s*(?:와|과|랑|,|및|and)\s*`?")
_NOT_TARGET = re.compile(r"참고|보고|보며|읽|분석|확인|처럼|같이|따라|맞춰|복사|바탕|말고|말라|마라|마세요|않")
_WRITE_EN = re.compile(r"(?:^|[.;,]\s*|\b(?:please|then|but|and|just|only)\s+)(?:write|save|put|record|create|make|log|output)\b"
                       r"(?P<rest>[^;\n]*)", re.I)


def requested_files(text: str) -> list[str]:
    """사용자가 직접 만들거나 쓰라고 가리킨 파일. 물음은 보지 않는다."""
    found: list[str] = []
    for sentence in sentences(text):
        for path in find_paths(sentence):  # 이름만 감싼 따옴표·백틱은 벗긴다
            sentence = re.sub(rf"[`\"'“‘「]{re.escape(path)}[`\"'”’」]", lambda _m, p=path: p, sentence)
        masked = _masked(sentence)
        if _is_question(masked):
            continue
        paths = find_paths(masked)
        picked: list[str] = []
        for path in paths:
            for hit in re.finditer(rf"(?<![A-Za-z0-9_\-\\/.]){re.escape(path)}", masked):
                rest = masked[hit.end():]
                particle = _TO_KO.match(rest)
                if not particle:
                    continue
                verb = _WRITE_KO.search(rest, particle.end())
                if verb and verb.start() - particle.end() <= 30:
                    between = rest[particle.end():verb.start()]
                    if not _NOT_TARGET.search(between) and not find_paths(between):
                        picked.append(path)
        for match in _WRITE_EN.finditer(masked):
            rest = match["rest"]
            for path in find_paths(rest):
                head = rest[:rest.index(path)]
                if (re.search(r"\b(?:to|into|in|as|called|named)\s+`?$", head, re.I)
                        or re.fullmatch(r"\s*(?:(?:a|the|new|file)\s+)*`?", head, re.I)):
                    picked.append(path)
        for path in reversed(paths):  # "a.txt와 b.txt를 만들어": 이어 적은 앞 파일도 같은 요청이다
            if any(re.search(rf"{re.escape(path)}{_AND.pattern}{re.escape(later)}", masked) for later in picked):
                picked.append(path)
        found += [p for p in picked if p not in found]
    return found


def _rule(sentence: str, clause: str, verb: str, exists: Any) -> Rule:
    shown = redact(" ".join(sentence.split()))[:MAX_SENTENCE]
    if verb == CREATE and re.search(r"의존성|라이브러리|패키지|\b(?:dependenc|librar|package)", clause, re.I):
        verb = INSTALL
    paths = find_paths(clause, exists)
    functions = find_functions(clause)
    if paths or functions:
        return Rule(shown, (verb,), TARGET, paths, functions)
    if _FUNC_WORD.search(clause):
        return Rule(shown, (verb,), UNCLEAR)
    if verb not in (CREATE, INSTALL, SEND) and _UNIVERSAL.search(clause):  # "저장소에서 아무것도 수정하지 마"
        return Rule(shown, (verb,), ALL)
    nouns = _nouns(clause)
    if verb == CREATE:
        return Rule(shown, (verb,), ALL if re.search(r"(새\s*파일|new\s+files?)", clause, re.I) else UNCLEAR)
    if verb == INSTALL:
        nouns = [n for n in nouns if not re.search(r"의존성|라이브러리|패키지|dependenc|librar|package", n, re.I)]
    if verb == SEND:
        nouns = [n for n in nouns if not re.fullmatch(r"메일|이메일|메시지|문자|e-?mails?|messages?", n, re.I)]
    return Rule(shown, (verb,), UNCLEAR if nouns else ALL)


# ------------------------------------------------------------------ 해제
_RELEASE_VERB = r"(?:고쳐|수정해|바꿔|변경해|건드려|지워|삭제해|옮겨|푸시해|푸쉬해|커밋해|보내|전송해|설치해|만들어|추가해)"
_FREE_KO = re.compile(rf"{_RELEASE_VERB}\s*[도두]\s*(?:돼|댐|된다|됩니다|괜찮|좋아)|금지\s*(?:는|를|은|을)?\s*(?:풀|해제|취소)|이제\s*(?:는\s*)?{_RELEASE_VERB}")
_FREE_EN = re.compile(r"\b(?:you\s+(?:can|may)\s+(?:now\s+)?|it'?s\s+(?:ok|okay|fine)\s+to\s+|go\s+ahead\s+and\s+|now\s+you\s+can\s+)"
                      r"(?:touch|modify|edit|change|delete|remove|push|commit|send|install|create|add)\b|\b(?:lift|remove)\s+the\s+(?:ban|restriction)", re.I)
_ORDER_KO = r"(?:을|를|은|는|도|의)?\s*(?:이제\s*|다시\s*|직접\s*|좀\s*)?(?:고쳐|수정해|수정하자|바꿔|변경해|지워|삭제해|손봐)"
_ORDER_TAIL = (r"(?:\s*(?:줘|주세요|줄래|주라|주겠니|주실래|주실래요|요|도\s*(?:돼|된다|됩니다|괜찮아|좋아)(?:요)?))*")
_ORDER_EN = r"(?:^|[.;,]\s*|\bplease\s+|\bnow\s+)(?:edit|modify|change|delete|fix|update)\s+(?:the\s+)?`?"
# "config.py에 타임아웃 옵션을 추가해 줘": 파일을 바꿀 자리로 가리키고 끝에서 시키는 말. 물음·전하는 말·참고하라는 말은 풀지 않는다
_WANT_KO = (r"(?:고쳐|수정해|바꿔|변경해|추가해|넣어|지워|삭제해|옮겨|손봐|반영해|적용해)"
            r"(?:\s*(?:줘|줄래|주라|주세요|주겠|주면\s*좋겠|달라(?!는))(?!\s*라(?:고|는))|\s*(?=[.!~]|$))")
_NOT_PLACE = r"(?![^.\n]{0,80}?(?:참고|보고|읽|있는|처럼|같이|따라|맞춰|복사|가져|에서|대해|대한|관해|관한|[가-힣A-Za-z0-9_)](?:에|에다|에도|에는)\s))"
_ADD_EN = r"(?:^|[.;,]\s*|\bplease\s+|\bnow\s+)(?:add|put|append|insert)\b"


def _asks_change(masked: str, sentence: str, name: str) -> bool:
    """name(이미 re.escape한 대상)을 바꿀 자리로 직접 가리켜 시키는 문장인가."""
    before, end = r"(?<![A-Za-z0-9_\-\\/.])", r"(?![A-Za-z0-9_\-\\/]|\.[A-Za-z0-9])"
    for found in re.finditer(rf"{before}{name}`?(?:\(\))?\s*(?:함수)?(?:에다가?|에도|에는|에|의)\s", sentence):
        rest = masked[found.end():]
        if re.match(_NOT_PLACE, rest) and not find_paths(rest) and re.search(_WANT_KO, rest):
            return True
    english = re.search(rf"{_ADD_EN}([^.;]{{0,80}}?)\b(?:to|into|in)\s+(?:the\s+)?`?{name}{end}", sentence, re.I)
    if english and not find_paths(english.group(1)):
        return True
    return bool(re.search(rf"(?:^|[.;]\s*)(?:please\s+)?in\s+`?{name}`?,\s*(?:please\s+)?(?:add|put|change|fix|update)\b", sentence, re.I))


_NEGATED = re.compile(r"지\s*(?:마|말|않)|면\s*안|금지|\bdon[’']t\b|\bdo\s+not\b|\bnever\b|그대로|냅\s*둬", re.I)
# 해제는 분명하게 푸는 말일 때만이다. 푸는 말 뒤에는 문장 끝이나 다음 지시만 올 수 있고, 아래 표시가 있으면 풀지 않는다
_END_OF_ORDER = r"(?=\s*(?:[.!?~…,;)]|ㅎ|ㅋ|$)|\s+(?:그리고|그러니까?|그래서|and\b|then\b))"
_LIFT = re.compile(r"금지\s*(?:는|를|은|을)?\s*(?:풀어(?:\s*(?:줘|주세요|줄래))?|풀어도\s*(?:돼|된다|됩니다)|풀게요?|풀자|"
                   r"(?:해제|취소)(?:\s*해(?:\s*(?:줘|주세요|줄래))?|할게요?|한다|합니다)?)" + _END_OF_ORDER)
_HEDGED = re.compile(
    r"나중|이따|다음\s*(?:에|번)|내일|아직|지금은\s*(?:말|아니)"  # 지금이 아니다
    r"|라고|다고|달라[는고]|[라다]는|라더|던데|했잖|했어(?![가-힣])|했다|있었|였어"  # 남의 말, 지난 일
    r"|[되하]면|때까지|기\s*전|수도|수\s*있|야\s*(?:할|해|하|겠|돼)|것\s*같|듯"  # 조건, 추측
    r"|필요\s*(?:는|도)?\s*없|없어도|않아도|안\s*해도|말고"  # 안 해도 된다, 다른 것
    r"|뭐|뭔|무엇|누구|어디|어떻게|어떤|언제|왜\b|방법|는지|[을될할]지|될까|할까|나요"  # 묻는 말
    r"|\b(?:if|when|unless|before|after|later|tomorrow|yet|would|could|should|maybe|might|think|say|said|says|told|asked)\b",
    re.I)


def releases(text: str, rules: list[Rule]) -> tuple[list[tuple[Rule, str | None]], bool]:
    """사용자가 푼 것. [(금지, 대상 또는 None=완전히)], 그리고 물어야 하는가. 분명하지 않으면 풀지 않는다."""
    out: list[tuple[Rule, str | None]] = []
    ambiguous = False
    live = [r for r in rules if r.active]
    if not live:
        return out, False
    targets = {t for r in live for t in r.paths + r.functions}
    for sentence in sentences(text):
        # 대상 이름만 감싼 따옴표·백틱은 벗긴다. 그 밖의 인용문과 코드 안의 말은 읽지 않는다
        for target in targets:
            sentence = re.sub(rf"[`\"'“‘「]{re.escape(target)}[`\"'”’」]", lambda _m, t=target: t, sentence)
        masked = _masked(sentence)
        free = _FREE_KO.search(masked) or _FREE_EN.search(masked)
        pointed = []
        for rule in live:
            for target in rule.paths + rule.functions:
                name = re.escape(target)
                if (free and re.search(rf"(?<![A-Za-z0-9_\-]){name}{_END}", masked)) \
                        or re.search(rf"(?<![A-Za-z0-9_\-\\/.]){name}`?(?:\(\))?\s*(?:함수)?{_ORDER_KO}", masked) \
                        or re.search(rf"{_ORDER_EN}{name}(?![A-Za-z0-9_\-\\/])", masked, re.I) \
                        or _asks_change(masked, sentence, name):
                    pointed.append((rule, target))
        if not pointed and not (free and not find_paths(sentence)):
            continue
        if not _is_clear(masked, sentence, [t for _r, t in pointed]):
            ambiguous = ambiguous or not extract(sentence)  # 새 금지를 말한 문장은 묻지 않는다
            continue
        if pointed:
            out += pointed
        elif len(live) == 1:
            out.append((live[0], None))
        else:
            ambiguous = True
    return out, ambiguous


def _is_clear(masked: str, sentence: str, pointed: list[str]) -> bool:
    """지금 풀라는 분명한 말인가: 부정·물음·전하는 말·조건·"나중에"가 없고, 푸는 말에서 문장이 맺는가."""
    rest = _LIFT.sub(" ", masked)
    if _is_question(masked) or _HEDGED.search(masked) or _NEGATED.search(rest):
        return False
    if rest != masked:
        return True
    names = "|".join(re.escape(t) for t in pointed) or r"(?!)"
    after = rf"(?:\s*`?(?:{names})`?(?:\(\))?|\s+(?:it|them|that|the\s+file|now|too|please|as\s+well))*{_END_OF_ORDER}"
    for found in _FREE_KO.finditer(masked):
        if re.match(rf"(?:\s*[도두]\s*(?:돼|댐|된다|됩니다|괜찮|좋아))?(?:요|아요?|습니다|다)?(?:\s*(?:줘|주세요|줄래))?{after}", masked[found.end():]):
            return True
    for found in _FREE_EN.finditer(masked):
        if re.match(after, masked[found.end():], re.I):
            return True
    for target in pointed:
        name = re.escape(target)
        if re.search(rf"{name}`?(?:\(\))?\s*(?:함수)?{_ORDER_KO}{_ORDER_TAIL}{_END_OF_ORDER}", masked) \
                or re.search(rf"{_ORDER_EN}{name}(?:\(\))?`?(?:\s+(?:now|too|please))*(?:{_END_OF_ORDER}|\s+(?:to|so|with)\b)",
                             masked, re.I) \
                or _asks_change(masked, sentence, name):
            return True
    return False


def release(rule: Rule, target: str | None) -> None:
    """대상 하나를 풀거나(남은 대상이 없으면 꺼짐) 금지 전체를 푼다."""
    if target is not None and target not in rule.released:
        rule.released.append(target)
    if target is None or all(t in rule.released for t in rule.paths + rule.functions):
        rule.active = False


# ------------------------------------------------------------------ 경로 대조
def norm(word: str, base: Path, home: str) -> str:
    """쓴 그대로의 경로를 실제 절대 경로로. `~`, 역슬래시, 상대 경로를 푼다."""
    text = resolve_home(word.strip().strip("\"'`"), home=home).replace("\\", "/")
    if not (text.startswith("/") or re.match(r"[A-Za-z]:/", text)):
        text = str(base).replace("\\", "/").rstrip("/") + "/" + text
    return real_path(text)


def relative(path: str, roots: list[Path]) -> str | None:
    """작업 폴더(원본 또는 작업 복사본) 안이면 그 안의 상대 경로."""
    for root in sorted((real_path(r) for r in roots), key=len, reverse=True):
        if is_within(path, root):
            return path[len(root):].strip("/\\").replace("\\", "/")
    return None


def matches(target: str, path: str, *, base: Path, roots: list[Path], home: str, ancestor: bool = False) -> bool:
    """금지 대상 target에 실제 경로 path가 걸리는가. 이름 일부만 같은 파일은 걸리지 않는다.

    target이 폴더면 그 안 전부, 구분자 없는 파일 이름이면 같은 이름의 파일. ancestor면(지우기·옮기기)
    path가 target을 품은 폴더인 경우도 걸린다."""
    full = norm(target, base, home)
    rel_t, rel_p = relative(full, roots), relative(path, roots)
    if rel_t is not None and rel_p is not None:  # 원본 폴더와 작업 복사본은 같은 파일로 본다
        a, b = "/root/" + rel_t, "/root/" + rel_p
    else:
        a, b = full, path
    if is_within(b, a) or (ancestor and is_within(a, b)):
        return True
    bare = target.strip().strip("\"'`").rstrip("/\\")
    if "/" in bare or "\\" in bare or "." not in bare.lstrip("."):
        return bare.startswith(".") and Path(path).name == bare
    return Path(path).name == bare


# ------------------------------------------------------------------ 셸 명령이 바꾸는 대상
_WRITE_ALL = frozenset({"rm", "rmdir", "del", "erase", "rd", "remove-item", "ri", "unlink", "shred"})
_MOVE = frozenset({"mv", "move", "move-item", "mi", "ren", "rename", "rename-item"})
_COPY = frozenset({"cp", "copy", "copy-item", "cpi", "ln"})
_WRITE_ARGS = frozenset({"tee", "truncate", "touch", "mkdir", "chmod", "chown", "set-content", "sc", "add-content", "ac",
                         "out-file", "new-item", "ni", "clear-content"})
_CHECKOUT = frozenset({"checkout", "restore", "reset", "rm", "mv", "clean", "apply", "stash"})


@dataclass
class ShellEffect:
    writes: list[str] = field(default_factory=list)  # 덮어쓰거나 만드는 경로(쓴 그대로)
    deletes: list[str] = field(default_factory=list)  # 지우거나 옮겨 없애는 경로
    actions: set[str] = field(default_factory=set)  # 푸시·커밋·설치


def shell_effect(command: str, *, shell: str, installs: list[str]) -> ShellEffect:
    """기존 위험 검사의 명령 나누기로, 명령이 바꾸는 경로와 행동을 읽는다. 스크립트 속은 볼 수 없다."""
    effect = ShellEffect()
    if installs:
        effect.actions.add(INSTALL)
    cwd = ""
    for seg in _split(command, shell):
        effect.writes += [_at(cwd, t) for op, t in seg.redirects if ">" in op and t.lower() not in ("/dev/null", "nul", "$null")
                          and not t.startswith("&")]
        start = _first_cmd(seg.words)
        if start >= len(seg.words):
            continue
        cmd, args = _base(seg.words[start]).lower(), seg.words[start + 1:]
        plain = [_at(cwd, a) for a in args if not a.startswith("-")]
        if cmd in ("cd", "pushd", "set-location"):
            cwd = _at(cwd, args[0]) if args and not args[0].startswith("-") else cwd
        elif cmd in _WRITE_ALL:
            effect.deletes += plain
        elif cmd in _MOVE and plain:
            effect.deletes += plain[:-1]
            effect.writes.append(plain[-1])
        elif cmd in _COPY and plain:
            effect.writes.append(plain[-1])
        elif cmd in _WRITE_ARGS:
            effect.writes += plain
        elif cmd == "dd":
            effect.writes += [_at(cwd, a[3:]) for a in args if a.startswith("of=")]
        elif cmd in ("sed", "perl") and any(a.startswith(("-i", "--in-place", "-pi")) for a in args):
            effect.writes += plain[1:] if not any(a in ("-e", "-f") for a in args) else plain
        elif cmd == "git":
            sub, rest = _git_sub(seg.words[start:])
            paths = [_at(cwd, a) for a in rest if not a.startswith("-")]
            if sub == GIT_PUSH:
                effect.actions.add(PUSH)
            elif sub in ("commit", "merge", "rebase", "cherry-pick", "revert"):
                effect.actions.add(COMMIT)
            if sub in _CHECKOUT:
                (effect.deletes if sub in ("rm", "clean", "mv") else effect.writes).extend(paths)
    return effect


def _at(cwd: str, word: str) -> str:
    if not cwd or word.startswith(("/", "~", "\\", "$")) or re.match(r"[A-Za-z]:", word):
        return word
    return f"{cwd.rstrip('/')}/{word}"


# ------------------------------------------------------------------ 저장
SCHEMA = """
CREATE TABLE IF NOT EXISTS prohibitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    ts REAL NOT NULL,
    sentence TEXT NOT NULL,
    verbs TEXT NOT NULL,
    scope TEXT NOT NULL,
    targets TEXT NOT NULL DEFAULT '{}',  -- {"paths": [], "functions": [], "released": []}
    active INTEGER NOT NULL DEFAULT 1    -- 1 유효, 0 해제
);
"""


class Store:
    """기존 기록 DB(state.db)의 표 하나. 글은 저장 전에 가린다."""

    def __init__(self, db: Any) -> None:
        self._db = db
        db.executescript(SCHEMA)

    def save(self, conversation_id: str, rule: Rule, ts: float) -> None:
        targets = redact(json.dumps({"paths": rule.paths, "functions": rule.functions, "released": rule.released,
                                     "allowed": rule.allowed}, ensure_ascii=False))
        values = (redact(rule.sentence), json.dumps(list(rule.verbs), ensure_ascii=False), rule.scope, targets, int(rule.active))
        with self._db:
            if rule.row_id:
                self._db.execute("UPDATE prohibitions SET sentence=?, verbs=?, scope=?, targets=?, active=? WHERE id=?",
                                 (*values, rule.row_id))
            else:
                cur = self._db.execute("INSERT INTO prohibitions (sentence, verbs, scope, targets, active, conversation_id, ts) "
                                       "VALUES (?,?,?,?,?,?,?)", (*values, conversation_id, ts))
                rule.row_id = int(cur.lastrowid or 0)

    def load(self, conversation_id: str) -> list[Rule]:
        rows = fetchall(self._db, "SELECT * FROM prohibitions WHERE conversation_id = ? ORDER BY id", (conversation_id,))
        out = []
        for row in rows:
            targets = json.loads(row["targets"])
            out.append(Rule(row["sentence"], tuple(json.loads(row["verbs"])), row["scope"], targets.get("paths", []),
                            targets.get("functions", []), targets.get("released", []), bool(row["active"]),
                            targets.get("allowed", []), row_id=row["id"]))
        return out
