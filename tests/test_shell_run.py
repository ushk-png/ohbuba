from __future__ import annotations

import json
import os
import sys
import time

import pytest

from ohbuba.tools.base import ToolEnv, ToolLimits, ToolRegistry
from ohbuba.tools.shell_run import ShellRun, child_env, is_secret_name
from ohbuba.tools.workspace import Workspace

PY = f'"{sys.executable}"' if os.name != "nt" else f"& '{sys.executable}'"


def shell(root, limits=None, **args):
    env = ToolEnv(Workspace([root]), limits or ToolLimits())
    return ToolRegistry([ShellRun()]).execute("shell_run", json.dumps(args), env)


@pytest.mark.parametrize("name", ["XAI_API_KEY", "GITHUB_TOKEN", "my_secret", "DB_PASSWORD", "aws_access_key_id"])
def test_secret_names_are_detected(name):
    assert is_secret_name(name)


@pytest.mark.parametrize("name", ["PATH", "HOME", "LANG", "PYTHONUTF8", "OHBUBA_HOME"])
def test_ordinary_names_are_kept(name):
    assert not is_secret_name(name)


def test_child_env_strips_secrets_and_redirects_tmp(tmp_path):
    base = {"PATH": "/bin", "XAI_API_KEY": "x", "GH_TOKEN": "y", "Some_Password": "z", "TMPDIR": "/tmp"}
    out = child_env(base, tmp_path / "t")
    assert out["PATH"] == "/bin"
    assert not {"XAI_API_KEY", "GH_TOKEN", "Some_Password"} & set(out)
    assert out["TMPDIR"] == out["TEMP"] == out["TMP"] == str(tmp_path / "t")
    assert out["PYTHONUTF8"] == "1"


def test_real_process_does_not_see_secret_env(tmp_path, monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", "should-not-leak")
    monkeypatch.setenv("MY_TOKEN", "should-not-leak")
    r = shell(tmp_path, command=f'{PY} -c "import os; print(sorted(k for k in os.environ if \'TOKEN\' in k or \'API_KEY\' in k))"')
    assert r.ok and "[]" in r.text and "should-not-leak" not in r.text


def test_tmp_dir_is_inside_workspace(tmp_path):
    r = shell(tmp_path, command=f'{PY} -c "import tempfile; print(tempfile.gettempdir())"')
    assert r.ok
    inside = str((tmp_path / ".ohbuba" / "tmp").resolve())
    assert inside in os.path.realpath(r.text.split("\n", 1)[1].strip())


def test_runs_in_workspace_cwd_and_reports_exit_code_zero(tmp_path):
    r = shell(tmp_path, command=f'{PY} -c "import os; print(os.getcwd())"')
    assert r.ok and r.text.startswith("종료 코드 0")
    assert os.path.realpath(str(tmp_path)) in os.path.realpath(r.text.split("\n", 1)[1].strip())


def test_failure_returns_not_ok_and_keeps_full_output(tmp_path):
    big = 20_000
    r = shell(tmp_path, ToolLimits(output_max_chars=100, output_max_lines=3),
              command=f'{PY} -c "print(\'e\'*{big}); import sys; sys.exit(3)"')
    assert not r.ok and r.keep_full and "종료 코드 3" in r.text
    assert r.text.count("e") >= big  # 실패한 명령의 출력은 자르지 않는다


def test_success_with_long_output_is_cut_by_registry(tmp_path):
    r = shell(tmp_path, ToolLimits(output_max_chars=100, output_max_lines=3),
              command=f'{PY} -c "print(\'o\'*5000)"')
    assert r.ok and "…[전체" in r.text and len(r.text) < 1000


def test_timeout_kills_process_and_says_how_to_proceed(tmp_path):
    start = time.monotonic()
    r = shell(tmp_path, command=f'{PY} -c "import time; time.sleep(30)"', timeout_sec=1)
    assert time.monotonic() - start < 15
    assert not r.ok and "시간 초과" in r.text and "다음:" in r.text


def test_empty_command_is_an_error(tmp_path):
    assert not shell(tmp_path, command="   ").ok


def test_timeout_is_capped_by_limit(tmp_path):
    # 최대값을 넘는 요청도 받아들여지되 상한으로 줄어든다(여기서는 상한을 1초로 낮춰 확인)
    r = shell(tmp_path, ToolLimits(shell_timeout_max_sec=1), command=f'{PY} -c "import time; time.sleep(20)"', timeout_sec=500)
    assert not r.ok and "1초" in r.text
