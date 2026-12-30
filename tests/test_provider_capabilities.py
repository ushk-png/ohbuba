"""공급자 능력 선언(내장 검색, 이미지 입력)과 그에 맞춘 검색 안내."""

from __future__ import annotations

from ohbuba.kernel.search_note import search_app_tools, search_note
from ohbuba.models.provider import accepts_image, declared, has_builtin_search, provider_of


class FakeApps:
    def __init__(self, *names: str) -> None:
        self.rows = [({}, None, {"name": n, "model_name": f"app_x_{n}"}) for n in names]

    def usable(self):
        return self.rows


def test_declarations_are_the_single_source_for_search_and_images():
    assert has_builtin_search("xai") and has_builtin_search("claude-cli") and not has_builtin_search("nobody")
    assert accepts_image("xai") and not accepts_image("claude-cli") and not accepts_image("nobody")
    assert declared("claude-cli").name == "claude-cli" and provider_of("sonnet") == "claude-cli"


def test_search_note_follows_the_declaration_and_the_apps():
    assert search_note("xai", True, []) == "" and search_note("claude-cli", True, ["app_x_web_search"]) == ""
    with_app = search_note("claude-cli", False, ["app_x_web_search"])
    assert "app_x_web_search" in with_app and "web_fetch" in with_app and "없습니다" in with_app.split("\n")[1]
    nothing = search_note("nobody", True, [])
    assert "검색할 수 없다고 말" in nothing and "추측" in nothing


def test_only_search_shaped_app_tools_count_as_search_apps():
    ctx = FakeApps("web_search", "search", "list_search_engines", "quick_research", "get_configuration")
    assert search_app_tools(ctx) == ["app_x_web_search", "app_x_search"]
