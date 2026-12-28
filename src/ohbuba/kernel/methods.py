"""방법표와 기어 0·1(작업 설계서 5단계). 지시문 글, 올려 달라는 말 판정, 임시 재현 파일만 둔다.

늘 지키는 규칙(인용 확인, 비밀 보호, 안전)은 기본 지시문에 그대로 있고, 방법표에는 일하는 순서만 둔다.
커널과 잇는 일은 methods_hooks.py가 한다.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from ohbuba.fileio import write_private

REPRO_PARTS = (".ohbuba", "repro")

TABLE = """방법표(일하는 순서. intent_set에 적은 유형의 줄을 따릅니다. 스킬을 쓰는 동안에는 스킬 절차가 앞섭니다):
| 방법 | 순서 | 끝내기 전 확인 | 막히면 |
| --- | --- | --- | --- |
| 바로 답 | 도구 없이 답한다. 사실 하나를 확인할 때는 두 번까지 찾는다 | 첫 문장이 물은 것에 답하는가 | 대상이 여럿이거나 출처가 서로 다르면 조사·비교로 바꾼다. 이미 찾은 것은 그대로 쓰고 남은 차이만 확인한다 |
| 조사·비교 | 비교 항목을 먼저 정하고 대상마다 한 번 이상 찾는다 | 인용한 주소를 실제로 열었는가 | 검색어를 바꾼다. 새 정보가 두 번 없으면 정리한다 |
| 판단·검토 | 자료를 읽고 물은 것만 답한다. 약점을 물으면 약점만, 선택을 물으면 견주고 하나를 권한다 | 근거가 있는가. 권했다면 반대 근거와 틀릴 조건이 있는가 | 결정에 꼭 필요한 것을 묻는다 |
| 원인 찾기 | 재현하고, 원인 후보를 적고, 싼 것부터 확인한다. 프로젝트 파일은 바꾸지 않는다 | 원인마다 확인한 근거가 있는가 | 가설을 버리고 후보를 다시 적는다 |
| 글 가공 | 대상과 길이를 정하고 쓴다. 원문의 사실과 덧붙인 의견을 구분한다 | 빠지거나 바뀐 뜻이 없는가 | 뜻이 갈리는 곳을 표시한다 |
| 만들기 | 완료 조건을 정하고 가장 작은 동작하는 것부터 만든다 | 실제로 실행하거나 열어 봤는가. 채팅으로만 줬으면 "실행해 보지 않음"을 적는다 | 마지막으로 동작한 상태로 돌아가 범위를 줄인다 |
| 고치기 | 재현하고, 원인을 확인한 뒤 고친다. 오타처럼 뻔한 것은 재현을 생략한다. 회귀 시험 추가도 고치기에 든다 | 재현 방법이 이제 통과하는가 | 가설을 버리고 후보를 다시 적는다. 코드 문제가 아니면 근거를 대고 고치지 않고 끝낸다 |
| 실행·정리 | 대상 목록을 먼저 만들고 실행한다. 여러 파일을 옮길 때는 이동 기록을 남긴다 | 개수와 결과가 목록과 맞는가 | 충돌한 것만 건너뛰고 나머지를 계속한 뒤 알린다 |

유형이 미정이면 어느 줄도 따르지 않고 목표, 핵심 제약, 작은 확인, 실행 순서로 합니다.

모든 방법에 함께:
- 막히면 멈추거나 묻기 전에, 실패한 가정을 적고 대안 1~2개를 견줘 가장 나은 것을 한 번만 해 봅니다. 금지된 일, 사용자가 거절한 행동, 되돌리기 어려운 일, 밖에 영향을 주는 일은 대안에서 뺍니다. 스킬에서는 이 시도도 두 번의 고치기에 넣습니다.
- 끝내기 전에 빠진 요구와 틀릴 수 있는 가정을 답을 쓰면서 한 번 봅니다. 스스로 한 점검은 "확인됨"의 근거가 아닙니다.
- 참고 제안은 답의 맨 끝에 따로 둡니다. 본문은 물은 것만 답합니다. 일하면서 확인한 근거에서 나온 개선안, 주의점, 다음에 할 일이 있을 때만 2~3줄로 쓰고 이유와 단점을 하나씩 붙입니다. 제안만 하고 실행하지 않습니다. 근거가 없거나 사용자가 "이것만"이라고 하면 쓰지 않습니다.
- 재현용 임시 파일은 파일 도구로 작업 폴더의 .ohbuba/repro/ 아래에 만듭니다(파일 도구로 만든 것은 끝나면 지워집니다)."""

GEAR_HINT = ("\n- 기어는 사용자만 올립니다. 스스로 올리지 말고, 막혔으면 \"기어 1로 더 볼 수 있다\"고 한 줄로 알리기만 합니다.")

GEAR_NOTE = """[기어 1: 사용자가 더 깊게 봐 달라고 했습니다. 이번 일에만 씁니다]
처음부터 다시 하지 말고 앞 대화와 이미 모은 근거를 그대로 쓰되 부족한 곳을 더 깊게 봅니다.
1. 가설이나 대안을 2~3개 적습니다.
2. 서로 다른 출처와 증거로 확인합니다. 의존하지 않는 읽기는 한꺼번에 합니다.
3. 가장 나은 안의 반대 근거와 깨질 조건을 스스로 찾습니다.
4. 하나를 고르고, 버린 안과 이유를 2~3줄로 적습니다.
금지, 승인, 예산은 그대로입니다."""
GEAR_SKILL_LINE = "\n스킬을 쓰는 중이면 절차는 바꾸지 않고 판단이 필요한 곳만 깊게 봅니다."
GEAR_STARTED = "기어 1(깊게)로 했습니다."
GEAR2_NOTE = """[기어 2: 사용자가 기어 2를 골랐습니다. 이번 일에만 씁니다]
처음부터 다시 하지 말고 앞 대화와 이미 모은 근거를 그대로 쓰되 부족한 곳을 더 깊게 봅니다.
1. 가설이나 대안을 2~3개 적습니다.
2. 서로 다른 출처와 증거로 확인합니다. 의존하지 않는 읽기는 한꺼번에 합니다.
3. 가장 나은 안의 반대 근거와 깨질 조건을 스스로 찾습니다.
4. 하나를 고르고, 버린 안과 이유를 2~3줄로 적습니다.
5. 말하지 않은 전제와 위험을 한 번 더 봅니다.
6. 확인한 근거에서 나온 개선안이나 아이디어를 2~3개 내고, 근거가 없는 것은 내지 않습니다.
금지, 승인, 예산은 그대로입니다."""
GEAR3_NOTE = """[기어 3: 사용자가 기어 3을 골랐습니다. 이번 일에만 씁니다. 상한은 {limits}입니다]
처음부터 다시 하지 말고 앞 대화와 이미 모은 근거를 그대로 씁니다.
1. 서로 다른 접근을 2~3개 세우고 각각 반례와 대안을 찾아 견줍니다.
2. 서로 다른 출처와 증거로 확인합니다. 의존하지 않는 읽기는 한꺼번에 합니다.
3. 상한 안에서 중요한 길부터 봅니다.
4. 마지막 답에 최종안, 포기한 길, 근거를 적습니다. 다 보지 못한 길은 남은 길로 적습니다.
금지, 승인, 예산은 그대로입니다."""
GEAR3_WRAP = ("[기어 3: 상한의 80%에 닿았습니다] 새로 넓히지 말고 지금까지의 결과, 남은 길, 근거를 정리해 답하세요. "
              "남은 길은 사용자가 `/계속`으로 이어 하게 합니다.")
GEAR3_RESUME = "[기어 3 이어 하기: 상한은 {limits}입니다] 앞 답에 적은 남은 길을 이어 봅니다. 끝에 최종안, 포기한 길, 근거를 적습니다."


def gear_started(gear: int, limits: str = "") -> str:
    """무엇으로 했는지 답 끝에 붙이는 한 줄."""
    if gear == 1:
        return GEAR_STARTED
    return f"기어 3(상한 {limits})으로 했습니다." if gear == 3 else "기어 2로 했습니다."


def prompt(gear: bool, lines: dict[str, list[str]] | None = None) -> str:
    """lines는 사용자가 적용한 고친 줄(방법 이름 → 세 칸). 없으면 처음 표 그대로다."""
    table = TABLE
    for name, cells in (lines or {}).items():
        table = re.sub(rf"^\| {re.escape(name)} \|.*$", lambda _, n=name, c=cells: f"| {n} | " + " | ".join(c) + " |",
                       table, flags=re.M)
    return table + (GEAR_HINT if gear else "")


# ------------------------------------------------------------------ 올려 달라는 말
# 애매하면 올리지 않는다: 올려 달라는 말은 깊게·다각도로 바로 뒤에 부탁하는 말이 올 때, 또는 그 말만 있을 때다
_FILL = r"(?:(?:좀|조금|더|한\s*번|다시|이번엔|이번에는)\s*)*"
_WORD = r"(?:깊게|깊이\s*있게|다각도로)"
_DO = (r"\s*(?:좀\s*)?(?:부탁|하자|해\s*(?:줘|줄래|줄\s*수|주(?:세요|십|시|라|겠)|봐(?![도야])|보자)"
       r"|해서\s*(?:답|알려|말)|해(?=\s*(?:[.!~)(]|$)))")
_SEE = r"(?:살펴|따져|알아|들어가|풀어)\s*(?:봐(?![도야서])|보자|보아|줘|주(?:세요|십|시|라|겠))"
_ASK = re.compile(
    rf"{_WORD}\s*{_FILL}(?:(?:분석|검토|생각|고민|조사|점검){_DO}|봐(?![도야서])|보자|{_SEE}|부탁)"
    # "깊이"만 쓰면 물의 깊이일 수 있어, 문장 첫머리나 "~을/를" 뒤의 분석·검토·생각·고민만 받는다
    rf"|(?:^|[을를은는]\s+){_FILL}깊이\s*{_FILL}(?:분석|검토|생각|고민){_DO}"
    rf"|^\s*{_FILL}깊게\s*해\s*(?:줘|주세요|봐(?![도야]))"
    rf"|^\s*{_FILL}{_WORD}\s*(?:요|부탁(?:해|해요|드려요)?)?\s*[.!~]*\s*(?:\(항목\s*\d{{1,2}}\))?$", re.M)
_NOT = re.compile(r"(?:깊게|깊이(?:\s*있게)?|다각도로)[^.!?\n]{0,20}?(?:지\s*(?:마|말|않)|필요\s*(?:는\s*)?없|말고|안\s*해도)")
_QUOTED = re.compile(r"\"[^\"\n]*\"|“[^”\n]*”|'[^'\n]*'|‘[^’\n]*’|`[^`\n]*`")
# 따옴표 없이 남의 말로 옮긴 것: "~해 줘 라는 문구", "~해 주세요라고 적어"
_SAID = re.compile(r"(?:줘|요|해|자|다|오)\s*(?:이)?(?:라는|라고|라며|라던|란\s)")


def wants_deeper(text: str) -> bool:
    """사용자가 직접 쓴 글이 기어를 올려 달라는 말인가. 따옴표 안의 글과 말리는 말은 보지 않는다."""
    plain = _QUOTED.sub(" ", text or "")
    return bool(_ASK.search(plain)) and not _NOT.search(plain) and not _SAID.search(plain)


# 기어 2·3은 "기어 N"을 분명히 말한 때만. 묻는 말, 말리는 말, 따옴표 안의 글과 옮긴 말은 보지 않는다.
# 애매하면 낮은 쪽: 앞말이 "기어"를 꾸미는 이름("자전거 기어")이거나 탈것 이야기면 작업 기어가 아니다
_GEAR = re.compile(r"기어\s*([123])(?!\d)")
_GEAR_END = r"(?=\s*(?:[.!~]|$|\(항목))"
_GEAR_TAIL = (r"(?:(?:해|가|올려|돌려|풀어|살펴|따져|봐|(?:진행|작업|시작|분석|검토|생각|조사|점검)해)\s*(?:줘|줄래|주(?:세요|십|시|라|겠))"
              rf"|(?:해|해요|가자|보자|부탁(?:해|해요|해줘|드려|드려요|합니다)?){_GEAR_END})")
_GEAR_ASK = re.compile(
    rf"^\s*(?:(?:으로|로)\s*[^.!?\n]{{0,30}}?{_GEAR_TAIL}|\s*{_GEAR_TAIL})")
_GEAR_ALONE = re.compile(r"^\s*(?:으로|로)?\s*(?:요)?\s*[.!~]*\s*(?:\(항목\s*\d{1,2}\))?\s*$")
_GEAR_LEAD = re.compile(r"(?:^|[은는을를건거엔고서럼금제냥요더,.!?~:)\]]|좀|다시|한\s*번|이번에)\s*$")
_GEAR_OTHER = re.compile(r"자전거|자동차|오토바이|변속|톱니")
_GEAR_NOT = re.compile(r"지\s*(?:마|말|않)|필요\s*(?:는\s*)?없|말고|안\s*해도|안\s*돼|뭐|뭔|무엇|차이|될까|어때")


def wants_gear(text: str) -> int:
    """사용자가 직접 쓴 글이 올려 달라는 기어(0~3). 애매하면 낮은 쪽이고, "깊게"는 1이다."""
    plain = _QUOTED.sub(" ", text or "")
    found: list[int] = []
    for line in plain.splitlines():
        marks = list(_GEAR.finditer(line))
        for i, mark in enumerate(marks):
            rest = line[mark.end():marks[i + 1].start() if i + 1 < len(marks) else len(line)]
            before = line[:mark.start()]
            if _GEAR_NOT.search(rest) or "?" in rest or _SAID.search(rest) \
                    or not _GEAR_LEAD.search(before) or _GEAR_OTHER.search(before):
                continue
            alone = not before.strip() and _GEAR_ALONE.match(rest)
            if alone or _GEAR_ASK.match(rest):
                found.append(int(mark.group(1)))
    if found:
        return min(found)
    return 1 if wants_deeper(text) else 0


_ITEM = re.compile(r"\(항목\s*(\d{1,2})\)")


def chosen_item(text: str) -> int:
    """[더 깊게]가 고른 항목 번호. 없으면 0."""
    found = _ITEM.search(text or "")
    return int(found.group(1)) if found else 0


# ------------------------------------------------------------------ 임시 재현 파일(어부바가 만든 것만 지운다)
def repro_dir(root: Path) -> Path:
    return root.joinpath(*REPRO_PARTS)


def _read(manifest: Path) -> list[dict[str, object]]:
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [e for e in data if isinstance(e, dict) and isinstance(e.get("path"), str) and isinstance(e.get("root"), str)]


def _write(manifest: Path, entries: list[dict[str, object]]) -> None:
    if not entries:
        manifest.unlink(missing_ok=True)
        return
    manifest.parent.mkdir(parents=True, exist_ok=True)
    write_private(manifest, json.dumps(entries, ensure_ascii=False))


def remember(folder: Path, root: Path, path: Path, owner: str) -> None:
    """만든 파일을 주인의 기록에 적는다(어부바가 중간에 꺼져도 다음에 지울 수 있게).
    주인(프로세스-대화)마다 파일이 따로라 잠금이 필요 없다."""
    manifest = folder / f"{owner}.json"
    _write(manifest, _read(manifest) + [{"root": str(root), "path": str(path)}])


def clean(folder: Path, mine) -> None:
    """mine(owner)가 참인 기록의 파일을 지운다. .ohbuba/repro 밖과 남의 기록에도 있는 경로는 지우지 않는다."""
    manifests = list(folder.glob("*.json"))
    held = {e["path"] for f in manifests if not mine(f.stem) for e in _read(f)}
    for manifest in manifests:
        if not mine(manifest.stem):
            continue
        keep = []
        for entry in _read(manifest):
            root, path = repro_dir(Path(str(entry["root"]))), Path(str(entry["path"]))
            inside = os.path.realpath(path.parent).startswith(os.path.realpath(root)) and not root.is_symlink()
            if inside and entry["path"] not in held:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    keep.append(entry)
        _write(manifest, keep)
