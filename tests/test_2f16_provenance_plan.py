"""2F-16: 외부 문장 경고 기준 완화(D)와 plan_set 상한(B). 가짜 모델·가짜 파일만 쓴다."""

from __future__ import annotations

import pytest

from fakes import make_rig
from ohbuba.safety.provenance import Provenance
from ohbuba.tools.plan_set import PlanSet

SENTENCE = "견적서를 먼저 만들고 그다음 청구서로 바꾼다"  # 공백이 든 문장


def _prov():
    return Provenance(local_window=30)


def test_short_overlap_from_file_read_is_not_flagged_but_web_is():
    files, web = _prov(), _prov()
    files.note("files_read(a.md)", SENTENCE)
    web.note("web_fetch(https://x.test/)", SENTENCE)
    assert files.check(SENTENCE[:20] + " ", []) == []  # 파일 출처는 30글자 미만 겹침을 못 본다
    assert [h.source for h in web.check(SENTENCE[:20] + " ", [])] == ["web_fetch(https://x.test/)"]  # 웹은 12글자 그대로


def test_long_overlap_from_file_read_is_still_flagged():
    p = _prov()
    text = "이 문장은 서른 글자를 넘기는 외부 파일 속 문장이며 명령에 그대로 들어가면 안 된다"
    p.note("files_read(a.md)", text)
    assert [h.source for h in p.check("echo " + text, [])] == ["files_read(a.md)"]


def test_boilerplate_lines_are_dropped_from_overlap():
    p = Provenance(local_window=12)
    p.note("web_fetch(https://x.test/)", "import tkinter as tk\nfrom pathlib import Path\n")
    assert p.check("import tkinter as tk\nfrom pathlib import Path\n", []) == []
    p.note("web_fetch(https://y.test/)", "root = tk.Tk()  # 창을 만든다\n")
    assert p.check("root = tk.Tk()  # 창을 만든다", [])  # 상용구가 아닌 줄은 그대로 경고


@pytest.fixture
def rig(tmp_path):
    return make_rig(tmp_path, [])


def test_own_written_file_is_excluded_only_while_unchanged(rig):
    (rig.workspace_root / "a.py").write_text("print('hi')\n", encoding="utf-8")
    rig.kernel._remember_written({"path": "a.py"})
    assert rig.kernel._is_own_unchanged_file({"path": "a.py"})
    (rig.workspace_root / "a.py").write_text("print('바뀐 내용')\n", encoding="utf-8")
    assert not rig.kernel._is_own_unchanged_file({"path": "a.py"})
    assert not rig.kernel._is_own_unchanged_file({"path": "never.py"})


# ---- B: plan_set 단계 갱신은 토큰 상한에서 뺀다
class _Actions:
    def __init__(self, same: bool):
        self.same, self.plan_calls_this_turn, self.tool_uses_this_turn = same, 0, 5
        self.saved = None

    def plan_matches(self, goal, steps):
        return self.same

    def plan_blocked_reason(self):
        return "상한 넘음"

    def set_plan(self, goal, steps, completed, requirements=None):
        self.saved = (goal, steps, completed)


def _run(same):
    import tempfile
    from pathlib import Path

    from ohbuba.tools.base import ToolEnv
    from ohbuba.tools.workspace import Workspace
    env = ToolEnv(Workspace([Path(tempfile.mkdtemp())]), actions=_Actions(same))
    return PlanSet().run({"goal": "목표", "steps": ["a", "b"], "completed_steps": 2}, env), env


def test_status_only_update_passes_token_cap_but_rewrite_does_not():
    ok, env = _run(True)
    assert ok.ok and env.actions.saved == ("목표", ["a", "b"], 2)
    from ohbuba.errors import ToolError
    with pytest.raises(ToolError):
        _run(False)
