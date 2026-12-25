"""2F-58 PR 1: 전체 검토에서 나온 작은 결함(H1, M2, M3, L1)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from fakes import make_rig
from ohbuba import locks
from ohbuba.config import Config
from ohbuba.gateway.hub import Gateway
from ohbuba.models.fake import text_response
from ohbuba.tools.shell_run import child_env

ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------ H1: 오류 한 번으로 "작업 중"이 남지 않는다
@pytest.mark.parametrize("broken", ["_daily_maintenance", "_collect_patch", "_receipt_line", "status_info"])
def test_h1_a_failure_around_the_run_is_reported_once_and_frees_the_conversation(tmp_path, monkeypatch, broken):
    rig = make_rig(tmp_path, [text_response("답")])

    def boom(*_args, **_kwargs):
        raise OSError("디스크 오류")

    monkeypatch.setattr(rig.kernel, broken, boom)
    rig.kernel.handle("안녕")
    assert [r.outcome for r in rig.sink.responses] == ["error"]
    assert "내부 오류" in rig.sink.responses[0].text
    assert rig.kernel._run is None and not locks.BUDGET.holding
    monkeypatch.undo()
    assert rig.kernel.new_conversation()


# ------------------------------------------------------------------ M2: 자동 모드 경고의 한도 숫자
def test_m2_the_server_warning_reads_the_current_limits():
    config = Config()
    config.raw["budget"]["daily_usd"] = 77
    gateway = Gateway()
    gateway.config_fn = lambda: config
    warning = gateway.enable_auto_mode(local=True, confirmed=False, record_refusal=False)
    assert "$77" in warning and "30분" in warning and "$30" not in warning
    config.raw["run_time_limit_min"] = 45
    assert "45분" in gateway.AUTO_WARNING


def test_m2_no_stale_numbers_in_the_three_places():
    app = (ROOT / "src/ohbuba/gateway/web/static/app.js").read_text(encoding="utf-8")
    shown = next(line for line in app.splitlines() if "var AUTO_WARNING" in line)
    docs = (ROOT / "docs/approvals.md").read_text(encoding="utf-8")
    for text in (shown, Gateway().AUTO_WARNING, docs):
        assert "$30" not in text and "25분" not in text
    assert "하루 예산과 작업 시간 한도는 설정한 값 그대로입니다" in shown
    assert "gateway.config_fn = lambda: kernel.config" in (ROOT / "src/ohbuba/cli.py").read_text(encoding="utf-8")


# ------------------------------------------------------------------ M3: /검토도 하루 예산을 본다
def test_m3_review_over_the_daily_cap_does_not_call_the_model(tmp_path):
    rig = make_rig(tmp_path, [text_response("답"), text_response("부르면 안 됨")])
    rig.kernel.handle("안녕")
    rig.kernel._config.raw["budget"]["daily_usd"] = 0.0000001
    assert rig.kernel.review() is None
    assert len(rig.model.requests) == 1
    last = rig.sink.responses[-1]
    assert last.outcome == "error" and "하루 상한에 닿음" in last.text and "budget.daily_usd" in last.text
    assert rig.session.review_count == 0 and not locks.BUDGET.holding


# ------------------------------------------------------------------ L1: GIT_CONFIG_* 는 한 묶음
GIT_GROUP = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.quotepath", "GIT_CONFIG_VALUE_0": "false"}


def test_l1_the_git_config_group_is_passed_or_dropped_together(tmp_path):
    env = child_env({"PATH": "/bin", "HOME": "/h", **GIT_GROUP}, tmp_path)
    assert not set(GIT_GROUP) & set(env) and env["PATH"] == "/bin"
    assert "XAI_API_KEY" not in child_env({"XAI_API_KEY": "x", **GIT_GROUP}, tmp_path)


@pytest.mark.skipif(sys.platform == "win32", reason="자식 환경을 최소한으로 만들어 git을 부르는 확인은 macOS·Linux에서만 한다")
def test_l1_git_works_in_the_child_environment(tmp_path):
    import os

    repo = tmp_path / "repo"
    repo.mkdir()
    env = child_env({"PATH": os.environ["PATH"], "HOME": str(tmp_path), **GIT_GROUP}, tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=repo, env=env, check=True)
    done = subprocess.run(["git", "status"], cwd=repo, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
