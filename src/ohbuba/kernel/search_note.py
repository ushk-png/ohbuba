"""웹 검색 안내: 공급자 선언(내장 검색)과 켜 둔 검색 앱에 맞춰 시스템 지시의 고정 앞부분에 붙는 글.

내장 검색이 있고 설정이 켜져 있으면 안내가 필요 없다(Grok이 지금 그렇게 동작한다). 없으면 검색 앱 도구를 쓰게 하고,
앱도 없으면 검색할 수 없다고 말하게 한다."""

from __future__ import annotations

import re
from typing import Any

from ohbuba.models.provider import has_builtin_search

_SEARCH_TOOL = re.compile(r"(^|_)search$")  # MCP 도구 이름이 search나 web_search로 끝나는 앱 도구를 검색 도구로 본다


def search_app_tools(ctx: Any) -> list[str]:
    """켜져 있고 승인된 외부 앱 가운데 검색 도구의 모델용 이름."""
    return [str(t["model_name"]) for _, _, t in ctx.usable() if _SEARCH_TOOL.search(str(t.get("name") or ""))]


def search_note(provider: str, enabled: bool, app_tools: list[str]) -> str:
    if enabled and has_builtin_search(provider):
        return ""
    if app_tools:
        return ("## 웹 검색\n이 대화에는 내장 웹 검색이 없습니다. 웹 검색이 필요하면 검색 앱 도구(" + ", ".join(app_tools)
                + ")로 검색하고, 결과 주소는 web_fetch로 열어 확인한 뒤 인용합니다.")
    return ("## 웹 검색\n지금은 웹 검색을 쓸 수 없습니다(이 공급자에 내장 검색이 없거나 설정이 꺼져 있고, 켜 둔 검색 앱도 없음). "
            "검색이 필요한 요청에는 검색할 수 없다고 말하고, 사용자가 주소를 주면 web_fetch로 읽을 수 있다고 안내합니다. "
            "최신 정보를 추측해서 말하지 않습니다.")
