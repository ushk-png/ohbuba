"""C17~C23: 자동 모드, 원격(Telegram), 옛 수준 이전, 경로 판정, 카드 문구, 비git, 원격 웹·DB 권한."""

from __future__ import annotations

import copy
import io
import os
from pathlib import Path

import pytest
from common import (
    Rig2C,
    call,
    delete,
    edit,
    log_rows,
    make_repo,
    ohbuba_home,
    shell,
    text_response,
    use_fixture_identity,
    write_config,
)

from fakes import FakeClock
from ohbuba.cli import main
from ohbuba.commands import handle_command
from ohbuba.config import DEFAULTS, Config
from ohbuba.models.fake import FakeModel, tool_response


# ------------------------------------------------------------------ C17
def many_deletes(n):
    return [delete(f"f{i}.txt") for i in range(n)] + [text_response("끝")]


def files(n):
    return {f"f{i}.txt": "x\n" for i in range(n)} | {"a.txt": "x\n"}


def test_c17_auto_runs_agent_high_risk_with_notices_logs_it_and_pauses_after_ten(tmp_path, monkeypatch):
    cfg = write_config({"approvals": {"auto": {"pause_after_high_risk": 10}}})  # 기본은 0(멈추지 않음): 10으로 켠 경우
    r = Rig2C(tmp_path, monkeypatch, many_deletes(12), mode="auto", answers=False, files=files(12), config=cfg)
    r.say("정리해줘")
    assert len(r.notes) == 10 and r.cards == []  # 10건까지 알림만, 11번째부터는 묻지 않고 실행하지 않는다
    assert sum(1 for x in log_rows() if x["result"] == "자동 모드") == 10
    remaining = [p for p in r.work.glob("f*.txt")]
    assert len(remaining) == 2  # 열한 번째·열두 번째는 실행되지 않았다


def test_c17_pause_zero_never_pauses(tmp_path, monkeypatch):
    # 기본값(0)이 멈추지 않는다. A2 6.2 삭제 자동 통과 상한(기본 10건)은 이 시험의 대상이 아니라 넓혀 둔다
    cfg = write_config({"safety": {"auto_pass": {"max_deletes": 100}}})
    r = Rig2C(tmp_path, monkeypatch, many_deletes(12), mode="auto", answers=False, files=files(12), config=cfg)
    r.say("정리해줘")
    assert r.cards == [] and len(r.notes) == 12


def test_c17_auto_cannot_be_turned_on_by_the_model_telegram_or_without_the_warning(tmp_path, monkeypatch):
    r = Rig2C(tmp_path, monkeypatch, [call("ohbuba_command", {"command": "설정 바꾸기", "args": {"name": "승인수준", "value": "auto"},
                                                               "user_quote": "자동 모드로 해줘"}), text_response("끝")],
              mode="high_only", answers=True)
    r.say("자동 모드로 해줘")
    assert r.approver.approval_mode == "high_only"  # 말로 요청해도 켜지지 않는다(설정 화면 안내)
    out = handle_command("/승인 자동 켜기", r.kernel, r.rig.observer, channel="telegram", user="1")
    assert ("이 컴퓨터" in out or "쓸 수 없" in out) and r.approver.approval_mode == "high_only"


def test_c17_a_restart_starts_in_the_saved_mode_never_in_auto(tmp_path, monkeypatch):
    from ohbuba.safety.modes import resolve_mode
    assert resolve_mode({"approvals": {"mode": "auto"}})[0] != "auto"
    assert resolve_mode({"approvals": {"default_level": "all"}})[0] == "high_only"


def _priced_config(daily_usd: float) -> Config:
    raw = copy.deepcopy(DEFAULTS)
    raw["budget"]["prices_usd_per_mtok"] = {
        "default": {"input": 1000.0, "cached_input": 100.0, "output": 2000.0},
        "long_context": {"threshold_tokens": 200_000, "input": 1000.0, "cached_input": 100.0, "output": 2000.0}}
    raw["budget"]["daily_usd"] = daily_usd
    raw["limits"]["interactive_cost_usd"] = 100
    return Config(raw)


def test_c17_daily_cap_stays_in_auto_mode(tmp_path, monkeypatch):
    """자동 모드도 하루 비용 상한에서 멈춘다(점검 A 중간 #20: 건너뛰던 시험을 가짜 시계로 채움)."""
    steps = [tool_response(("files_read", {"path": "a.txt"}), input_tokens=10_000, output_tokens=0),  # 환산 $10
             text_response("호출되면 안 됨")]
    r = Rig2C(tmp_path, monkeypatch, steps, mode="auto", config=_priced_config(1), clock=FakeClock())
    r.say("읽어줘")
    resp = r.rig.sink.responses[-1]
    assert resp.outcome == "error" and "하루 상한" in resp.text
    assert len(r.rig.model.requests) == 1  # 자동 모드라고 더 호출하지 않는다


@pytest.mark.usefixtures("legacy_limits")
def test_c17_hard_time_cap_stays_in_auto_mode(tmp_path, monkeypatch):
    """자동 모드도 1회 실행 시간 한도에서 멈추고, 상위 한도(기본 25분)를 넘었으면 연장도 묻지 않는다."""
    clock = FakeClock()

    def slow_read(_req):
        clock.advance(30 * 60)  # 한 단계에 30분: 25분 상한을 넘는다
        return tool_response(("files_read", {"path": "a.txt"}))

    r = Rig2C(tmp_path, monkeypatch, [slow_read, text_response("호출되면 안 됨")], mode="auto", clock=clock)
    r.say("읽어줘")
    resp = r.rig.sink.responses[-1]
    assert resp.outcome == "time_limit" and "호출되면 안 됨" not in resp.text
    assert all(req.purpose != "limit_review" for req in r.rig.model.requests)  # 25분을 넘겨 연장을 묻지도 않는다


# ------------------------------------------------------------------ C19
def run_cli(tmp_path, monkeypatch, level, steps):
    use_fixture_identity(monkeypatch)
    ws = make_repo(tmp_path / "ws", {"a.txt": "x\n", "build/o1.txt": "1\n"})
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(f"approvals:\n  default_level: {level}\n", encoding="utf-8")
    model = FakeModel(steps)
    out, err = io.StringIO(), io.StringIO()
    code = main(["--config", str(cfg_path), "--workspace", str(ws), "run", "정리해줘"], model_factory=lambda _c: model,
                stdin=io.StringIO("n\nn\nn\n"), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue(), cfg_path


@pytest.mark.parametrize("old,cards,notice", [("few", 0, False), ("always", 0, True), ("all", 0, True)])
def test_c19_old_levels_map_to_the_new_modes_keep_the_old_key_and_never_start_auto(tmp_path, monkeypatch, old, cards, notice):
    steps = [shell("git status"), delete("build/o1.txt"), text_response("끝")]  # 중위험 예시는 안전 목록의 명령(점검 A S1)
    code, out, err, cfg = run_cli(tmp_path, monkeypatch, old, steps)
    # 셸 출력을 본 뒤라도 대상이 그 글에 없으면 휴지통 삭제는 카드 없음(사용자 결정 2026-12-26)
    assert out.count("┌─ 승인이 필요합니다") == cards, out[:400]
    assert ("승인 모드로 바뀌었습니다" in err) == notice
    assert f"default_level: {old}" in cfg.read_text(encoding="utf-8")  # 옛 키는 지워지지 않는다


# ------------------------------------------------------------------ C20
def test_c20_a_symlink_that_points_outside_the_workspace_asks_before_reading(tmp_path, monkeypatch):
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    (outside / "s.txt").write_text("secret-ish\n", encoding="utf-8")
    r = Rig2C(tmp_path, monkeypatch, [call("files_read", {"path": "lnk/s.txt"}), text_response("끝")], mode="high_only", answers=False)
    try:
        os.symlink(outside, r.work / "lnk")
    except OSError:
        pytest.skip("심볼릭 링크를 만들 수 없는 환경")
    r.say("읽어줘")
    assert len(r.cards) == 1 and "작업 공간 밖" in r.cards[0].render()


def test_c20_case_only_paths_follow_the_os(tmp_path, monkeypatch):
    r = Rig2C(tmp_path, monkeypatch, [delete("BUILD/o1.txt"), text_response("끝")], mode="high_only", answers=False)
    insensitive = (r.work / "BUILD").exists()  # 이 파일 시스템이 대소문자를 구분하지 않으면 같은 경로
    r.say("build 폴더 지워줘")
    if insensitive:
        assert r.cards == []  # 같은 경로: 사용자 요청
    else:
        assert len(r.cards) <= 1 and (r.work / "build" / "o1.txt").exists()  # 다른 경로: 요청 아님(도구도 거부)


# ------------------------------------------------------------------ C21
def test_c21_cards_use_the_code_judged_origin_text_instead_of_fixed_phrases(tmp_path, monkeypatch):
    r = Rig2C(tmp_path, monkeypatch, [delete("build/o1.txt", "정리가 필요합니다"), text_response("끝")], mode="high_only", answers=False)
    r.say("정리해줘")
    # 2F-27: 삭제는 휴지통으로 옮겨 카드가 없으므로, 카드 문구 대신 휴지통 이동(복구 가능)을 확인한다
    assert r.cards == [] and in_trash("o1.txt")
    for phrase in ("사용자가 파일 삭제를 요청했습니다", "모델이 작업을 위해", "판단했습니다"):
        assert all(phrase not in t for t in r.notes)


def test_c21_a_request_containing_a_secret_does_not_match_and_asks(tmp_path, monkeypatch):
    secret = "ghp_" + "A" * 30
    name = f"build/{secret}.txt"
    r = Rig2C(tmp_path, monkeypatch, [delete(name), text_response("끝")], mode="high_only", answers=False,
              files={f"build/{secret}.txt": "k\n", "a.txt": "x\n"})
    r.say(f"{name} 지워줘")
    # 2F-27: 비밀값이 든 요청은 여전히 사용자 요청으로 맞지 않지만, 삭제는 휴지통으로 옮겨 카드 없이 진행한다
    assert r.cards == [] and in_trash(f"{secret}.txt")
    assert all(secret not in t for t in r.notes)


# ------------------------------------------------------------------ C22
def test_c22_nongit_new_file_has_no_card_and_overwrite_follows_the_origin_table(tmp_path, monkeypatch):

    r = Rig2C(tmp_path / "new", monkeypatch, [call("files_edit", {"path": "new.txt", "start_line": 1, "end_line": 0, "old_text": "", "new_text": "n\n"}),
                                              text_response("끝")], mode="high_only", answers=False, repo=False, files={"old.txt": "o\n"})
    r.say("새 파일을 만들어줘")
    assert r.cards == [] and (r.work / "new.txt").exists()
    # 덮어쓰기: 에이전트가 만든 것은 카드, 사용자가 대상을 적은 것은 백업 후 알림, 자동 모드는 알림
    agent = Rig2C(tmp_path / "agent", monkeypatch, [edit("old.txt", "o", "O"), text_response("끝")], mode="high_only", answers=False,
                  repo=False, files={"old.txt": "o\n"})
    agent.say("고쳐줘")
    assert len(agent.cards) == 1 and (agent.work / "old.txt").read_text() == "o\n"
    user = Rig2C(tmp_path / "user", monkeypatch, [edit("old.txt", "o", "O"), text_response("끝")], mode="high_only", answers=False,
                 repo=False, files={"old.txt": "o\n"})
    user.say("old.txt를 고쳐줘")
    assert user.cards == [] and (user.work / "old.txt").read_text() == "O\n" and user.notes
    backups = list(ohbuba_home().rglob("old.txt*")) + list(ohbuba_home().rglob("*backup*"))
    assert backups, "덮어쓰기 전 백업이 만들어져야 한다"
    auto = Rig2C(tmp_path / "auto", monkeypatch, [edit("old.txt", "o", "O"), text_response("끝")], mode="auto", answers=False, repo=False,
                 files={"old.txt": "o\n"})
    auto.say("고쳐줘")
    assert auto.cards == [] and auto.notes and (auto.work / "old.txt").read_text() == "O\n"


# ------------------------------------------------------------------ C23
def test_c23_no_same_kind_checkbox_remote_web_cannot_change_the_mode_and_db_files_are_private(tmp_path, ohbuba_home, monkeypatch):
    js = (Path("src/ohbuba/gateway/web/static/app.js")).read_text(encoding="utf-8")
    html = Path("src/ohbuba/gateway/web/static/index.html").read_text(encoding="utf-8")
    assert "같은 종류 허용" not in js + html and "allow_kind" not in js + html
    from test_usability import _close, _json, _stack
    s = _stack(tmp_path, ohbuba_home, [], monkeypatch, telegram=False)
    try:
        import ohbuba.gateway.web.server as web_server
        monkeypatch.setattr(web_server, "is_loopback", lambda client: False)
        for body in ({"mode": "medium_up"}, {"mode": "auto"}):
            st, _ = _json(s, "POST", "/api/approvals/level", body)
            assert st in (400, 401, 403) and s.gateway.approval_mode == "high_only"
        st, _ = _json(s, "POST", "/api/approvals/auto", {"confirm": True})
        assert st in (401, 403) and s.gateway.approval_mode == "high_only"
    finally:
        _close(s)
    if os.name != "nt":
        base = ohbuba_home / "state.db"
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(base) + suffix)
            if p.exists():
                assert oct(p.stat().st_mode & 0o777) == "0o600", p.name
from trashcheck import in_trash  # noqa: E402

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)
