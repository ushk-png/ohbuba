"""첫 사용 점검(다른 에이전트의 보고서 20)에서 고친 것: 로그인 전 웹, 비git 결과 파일, 카드 문구, 명령 문구."""

from __future__ import annotations

import io
from types import SimpleNamespace

import pytest

from fakes import FakeClock, ScriptedApprover, make_rig
from ohbuba.models.fake import text_response, tool_response
from test_telegram import USER, rig, server  # noqa: F401  (Telegram 시험 대역을 그대로 쓴다)

pytestmark = pytest.mark.usefixtures("confirm_high")  # 카드 규칙 시험(지금의 중위험까지 확인)


def _create(path, body="hello\n"):
    return ("files_edit", {"path": path, "start_line": 1, "end_line": 0, "old_text": "", "new_text": body})


def _plain(tmp_path, files):
    ws = tmp_path / "plain"
    ws.mkdir()
    for name, body in files.items():
        (ws / name).write_text(body, encoding="utf-8")
    return ws


# ---------------------------------------------------------------- 1. 로그인 전에도 웹은 켜진다
def test_web_model_starts_without_login_and_asks_for_login_when_used():
    from ohbuba.cli import default_model_factory
    from ohbuba.config import Config
    from ohbuba.errors import ModelError
    from ohbuba.models.base import ModelRequest

    with pytest.raises(ModelError):  # 터미널 실행(run 메시지, 대화형)은 지금처럼 바로 안내한다
        default_model_factory(Config())
    model = default_model_factory(Config(), require_login=False)
    with pytest.raises(ModelError) as info:  # 질문하면 로그인 안내가 답으로 간다
        model.complete(ModelRequest(messages=[{"role": "user", "content": "안녕"}], tools=[], conv_id="c", model="x"))
    assert "ohbuba login" in info.value.format()


def test_web_command_passes_require_login_false():
    import inspect

    from ohbuba import cli

    source = inspect.getsource(cli.main)
    assert 'require_login=args.command != "web"' in source


# ---------------------------------------------------------------- 3. git이 아닌 폴더에서 만든 파일도 결과 목록에 든다
def test_nongit_run_lists_the_files_it_made_and_not_older_files(tmp_path):
    ws = _plain(tmp_path, {"old.txt": "앞에서 만든 파일\n"})
    made = make_rig(tmp_path, [tool_response(_create("memo2.txt")), text_response("만들었습니다"),
                              text_response("아무것도 안 했습니다")],
                   workspace_root=ws, approver=ScriptedApprover(True))
    made.kernel.handle("memo2.txt를 만들어 줘")
    assert (ws / "memo2.txt").is_file()
    files = [f["path"] for f in made.sink.responses[-1].files]
    assert files == ["memo2.txt"]  # 실행 전부터 있던 old.txt는 빠진다
    made.kernel.handle("고마워")
    assert list(made.sink.responses[-1].files) == []  # 앞 실행에서 만든 파일은 다음 실행의 결과가 아니다


def test_plain_listing_skips_tool_folders_and_gives_up_on_huge_folders(tmp_path, monkeypatch):
    from ohbuba.checks import runtime

    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text("x", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.txt").write_text("a", encoding="utf-8")
    assert set(runtime._plain_listing(tmp_path)) == {"sub/a.txt"}
    monkeypatch.setattr(runtime, "_PLAIN_MAX_FILES", 0)
    assert runtime._plain_listing(tmp_path) is None  # 너무 많으면 목록을 만들지 않는다(예전처럼 빈 목록)


# ---------------------------------------------------------------- 9. 승인 카드 문구
@pytest.mark.usefixtures("confirm_medium")
def test_nongit_new_file_card_says_it_creates_a_file(tmp_path):
    ws = _plain(tmp_path, {})
    approver = ScriptedApprover(True)
    approver.approval_mode = "medium_up"  # 기본(고위험만 확인)에서는 새 파일을 묻지 않는다
    made = make_rig(tmp_path, [tool_response(_create("memo2.txt")), text_response("끝")],
                   workspace_root=ws, approver=approver)
    made.kernel.handle("정리해줘")  # 파일 이름을 말하지 않아 에이전트가 만든 행동이 된다(카드가 뜬다)
    card = approver.cards[0]
    assert card.command_text == "새 파일 만들기: memo2.txt" and card.title == "새 파일 1개를 만듭니다"
    assert "1~0줄" not in card.command_text and "작업 복사본이 git" not in card.reversible


def test_edit_command_line_wording():
    from ohbuba.safety.gate import _edit_command

    base = {"path": "a.txt", "old_text": "", "new_text": "x"}
    assert _edit_command({**base, "start_line": 1, "end_line": 0}, new_file=True) == "새 파일 만들기: a.txt"
    assert _edit_command({**base, "start_line": 3, "end_line": 2}) == "파일 수정: a.txt (3번째 줄 앞에 끼워 넣기)"
    assert _edit_command({**base, "start_line": 2, "end_line": 4}) == "파일 수정: a.txt (2~4줄)"


def test_fallback_card_does_not_claim_a_git_copy_outside_git():
    from ohbuba.safety.gate import SafetyGate
    from ohbuba.tools.registry import default_registry

    tool = default_registry().get("files_edit")
    args = {"path": "a.txt", "start_line": 1, "end_line": 1, "old_text": "a", "new_text": "b"}
    plain = SafetyGate._card(tool, args, None, [], "h", in_git=False)
    assert "바로 바꿉니다" in plain.impact and "git" not in plain.reversible
    in_git = SafetyGate._card(tool, args, None, [], "h", in_git=True)
    assert "작업 복사본" in in_git.impact and "git" in in_git.reversible


# ---------------------------------------------------------------- 10. Telegram 카드에도 쉬운 한 줄
def test_telegram_card_has_the_plain_line():
    from ohbuba.gateway.base import ApprovalView
    from ohbuba.gateway.telegram.adapter import TelegramAdapter
    from ohbuba.safety.approval import Card

    card = Card("명령 하나를 실행합니다", "shell_run", "rm -r build", "지웁니다", "알 수 없음", [],
                plain="파일이나 폴더를 지웁니다. 지운 것은 되돌리기 어렵습니다.")
    clock = FakeClock()
    view = ApprovalView("c1", card, "high", False, "", 0, "33ce6523", clock.time() + 600)
    text = TelegramAdapter._card_text(SimpleNamespace(_clock=clock), view)
    lines = text.splitlines()
    assert lines[0] == "승인 요청: 명령 하나를 실행합니다" and lines[1].startswith("파일이나 폴더를 지웁니다")


def test_telegram_names_computer_only_commands(rig, server):  # noqa: F811
    gw, tg, clock = rig()
    server.push_message(USER, "/기억", date=clock.time())
    server.push_message(USER, "/없는명령", date=clock.time())
    tg.poll_once()
    texts = server.texts(USER)
    assert "/기억은(는) 컴퓨터(웹 화면이나 터미널)에서만 씁니다" in texts[-2] and "/도움말" in texts[-2]
    assert texts[-1].startswith("알 수 없는 명령입니다")


# ---------------------------------------------------------------- 8, 11. /설정 문구
@pytest.fixture
def cmd_rig(tmp_path):
    from ohbuba.gateway.cards import ApprovalPolicy
    from ohbuba.gateway.hub import Gateway

    made = make_rig(tmp_path, [text_response("답")])
    gw = Gateway(clock=FakeClock(), policy=ApprovalPolicy())
    notes: list[str] = []
    gw.notify = lambda text, *a, **k: notes.append(text)
    made.kernel._approver = gw
    made.gw, made.notes = gw, notes
    return made


def _cmd(made, line):
    from ohbuba.commands import handle_command

    return handle_command(line, made.kernel, made.observer, "web", "web-local")


def test_approval_level_takes_the_current_korean_names_and_says_it_once(cmd_rig):
    out = _cmd(cmd_rig, "/설정 승인수준 중위험까지 확인")
    assert cmd_rig.gw.approval_mode == "medium_up" and out.startswith("지금 적용 중: 중위험까지 확인")
    assert len(cmd_rig.notes) == 1 and "바꿨습니다" not in out  # 바꿨다는 말은 알림 한 번만
    assert "되돌리려면 /설정 승인수준 고위험만 확인" in out
    _cmd(cmd_rig, "/설정 승인수준 고위험만 확인")
    assert cmd_rig.gw.approval_mode == "high_only"
    _cmd(cmd_rig, "/설정 승인수준 always")  # 옛 이름도 그대로 받는다
    assert cmd_rig.gw.approval_mode == "medium_up"
    usage = _cmd(cmd_rig, "/설정")
    assert "고위험만 확인 · 중위험까지 확인" in usage and "few" not in usage
    assert "올바르지 않습니다" in _cmd(cmd_rig, "/설정 승인수준 가끔")


def test_settings_message_uses_the_right_particles(cmd_rig):
    out = _cmd(cmd_rig, "/설정 자세히 켜기")
    assert out.startswith("자세히를 끄기에서 켜기로 바꿨습니다") and "(를)" not in out
    out = _cmd(cmd_rig, "/설정 실행시간한도 10")
    assert "실행시간한도를 30에서 10으로 바꿨습니다" in out
    out = _cmd(cmd_rig, "/설정 말명령 끄기")
    assert out.startswith("말명령을 ")


def test_josa_examples():
    from ohbuba.command_settings import _josa

    assert [_josa(w, "을", "를") for w in ("말명령", "자세히", "10", "2")] == ["을", "를", "을", "를"]
    assert [_josa(w, "으로", "로") for w in ("10", "1", "켜기", "하늘", "방식")] == ["으로", "로", "로", "로", "으로"]
    assert _josa("smart", "을", "를") == "을(를)"  # 모르는 글자면 둘 다 적는다


def test_profile_message_is_plain(cmd_rig):
    out = cmd_rig.kernel.set_profile("general")
    assert out == "현재 프로필: general(일반 질문). 다음 메시지부터 이 방식으로 일합니다."


def test_broken_config_names_the_line_not_the_parser(tmp_path):
    from ohbuba.config import load_config
    from ohbuba.errors import ConfigError

    bad = tmp_path / "config.yaml"
    bad.write_text("approvals:\n  mode: [high_only\nui: 1\n", encoding="utf-8")
    with pytest.raises(ConfigError) as info:
        load_config(bad)
    assert "Error" not in info.value.why and "줄 근처" in info.value.why


# ---------------------------------------------------------------- 14, 15. CLI
def test_version_flag(capsys):
    from ohbuba import __version__
    from ohbuba.cli import build_parser

    with pytest.raises(SystemExit):
        build_parser().parse_args(["--version"])
    assert capsys.readouterr().out.strip() == f"ohbuba {__version__}"


def test_login_prints_each_line_at_once_and_no_account_id(monkeypatch):
    from ohbuba import auth, cli

    class Out(io.StringIO):
        flushed = 0

        def flush(self):
            Out.flushed += 1

    def fake_login(print_fn, prompt_fn):
        print_fn("브라우저에서 xAI 로그인 창을 엽니다")
        assert Out.flushed >= 1  # 기다리기 전에 안내가 이미 나갔다
        return auth.Token("a", "r", 0, account_id="acct-123")

    monkeypatch.setattr(auth, "login", fake_login)
    out = Out()
    assert cli._login(out, io.StringIO()) == 0
    assert "acct-123" not in out.getvalue() and "로그인 완료." in out.getvalue()


# ---------------------------------------------------------------- 4, 16. 연결 안내와 백업 목록
def test_cli_telegram_connect_mentions_reconnect_in_a_running_web():
    import inspect

    from ohbuba import setup_commands

    assert "[다시 연결]" in inspect.getsource(setup_commands)


def test_backup_list_shows_when_and_which_files(tmp_path):
    from ohbuba.commands import _backup_where

    row = {"session": "s1", "last": 1_700_000_000.0, "files": ["a.txt", "b.txt", "c.txt", "d.txt"]}
    where = _backup_where(row)
    assert where.startswith(" (마지막 ") and "파일 a.txt, b.txt, c.txt 외 1개" in where
    assert _backup_where({"session": "s2"}) == ""


# ---------------------------------------------------------------- 5. Telegram을 켜지 못하면 이유를 한 줄로
def test_web_start_says_why_telegram_did_not_start(tmp_path, ohbuba_home, monkeypatch):
    import argparse
    import threading

    from ohbuba.secret_store import TELEGRAM_TOKEN, SecretStore
    from test_integration import Stack, wait_for

    s = Stack(tmp_path, ohbuba_home, [])
    SecretStore(None, ohbuba_home / "secrets").save(TELEGRAM_TOKEN, "999:wrong")  # 가짜 서버가 거부하는 토큰
    monkeypatch.setenv("OHBUBA_TELEGRAM_API_BASE", s.fake.base_url)  # 시작할 때도 이 주소를 쓴다
    from ohbuba.gateway.web.run import run_web

    ns = argparse.Namespace(lan=False, port=0, config=None, config_sub=None)
    s.thread = threading.Thread(target=lambda: run_web(ns, s.config, s.gateway, s.kernel, s.observer, s.audit,
                                                       s.session, s.out, s.err, until=s.stop), daemon=True)
    s.thread.start()
    try:
        wait_for(lambda: "웹 화면이 켜졌습니다" in s.out.getvalue(), "웹 시작")
        out = s.out.getvalue()
        assert "Telegram을 켜지 못했습니다: 토큰이 올바르지 않습니다" in out and "[다시 연결]" in out
        assert "999:wrong" not in out
    finally:
        s.close()
