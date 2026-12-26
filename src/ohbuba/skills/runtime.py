"""한 커널의 스킬 실행 상태: 대화마다 고정한 목록, 이번 대화의 불러오기 횟수, 예약이 허용한 스킬, 검토 카드 호출."""

from __future__ import annotations

import difflib
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from ohbuba.errors import ToolError
from ohbuba.skills.mention import mentioned
from ohbuba.skills.meta import SkillMeta, list_line
from ohbuba.skills.prompt import load_text, ref_text
from ohbuba.skills.store import REF_DIR, SKILL_FILE, SkillStore

FIND_LIMIT = 3
# 설명에 흔히 나와 스킬을 가려 주지 못하는 낱말(후보를 고를 때 세지 않는다)
_COMMON = frozenset("만들 만들기 해줘 해주 사용 사용자 작업 파일 내용 경우 정리 하기 때는 때만 않는 않을 요청 결과 스킬 "
                    "the and for with use when this that not you 있는 없는 대한 위한".split())

def _hangul(ch: str) -> bool:
    return "\uac00" <= ch <= "\ud7a3"


_PARTICLE = re.compile(r"(?<=[가-힣]{2})(으로|에서|을|를|은|는|이|가|의|에|로|과|와)$")


def _squeezed(text: str) -> str:
    return "".join(str(text).lower().split())


def _said(word: str, message: str) -> bool:
    """message에 word가 있는가. 영문 낱말은 다른 낱말의 일부면 아니다. 한글은 조사가 붙어도 맞는다."""
    if word.isascii():
        return re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", message) is not None
    return word in message


def _keywords(text: str) -> set[str]:
    found = (_PARTICLE.sub("", w) for w in re.findall(r"[a-z0-9]{3,}|[가-힣]{2,}", text.lower()))
    return {w for w in found if w not in _COMMON}


def particle_stripped(keyword: str) -> str:
    """'보고서를' → '보고서'. 마지막 낱말이 두 글자 이상이고 한글로 끝날 때만. 아니면 빈 문자열(재시도 없음)."""
    text = str(keyword).strip()
    last = text.split()[-1] if text else ""
    if len(last) < 2 or not _hangul(last[-1]):
        return ""
    return text[:-1]


NEWER_LEAD = "이 스킬의 새 버전입니다. 앞에 붙은 이전 버전 지침은 버리고 아래를 따르세요."
PICKED_LEAD = "사용자가 직접 고른 스킬입니다. 모델이 고른 스킬보다 이 스킬을 먼저 따르세요."


def _plain(name: str) -> str:
    """이름 비교용: 대소문자, 밑줄·띄어쓰기·하이픈 차이를 없앤다."""
    return re.sub(r"[-_\s]+", "-", name.strip().lower()).strip("-")


@dataclass
class SkillContext:
    store: SkillStore
    allowed: frozenset[str] | None = None  # 예약 실행: 지정한 스킬만(없으면 빈 집합)
    review: Callable[..., tuple[str, str]] | None = None  # 검토 카드(무인 실행이면 None)
    remote: Callable[[], bool] = lambda: False
    message: Callable[[], str] = lambda: ""
    previous_answer: Callable[[], str] = lambda: ""
    loaded: list[str] = field(default_factory=list)  # 이번 대화에서 불러온 스킬
    listed: tuple[str, ...] = ()  # 이번 대화의 목록에 넣은 이름(고정)
    snapshot: tuple[SkillMeta, ...] = ()  # 대화 시작 때 고정한 스킬 정보(skill_find 찾기 대상, 예약이면 지정한 것만)
    find_on: bool = False  # 이번 대화에서 skill_find를 보이는가(대화 시작 때 정하고 바꾸지 않는다)
    block: str = ""
    mismatches: list[str] = field(default_factory=list)  # 예약 실행 기록에 남길 해시 불일치
    proposed: bool = False  # 이번 작업에서 저장 제안을 했나
    picked: list[str] = field(default_factory=list)  # 사용자가 /스킬 <이름>이나 말로 직접 고른 스킬(모델이 고른 것보다 우선)
    pending_picks: list[str] = field(default_factory=list)  # 다음 사용자 메시지에 붙일 스킬
    app_state: Callable[[str], str] = lambda name: "설치 안 됨"  # 외부 앱의 지금 상태(커널이 넣는다)
    in_context: Callable[..., bool] = lambda name, version=None: True  # 그 (버전의) 본문이 지금 대화에 남아 있는가
    used: Callable[[str], None] = lambda name: None  # 이번 작업에서 쓴 스킬을 적는다(압축 뒤 다시 붙이는 대상)
    required: dict[str, tuple[str, ...]] = field(default_factory=dict)  # 이번 작업에서 보고해야 할 필수 단계
    asked: bool = False  # 지난 답이 질문으로 끝나 필수 단계 확인을 다음 작업으로 미뤘다
    lost: tuple[str, ...] = ()  # 압축으로 본문이 사라진 스킬(불러오기 한도에서 뺀다)
    announced: tuple[str, ...] = ()  # 대화 중에 새로 승인·켠 것을 이미 알린 스킬
    hinted: tuple[str, ...] = ()  # 후보로 이미 붙인 스킬(같은 대화에서 되풀이하지 않는다)

    def for_new_conversation(self) -> SkillContext:
        """다른 대화용 빈 상태. 저장소·콜백·허용 목록은 같고, 대화에 속한 값만 비운다."""
        return replace(self, loaded=[], listed=(), snapshot=(), find_on=False, block="", proposed=False,
                       picked=[], pending_picks=[], required={}, asked=False, lost=(), announced=())

    def new_conversation(self) -> None:
        self.loaded.clear()
        self.picked.clear()
        self.proposed = False
        self.required.clear()
        self.asked = False
        self.lost = ()
        self.announced = ()
        self.hinted = ()

    def note_lost(self) -> None:
        """압축이 끝난 뒤 부른다: 불러왔지만 본문이 남지 않은 스킬을 적는다."""
        self.lost = tuple(n for n in self.loaded if not self.in_context(n))
        self.hinted = ()  # 후보 줄도 지워졌을 수 있다

    def new_since_start(self) -> list[str]:
        """이 대화의 목록을 만든 뒤 승인하거나 켠 스킬(한 번만 돌려준다). 예약 실행은 지정한 것만 쓰므로 없다."""
        if self.allowed is not None or not self.store.settings.enabled:
            return []
        fresh = [i["name"] for i in self.store.entries()
                 if i.get("enabled") and i["name"] not in self.listed and i["name"] not in self.announced]
        self.announced = (*self.announced, *fresh)
        return fresh

    def resolve(self, name: str) -> str:
        """적힌 이름이 없으면 밑줄·띄어쓰기·대소문자만 다른 승인 스킬 이름으로 바꾼다."""
        name = str(name).strip()
        if self.store.entry(name) is not None:
            return name
        same = [i["name"] for i in self.store.entries() if _plain(i["name"]) == _plain(name)]
        return same[0] if len(same) == 1 else name

    def _require(self, name: str, meta: SkillMeta | None) -> None:
        if meta is not None and meta.must:
            self.required[name] = meta.must

    def has_body(self, name: str, *, current: bool = False) -> bool:
        """이번 대화에서 불러왔고 본문도 아직 대화에 있는가. current면 지금 승인된 버전의 본문이어야 한다."""
        if name not in self.loaded:
            return False
        if not current:
            return self.in_context(name)
        return self.in_context(name, (self.store.entry(name) or {}).get("version"))

    def load_ref(self, name: str, ref: str) -> str:
        """참고 파일 하나. 본문이 대화에 없으면 본문도 함께 붙인다."""
        name = self.resolve(name)
        head = self.load(name)
        if not self.store.verify(name):
            raise ToolError("승인한 내용과 다른 스킬", f"`{name}`의 내용이 승인 때와 달라 꺼 두었습니다.",
                            "스킬 없이 진행하고, 사용자에게 이 컴퓨터에서 다시 검토하라고 알리세요.")
        files = self.store.active_files(name)
        rel = ref.strip() if ref.strip().startswith(REF_DIR + "/") else f"{REF_DIR}/{ref.strip()}"
        if rel not in files:
            have = ", ".join(sorted(k for k in files if k.startswith(REF_DIR + "/"))) or "없음"
            raise ToolError("참고 파일이 없음", f"`{name}`에 `{rel}`이 없습니다.", f"있는 참고 파일: {have}")
        part = ref_text(name, rel, files[rel])
        return part if head.startswith(f"스킬 `{name}`은(는)") else f"{head}\n\n{part}"

    def load(self, name: str, *, picked: bool = False) -> str:
        """승인되고 켜진 스킬의 본문을 머리글과 함께 돌려준다. 해시가 다르면 끄고 거부한다. 거부는 ToolError."""
        store = self.store
        if not store.settings.enabled:
            raise ToolError("스킬 기능이 꺼져 있음", "설정 skills.enabled가 false입니다.", "스킬 없이 진행하세요.")
        name = self.resolve(name)
        if self.allowed is not None and name not in self.allowed:
            raise ToolError("이 실행에서 쓸 수 없는 스킬", f"`{name}`은(는) 이 예약에 지정되지 않았습니다.",
                            "지정된 스킬 없이 진행하세요.")
        item = store.entry(name)
        if item is None:
            names = {_plain(i["name"]): i["name"] for i in store.entries()
                     if i.get("enabled") and (self.allowed is None or i["name"] in self.allowed)}
            close = [names[k] for k in difflib.get_close_matches(_plain(name), list(names), n=3, cutoff=0.6)]
            hint = f"비슷한 이름: {', '.join(close)}. 맞으면 그 이름으로 다시 부르세요." if close else "목록에 있는 이름만 쓰세요."
            raise ToolError("스킬이 없음", f"`{name}`이라는 승인된 스킬이 없습니다.", hint)
        if not item.get("enabled"):
            raise ToolError("꺼진 스킬", f"`{name}`은(는) 꺼져 있습니다.", "사용자에게 켜 달라고 하거나 스킬 없이 진행하세요.")
        if picked and name not in self.picked:
            self.picked.append(name)
        if self.has_body(name, current=True):
            self.used(name)
            self._require(name, store.read_meta(name))
            return f"스킬 `{name}`은(는) 이번 대화에서 이미 불러왔습니다. 위의 지침을 그대로 쓰세요."
        again = name in self.loaded  # 본문이 지워졌거나 버전이 바뀌어 다시 붙인다: 사용 횟수에 다시 세지 않는다
        stale = self.has_body(name)  # 이전 버전의 본문이 대화에 남아 있다
        limit = store.settings.max_loaded_per_conversation
        held = [n for n in self.loaded if n not in self.lost]  # 압축으로 사라진 본문은 자리를 차지하지 않는다
        if name not in held and len(held) >= limit:
            raise ToolError("불러오기 한도", f"한 대화에서 스킬은 {limit}개까지 불러옵니다.", "이미 불러온 스킬로 진행하세요.")
        if not store.verify(name):  # 승인 때 해시와 다르면 거부하고 끈 뒤 알린다
            self.mismatches.append(name)
            raise ToolError("승인한 내용과 다른 스킬", f"`{name}`의 내용이 승인 때와 달라 꺼 두었습니다.",
                            "스킬 없이 진행하고, 사용자에게 이 컴퓨터에서 다시 검토하라고 알리세요.")
        files = store.active_files(name)
        meta = store.read_meta(name)
        body = meta.body if meta is not None else files.get(SKILL_FILE, "")
        refs = {k: v for k, v in files.items() if k.startswith(REF_DIR + "/") and k.endswith(".md")}
        if not again:
            self.loaded.append(name)
            store.note_use(name)
        self.lost = tuple(n for n in self.lost if n != name)
        self.used(name)
        self._require(name, meta)
        apps = ", ".join(f"{a}({self.app_state(a)})" for a in (meta.apps if meta is not None else ()))
        text = load_text(name, item.get("version"), body, refs, apps=apps,
                         must=meta.must if meta is not None else ())
        return f"{NEWER_LEAD}\n\n{text}" if stale else text

    def find(self, keyword: str, limit: int = FIND_LIMIT) -> list[SkillMeta]:
        """skill_find: 스냅샷의 이름·description·not_for·summary에서 키워드를 찾는다(모델 호출 없음).

        키워드를 공백으로 나눠 대소문자를 무시한 부분 문자열로 맞춘다. 맞은 낱말 수가 많은 순(이름에 맞으면 두 배),
        같으면 이름순으로 최대 limit개. 아무것도 못 찾았을 때만 한글 검색어의 마지막 한 글자(조사)를 떼고 한 번 더 찾는다(F0-b)."""
        found = self._match(keyword, limit)
        if found:
            return found
        retry = particle_stripped(keyword)
        return self._match(retry, limit) if retry else []

    def _match(self, keyword: str, limit: int) -> list[SkillMeta]:
        words = [w for w in str(keyword).lower().split() if w]
        asked = _squeezed(keyword)
        scored = []
        for meta in self.snapshot:
            name = meta.name.lower()
            text = f"{meta.description} {meta.not_for} {meta.summary} {' '.join(meta.triggers)}".lower()
            score = sum(2 if w in name else 1 for w in words if w in name or w in text)
            score += sum(2 for t in meta.triggers if _squeezed(t) in asked)
            if score:
                scored.append((-score, meta.name, meta))
        return [meta for _, _, meta in sorted(scored, key=lambda x: (x[0], x[1]))[:limit]]

    def candidates(self, message: str, limit: int = FIND_LIMIT) -> str:
        """이름을 말하지 않아도 사용자 글에 맞는 스킬을 코드가 찾아 후보 줄로 만든다(모델 호출 없음). 없으면 빈 글.

        예시 문구가 그대로 있거나, 이름 낱말이 있거나, 설명 낱말이 둘 이상 겹쳐야 후보다."""
        if not self.store.settings.enabled:
            return ""
        text = message.lower()
        enabled = {i["name"] for i in self.store.entries() if i.get("enabled")}
        scored = []
        for meta in self.snapshot:
            name = meta.name
            if name not in enabled or name in self.hinted or self.has_body(name):
                continue
            parts = [w for w in name.split("-") if len(w) >= 3 and w not in _COMMON]
            written = r"[-_ ]?".join(re.escape(w) for w in name.split("-"))
            if re.search(written, text) and not mentioned(name, message):
                continue  # 이름을 말했지만 "쓰지 말라"거나 경로 안의 낱말이다
            phrases = sum(1 for t in meta.triggers if _squeezed(t) in _squeezed(message))
            named = sum(1 for w in parts if _said(w, text))
            shared = sum(1 for w in _keywords(f"{meta.description} {meta.summary}") if _said(w, text))
            if phrases or named or shared >= 2:
                scored.append((-(phrases * 4 + named * 2 + shared), name, meta))
        chosen = [meta for _, _, meta in sorted(scored, key=lambda x: (x[0], x[1]))[:limit]]
        if not chosen:
            return ""
        self.hinted = (*self.hinted, *(m.name for m in chosen))
        length = self.store.settings.summary_max_chars
        return "\n".join(f"- {m.name}: {list_line(m, length)[0]}" for m in chosen)

    def info(self) -> dict[str, Any]:
        return {"listed": list(self.listed), "loaded": list(self.loaded)}
