from __future__ import annotations

import json

from ohbuba.errors import ToolError
from ohbuba.safety.actions import ActionClass
from ohbuba.tools.base import ToolEnv, ToolLimits, ToolRegistry, ToolResult
from ohbuba.tools.truncate import truncate_text
from ohbuba.tools.workspace import Workspace


def test_text_within_limits_is_unchanged():
    cut = truncate_text("a\nb\nc", max_chars=100, max_lines=10)
    assert cut.text == "a\nb\nc" and not cut.truncated


def test_over_char_limit_is_cut_with_notice():
    cut = truncate_text("x" * 500, max_chars=100, max_lines=10)
    assert cut.truncated and len(cut.text) < 500
    assert "전체" in cut.text and "처음" in cut.text


def test_over_line_limit_is_cut_with_notice_and_counts_lines():
    text = "\n".join(f"l{i}" for i in range(50))
    cut = truncate_text(text, max_chars=10_000, max_lines=10)
    assert cut.truncated and cut.kept_lines == 10
    assert "전체 50줄" in cut.text and "l9" in cut.text and "l10" not in cut.text.split("…[")[0]


class _Big:
    name = "big"
    action_class = ActionClass.READ
    parameters = {"type": "object", "properties": {}, "required": []}

    def __init__(self, result):
        self._result = result

    def description(self):
        return "d"

    def run(self, args, env):
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


def _run(tool, tmp_path, limits=None):
    env = ToolEnv(Workspace([tmp_path]), limits or ToolLimits(output_max_chars=100, output_max_lines=5))
    return ToolRegistry([tool]).execute("big", json.dumps({}), env)


def test_registry_cuts_long_ok_results(tmp_path):
    r = _run(_Big(ToolResult(True, "y" * 1000)), tmp_path)
    assert r.ok and len(r.text) < 1000 and "…[전체" in r.text


def test_registry_does_not_cut_keep_full_results(tmp_path):
    r = _run(_Big(ToolResult(False, "z" * 1000, keep_full=True)), tmp_path)
    assert r.text == "z" * 1000


def test_registry_does_not_cut_errors(tmp_path):
    err = ToolError("무엇", "이유 " + "가" * 500, "다음")
    r = _run(_Big(err), tmp_path)
    assert not r.ok and "가" * 500 in r.text and r.text.startswith("오류: ")
