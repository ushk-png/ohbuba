from __future__ import annotations

import io
import os
import subprocess
import sys

import pytest

from ohbuba.cli import main
from ohbuba.models.fake import FakeModel, text_response, tool_response


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "README.md").write_text("# 제목\n설명 한 줄\n", encoding="utf-8")
    monkeypatch.chdir(root)
    return root


def run_cli(argv, model, *, stdin=""):
    out, err = io.StringIO(), io.StringIO()
    code = main(argv, model_factory=lambda _cfg: model, stdin=io.StringIO(stdin), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def test_run_one_turn_with_files_read(workspace):
    model = FakeModel([tool_response(("files_read", {"path": "README.md"})), text_response("제목과 설명 한 줄입니다")])
    code, out, err = run_cli(["run", "README.md 요약"], model)
    assert code == 0 and err == ""
    assert "제목과 설명 한 줄입니다" in out and "── 호출 2회" in out
    tool_msg = [m for m in model.requests[1].messages if m["role"] == "tool"][0]
    assert "1\t# 제목" in tool_msg["content"]
    assert (workspace.parent / "ohbuba_home" / "state.db").exists()


def test_interactive_mode_shares_one_session_and_one_conv_id(workspace):
    model = FakeModel([text_response("첫째"), text_response("둘째")])
    code, out, _ = run_cli([], model, stdin="하나\n\n둘\n/종료\n")
    assert code == 0 and "첫째" in out and "둘째" in out
    assert {r.conv_id for r in model.requests} == {model.requests[0].conv_id}
    roles = [m["role"] for m in model.requests[1].messages]
    assert roles == ["system", "user", "assistant", "user", "user"]  # 앞 턴 + 새 턴 + 꼬리


def test_interactive_ends_on_eof(workspace):
    assert run_cli([], FakeModel([]), stdin="")[0] == 0


def test_refuses_home_as_workspace(tmp_path, monkeypatch):
    from pathlib import Path

    code, out, err = run_cli(["--workspace", str(Path.home()), "run", "x"], FakeModel([]))
    assert code == 2 and "작업 공간으로 쓸 수 없는 폴더" in err and out == ""


def test_workspace_option_works_before_and_after_the_subcommand(workspace, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    (other / "o.txt").write_text("다른 곳\n", encoding="utf-8")
    for argv in (["--workspace", str(other), "run", "x"], ["run", "x", "--workspace", str(other)]):
        model = FakeModel([tool_response(("files_read", {"path": "o.txt"})), text_response("ok")])
        assert run_cli(argv, model)[0] == 0
        assert "다른 곳" in [m for m in model.requests[1].messages if m["role"] == "tool"][0]["content"]


def test_missing_login_gives_login_hint_not_traceback(workspace):
    out, err = io.StringIO(), io.StringIO()
    code = main(["run", "x"], stdin=io.StringIO(""), stdout=out, stderr=err)
    assert code == 2
    assert "ohbuba login" in err.getvalue() and "Traceback" not in err.getvalue()


def test_logout_without_token_is_harmless(workspace):
    out = io.StringIO()
    assert main(["logout"], stdout=out, stdin=io.StringIO("")) == 0
    assert "저장된 토큰이 없습니다" in out.getvalue()


def test_no_secret_environment_is_required(workspace, monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    model = FakeModel([text_response("ok")])
    assert run_cli(["run", "x"], model)[0] == 0


def test_entry_point_help_runs_as_a_module():
    env = dict(os.environ, PYTHONUTF8="1")
    proc = subprocess.run([sys.executable, "-m", "ohbuba", "--help"], capture_output=True,
                          text=True, encoding="utf-8", env=env, timeout=60)
    assert proc.returncode == 0 and "login" in proc.stdout and "run" in proc.stdout
