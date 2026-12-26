"""SKILL.md 앞부분(메타) 읽기와 검사."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import yaml

from ohbuba.safety.secrets import redact

NAME_MAX = 40
DESC_MAX = 200
NOT_FOR_MAX = 200
SUMMARY_MAX = 60  # 프롬프트 목록에 들어가는 한 줄(skills.summary_max_chars 기본값)
NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")
NO_NOT_FOR = "쓰지 말 상황 없음"
AUTO_SUMMARY = "한 줄 없음(자동 요약)"  # summary가 없는 예전 승인 스킬의 화면 표시
APP_NAME_MAX = 24  # apps.meta.NAME_LEN과 같다
MUST_MAX = 12  # 필수 단계 수
MUST_STEP_MAX = 100
TRIGGER_COUNT = 8  # 예시 문구 수
TRIGGER_MAX = 40
NAMES_ONLY_NOTICE = "승인된 스킬이 {n}개를 넘어 모델에게는 목록에 이름만 전달됩니다(skill_find로 찾습니다)."


@dataclass(frozen=True)
class SkillMeta:
    name: str
    description: str
    not_for: str
    version: int | None
    body: str  # 앞부분을 뺀 본문
    summary: str = ""  # 프롬프트 목록 한 줄. 예전에 승인한 스킬에는 없을 수 있다
    apps: tuple[str, ...] = ()  # 쓰는 외부 앱 이름(안내에만 쓴다)
    must: tuple[str, ...] = ()  # 필수 단계: 답마다 했는지 뺐는지 적게 한다(skills.steps)
    triggers: tuple[str, ...] = ()  # 사용자가 이렇게 말하면 이 스킬: 찾기와 후보 붙이기에 쓴다


def split_front(text: str) -> tuple[dict[str, Any] | None, str, str | None]:
    """(메타 dict, 본문, 문제). 앞부분은 맨 위의 `---` 두 줄 사이 YAML이다."""
    norm = text.replace("\r\n", "\n")
    if not norm.startswith("---\n"):
        return None, norm, "SKILL.md 맨 위에 `---`로 감싼 메타(name, description)가 없습니다"
    end = norm.find("\n---", 4)
    if end < 0:
        return None, norm, "메타를 닫는 `---` 줄이 없습니다"
    head = norm[4:end]
    rest = norm[end + 4:]
    body = rest[1:] if rest.startswith("\n") else rest
    try:
        data = yaml.safe_load(head) if head.strip() else {}
    except yaml.YAMLError:
        return None, body, "메타의 YAML 형식이 올바르지 않습니다"
    if not isinstance(data, dict):
        return None, body, "메타는 `키: 값` 목록이어야 합니다"
    return data, body, None


def name_problem(name: Any, builtin: frozenset[str] | set[str] = frozenset()) -> str | None:
    if not isinstance(name, str) or not name:
        return "name이 없습니다"
    if len(name) > NAME_MAX:
        return f"name은 {NAME_MAX}자 이하여야 합니다"
    if not NAME_RE.match(name):
        return "name은 영문 소문자, 숫자, 하이픈만 쓸 수 있습니다(하이픈으로 시작·끝나지 않음)"
    if name in builtin or name.replace("-", "_") in builtin:
        return f"name `{name}`이(가) 내장 도구 이름과 겹칩니다"
    return None


def summary_problem(summary: Any, limit: int = SUMMARY_MAX) -> str | None:
    """summary는 필수이고 limit자 이하인 한 줄이다(스킬과 도구가 같이 쓴다)."""
    if not isinstance(summary, str) or not summary.strip():
        return "summary(목록에 들어가는 한 줄)가 없습니다"
    if "\n" in summary.strip():
        return "summary는 한 줄이어야 합니다"
    if len(summary.strip()) > limit:
        return f"summary는 {limit}자 이하여야 합니다(지금 {len(summary.strip())}자)"
    return None


def list_line(meta: SkillMeta, limit: int = SUMMARY_MAX) -> tuple[str, bool]:
    """(목록 한 줄, 자동인가). summary가 없는 예전 승인 스킬은 이미 승인한 description의 앞 limit자를 쓴다(재승인 없음)."""
    if meta.summary:
        return meta.summary, False
    return " ".join(meta.description.split())[:limit].strip(), True


def parse(text: str, builtin: frozenset[str] | set[str] = frozenset(),
          summary_max: int = SUMMARY_MAX) -> tuple[SkillMeta | None, list[str]]:
    """SKILL.md를 읽어 (메타, 문제 목록). 문제가 있으면 승인할 수 없다."""
    data, body, problem = split_front(text)
    if data is None:
        return None, [problem or "메타가 없습니다"]
    problems: list[str] = []
    name = data.get("name")
    bad = name_problem(name, builtin)
    if bad:
        problems.append(bad)
    desc = data.get("description")
    if not isinstance(desc, str) or not desc.strip():
        problems.append("description이 없습니다")
        desc = ""
    elif len(desc) > DESC_MAX:
        problems.append(f"description은 {DESC_MAX}자 이하여야 합니다")
    not_for = data.get("not_for", "")
    if not_for is None:
        not_for = ""
    if not isinstance(not_for, str):
        problems.append("not_for는 문장이어야 합니다")
        not_for = ""
    elif len(not_for) > NOT_FOR_MAX:
        problems.append(f"not_for는 {NOT_FOR_MAX}자 이하여야 합니다")
    summary = data.get("summary")
    bad = summary_problem(summary, summary_max)
    if bad:
        problems.append(bad)
    summary = summary.strip() if isinstance(summary, str) else ""
    version = data.get("version")
    if version is not None and (not isinstance(version, int) or isinstance(version, bool) or version < 1):
        problems.append("version은 1 이상의 정수여야 합니다(승인할 때 코드가 정합니다)")
        version = None
    apps = data.get("apps")
    apps = [] if apps is None else apps
    if not isinstance(apps, list) or not all(isinstance(a, str) and NAME_RE.match(a) and len(a) <= APP_NAME_MAX for a in apps):
        problems.append(f"apps는 외부 앱 이름(소문자·숫자·-, {APP_NAME_MAX}자 이하) 목록이어야 합니다")
        apps = []
    must = data.get("must")
    must = [] if must is None else must
    if not isinstance(must, list) or len(must) > MUST_MAX or not all(
            isinstance(m, str) and m.strip() and "\n" not in m.strip() and len(m.strip()) <= MUST_STEP_MAX for m in must):
        problems.append(f"must는 한 줄 {MUST_STEP_MAX}자 이하인 단계 {MUST_MAX}개까지의 목록이어야 합니다")
        must = []
    triggers = data.get("triggers")
    triggers = [] if triggers is None else triggers
    if not isinstance(triggers, list) or len(triggers) > TRIGGER_COUNT or not all(
            isinstance(t, str) and t.strip() and "\n" not in t.strip() and len(t.strip()) <= TRIGGER_MAX for t in triggers):
        problems.append(f"triggers는 {TRIGGER_MAX}자 이하인 예시 문구 {TRIGGER_COUNT}개까지의 목록이어야 합니다")
        triggers = []
    if not body.strip():
        problems.append("본문(지침)이 비어 있습니다")
    meta = SkillMeta(str(name or ""), redact(" ".join(str(desc).split())), redact(" ".join(not_for.split())),
                     version, body, redact(" ".join(summary.split())),
                     tuple(dict.fromkeys(apps)), tuple(redact(m.strip()) for m in must),
                     tuple(redact(t.strip()) for t in triggers))
    return meta, problems


def with_version(text: str, version: int) -> str:
    """메타의 version을 코드가 정한 값으로 바꾼다(없으면 넣는다). 다른 줄은 그대로 둔다."""
    norm = text.replace("\r\n", "\n")
    end = norm.find("\n---", 4)
    if not norm.startswith("---\n") or end < 0:
        return norm
    head = norm[4:end].split("\n")
    kept = [line for line in head if not re.match(r"^version\s*:", line)]
    kept.append(f"version: {version}")
    return "---\n" + "\n".join(kept) + norm[end:]
