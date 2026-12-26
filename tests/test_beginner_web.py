"""초보자 시험에서 나온 화면 문제(Rev 1.4 묶음 B)의 시험."""

from __future__ import annotations

import pathlib

import pytest

from ohbuba.safety import cardfacts


@pytest.mark.parametrize("command, needle", [
    ("pip install python-pptx", "설치"),
    ("python3 -m pip install requests", "설치"),
    ("rm -rf ~/Library/Caches/pip", "지웁니다"),
    ("ls -la ~/Downloads", "읽기만"),
    ("du -sh ~/Library", "읽기만"),
    ("python3 -c \"print(1+1)\"", "파이썬 한 줄"),
    ("python3 hello.py", "파이썬 프로그램"),
    ("gcc -o scores scores.c", "컴파일"),
    ("python3 -m unittest tests.test_x", "테스트"),
])
def test_plain_line_describes_common_commands(command, needle):
    assert needle in cardfacts.plain_line("shell_run", {}, command)


def test_plain_line_warns_when_listing_personal_folders():
    assert "AI 모델에 전달" in cardfacts.plain_line("shell_run", {}, "ls ~/Downloads")
    assert "AI 모델에 전달" not in cardfacts.plain_line("shell_run", {}, "ls src")


def test_plain_line_does_not_call_writes_read_only():
    assert "읽기만" not in cardfacts.plain_line("shell_run", {}, "echo hi > out.txt")
    assert cardfacts.plain_line("shell_run", {}, "unknowntool --x") == ""
    assert cardfacts.plain_line("files_edit", {}, "") == ""


def test_delete_wins_over_read_in_chain():
    assert "지웁니다" in cardfacts.plain_line("shell_run", {}, "ls && rm -rf build")


def test_stop_closes_pending_cards():
    from ohbuba.gateway.web.adapter import WebAdapter

    assert hasattr(WebAdapter, "close_pending_cards")


def _fake_session(tmp_path):
    from types import SimpleNamespace

    repo = tmp_path / "repo"
    wt = tmp_path / "wt"
    repo.mkdir()
    wt.mkdir()
    return SimpleNamespace(workspace=SimpleNamespace(
        original_root=repo, worktree=SimpleNamespace(path=wt, repo_root=repo)))


def test_export_lists_and_reads_only_files_inside_worktree(tmp_path):
    from ohbuba.gateway.web import exports

    session = _fake_session(tmp_path)
    wt = session.workspace.worktree.path
    (wt / "a.txt").write_text("hi", encoding="utf-8")
    (wt / "deck.pptx").write_bytes(b"PK\x00\x03binary")
    (wt / "scores").write_bytes(b"\x7fELF\x00\x00")
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    (wt / "link.txt").symlink_to(tmp_path / "secret.txt")
    names = ("a.txt", "deck.pptx", "scores", "link.txt", "../secret.txt", "/etc/passwd", "missing.txt")

    files = {f["name"]: f for f in exports.list_files(session, names)}

    assert set(files) == {"a.txt", "deck.pptx", "scores"}
    assert files["deck.pptx"]["binary"] and not files["deck.pptx"]["byproduct"]
    assert files["scores"]["byproduct"]  # 확장자 없는 컴파일 산출물
    assert exports.read_file(session, "deck.pptx") == ("deck.pptx", b"PK\x00\x03binary")
    for bad in ("link.txt", "../secret.txt", "/etc/passwd", "", "missing.txt", ".."):
        assert exports.read_file(session, bad) is None


def test_export_zip_skips_unsafe_names(tmp_path):
    import io
    import zipfile

    from ohbuba.gateway.web import exports

    session = _fake_session(tmp_path)
    (session.workspace.worktree.path / "a.txt").write_text("hi", encoding="utf-8")
    data = exports.make_zip(session, ["a.txt", "../x", "/etc/passwd"])
    assert data is not None
    assert zipfile.ZipFile(io.BytesIO(data)).namelist() == ["a.txt"]
    assert exports.make_zip(session, ["../x"]) is None


def test_web_upload_rejection_has_alternative_hint():
    import inspect

    from ohbuba.attachments import intake
    from ohbuba.attachments.store import format_hint

    assert "한글에서" in format_hint("hwp") and "txt" in format_hint("zzz")
    assert "format_hint(extension(item.name))" in inspect.getsource(intake)  # 저장만 한 파일 알림(웹·Telegram 공통)이 같은 안내를 쓴다


def test_static_beginner_texts():
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "src" / "ohbuba" / "gateway" / "web" / "static"
    guide = (static / "guide.js").read_text(encoding="utf-8")
    home = (static / "home.js").read_text(encoding="utf-8")
    app = (static / "app.js").read_text(encoding="utf-8")
    assert "모델 연결이 아직 안 됐습니다" in guide and "⌘+스페이스" in guide
    assert "코딩 숙제" in home and "README" not in home and "/예약" not in home
    assert "refreshFiles" in app and "closeOpenCards" in app and "내용을 입력하거나" in app


def test_changed_files_keeps_korean_names_and_skips_internal_dirs(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from gitrepo import git, make_repo, use_fixture_identity
    from ohbuba.gateway.web import exports

    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "repo", {"a.txt": "one\n"})
    base = git(repo, "rev-parse", "HEAD").strip()
    (repo / "성적_평균.png").write_bytes(b"\x89PNG\0")
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    (repo / ".ohbuba").mkdir()
    (repo / ".ohbuba" / "x").write_text("x", encoding="utf-8")
    session = SimpleNamespace(workspace=SimpleNamespace(
        original_root=repo, worktree=SimpleNamespace(path=repo, repo_root=repo, base_commit=base)))

    names = exports.changed_files(session)

    assert set(names) == {"a.txt", "성적_평균.png"}
    assert {f["name"] for f in exports.list_files(session, names)} == {"a.txt", "성적_평균.png"}


def test_git_runner_keeps_korean_file_names_readable(tmp_path, monkeypatch):
    """git status와 패치가 한글 파일 이름을 "\\352\\262…"로 인용하면 변경 파일을 놓친다(Rev 1.4 B 보고서)."""
    from gitrepo import git, make_repo, use_fixture_identity
    from ohbuba.gitutil import SubprocessGit

    use_fixture_identity(monkeypatch)
    repo = make_repo(tmp_path / "repo", {"a.txt": "one\n"})
    base = git(repo, "rev-parse", "HEAD").strip()
    (repo / "성적_평균.txt").write_text("hi\n", encoding="utf-8")
    runner = SubprocessGit()
    runner.run(["add", "--intent-to-add", "--all"], repo)

    assert "성적_평균.txt" in runner.run(["status", "--porcelain"], repo).out
    assert "성적_평균.txt" in runner.run(["diff", "--name-only", base], repo).out
    assert "b/성적_평균.txt" in runner.run(["diff", "--no-color", base], repo).out


def test_ui_polish_rules_present():
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "src" / "ohbuba" / "gateway" / "web" / "static"
    css = (static / "app.css").read_text(encoding="utf-8")
    app = (static / "app.js").read_text(encoding="utf-8")
    hist = (static / "history.js").read_text(encoding="utf-8")
    assert "--side-w:19.8rem" in css  # 사이드바를 20% 넓힘(16.5rem × 1.2)
    assert "white-space:pre-wrap" in css.split(".code pre{background:transparent", 1)[1].split("}", 1)[0]  # 코드는 줄바꿈
    assert "min-width:min(8rem,100%)" in css  # 첫 순간 글자가 세로로 쌓이지 않게
    assert "작업 과정 · " in app and "g.open = false" in app  # 작업 과정은 눌러서 아래로 펼친다
    assert "sb-del" in hist and "aria-label" in hist  # 대화 목록 동작은 아이콘 버튼


def test_result_files_follow_the_last_run(tmp_path):
    from ohbuba.gateway.events import AGENT_RESPONSE, Event
    from ohbuba.gateway.web import exports
    from ohbuba.gateway.web.adapter import WebAdapter

    session = _fake_session(tmp_path)
    wt = session.workspace.worktree.path
    (wt / "deck.pptx").write_bytes(b"PK\0")
    (wt / "scores").write_bytes(b"\x7fELF\0")
    (wt / "old.txt").write_text("앞 실행", encoding="utf-8")
    adapter = WebAdapter()
    adapter.send(Event(AGENT_RESPONSE, "s", "web", payload={
        "text": "끝", "part": 1, "parts": 1, "outcome": "ok", "status": "",
        "files": [{"path": "deck.pptx", "kind": "binary"}, {"path": "scores", "kind": "byproduct"}]}))

    listing = {f["name"]: f for f in exports.result_listing(session, adapter.result_files)}

    assert set(listing) == {"deck.pptx", "scores"}  # 앞 실행의 old.txt는 목록에 없다
    assert listing["scores"]["byproduct"] and not listing["deck.pptx"]["byproduct"]
    adapter.send(Event(AGENT_RESPONSE, "s", "web", payload={"text": "x", "part": 1, "parts": 1, "outcome": "ok",
                                                            "status": "", "files": []}))
    assert adapter.result_files == []


def test_hub_deliver_carries_files_on_last_part():
    import inspect

    from ohbuba.gateway import hub

    assert '"files": [dict(f) for f in response.files]' in inspect.getsource(hub.Gateway.deliver)


def test_code_words_after_key_are_not_masked_as_secrets():
    from ohbuba.safety.secrets import redact

    code = "top = max(avgs, key=lambda x: x[5])"
    assert redact(code) == code  # `key=lambda`는 비밀이 아니다
    assert "[비밀]" in redact("API_KEY=abcdef123456")  # 진짜 값은 그대로 가린다
    assert "[비밀]" in redact("password=hunter2hunter2")


def test_runs_program_and_plain_line_for_compound_commands():
    from ohbuba.safety.cardfacts import plain_line, runs_program

    compile_run = "clang -Wall -o scores scores.c && printf '3\\n70\\n' | ./scores; echo exit:$?"
    assert runs_program(compile_run)
    assert "바로 실행" in plain_line("shell_run", {}, compile_run)
    assert not runs_program("clang -o scores scores.c")
    assert not runs_program("python3 -m pytest -q")
    assert not runs_program("python3 -m pip install --user x")
    assert not runs_program("ls -la")
    file_then_check = "python3 build.py && python3 -c \"print(1)\""
    assert runs_program(file_then_check)
    assert plain_line("shell_run", {}, file_then_check) == "파이썬 프로그램을 실행합니다: build.py"


def test_answer_says_program_was_run_instead_of_not_run():
    import inspect

    from ohbuba.kernel.loop import Kernel

    src = inspect.getsource(Kernel._unspecified_note)
    assert "program_ran" in src and "실행해 확인하지 않음" in src  # 직접 실행했으면 "확인하지 않음"을 붙이지 않는다


def test_progress_lines_say_what_the_command_does():
    from ohbuba.kernel.loop import _tool_step
    from ohbuba.safety.cardfacts import step_phrase

    assert _tool_step("shell_run", {"command": "pwd"}) == "현재 위치 확인 중"
    assert _tool_step("shell_run", {"command": "which rustc"}) == "rustc 설치 확인 중"
    assert _tool_step("shell_run", {"command": "rustc --version"}) == "rustc 버전 확인 중"
    assert _tool_step("shell_run", {"command": "python3 make_pptx.py"}) == "파이썬 프로그램 실행: make_pptx.py 중"
    assert _tool_step("shell_run", {"command": "pip install python-pptx"}) == "프로그램 설치 중"
    assert _tool_step("shell_run", {"command": "pytest -q"}) == "테스트 실행 중"
    assert _tool_step("shell_run", {"command": "pwd && ls"}) == "현재 위치 확인 · 폴더 내용 확인 중"
    assert _tool_step("shell_run", {"command": "rm -rf build"}) == "⚠ 삭제 명령 실행 중"  # 삭제 경고는 그대로
    assert _tool_step("shell_run", {"command": "./weird --flag"}) == "명령 실행 중: weird"  # 모르면 이전처럼 이름만
    assert step_phrase("echo hi | sed s/h/j/") == "글 출력"
    assert step_phrase("customtool arg") == ""


def test_web_progress_line_shows_only_the_domain():
    from ohbuba.kernel.loop import _tool_step

    line = _tool_step("web_fetch", {"url": "https://docs.rs/pptx/latest/x?token=abc#frag"})
    assert line == "웹 페이지 여는 중: docs.rs" and "token" not in line
    assert _tool_step("web_fetch", {"url": "not a url"}) == "웹 페이지 여는 중"


def test_card_and_auto_mode_styles_have_no_red_and_plain_code_boxes():
    import pathlib

    css = pathlib.Path("src/ohbuba/gateway/web/static/app.css").read_text(encoding="utf-8")
    js = pathlib.Path("src/ohbuba/gateway/web/static/app.js").read_text(encoding="utf-8")
    tail = css[css.index("카드 다듬기"):]
    assert "var(--danger)" not in tail and "185,28,28" not in tail
    assert ".card pre,.card .code{background:transparent" in tail
    assert ".auto-banner,.chip-btn.auto-on,.auto-indicator{background:transparent}" in tail
    assert "renderAutoCard" in js and "자동 승인됨" in js and "번째" in js


def test_code_shaped_values_are_not_masked_but_real_secrets_still_are():
    from ohbuba.safety.secrets import redact

    for line in ("        key = str(folder)", "    token = secrets.token_urlsafe(16)", "key = sorted_by(x)", "self.token = token",
                 "secret = os.environ['X']", "api_key = get_key()"):
        assert redact(line) == line, line  # 코드 줄은 모델이 읽은 그대로여야 고칠 수 있다
    for line in ("API_KEY=sk-abc123def456", "password=Hunter2abc", "token: ghp_abcdefghijklmnop1234", "password = input_value"):
        assert "[비밀]" in redact(line), line  # 실제 값처럼 보이는 것은 그대로 가린다


def test_unverified_notes_name_what_the_code_could_not_check(tmp_path):
    from types import SimpleNamespace

    from ohbuba.checks.runtime import unverified_notes

    (tmp_path / "ui.py").write_text("import tkinter as tk\nroot = tk.Tk()\n", encoding="utf-8")
    (tmp_path / "plain.py").write_text("print('hi')\n", encoding="utf-8")
    session = SimpleNamespace(workspace=SimpleNamespace(worktree=None, original_root=tmp_path, primary=tmp_path))
    files = ({"path": "ui.py", "kind": "text"}, {"path": "Setup.exe", "kind": "binary"})
    notes = unverified_notes(session, files, system="Darwin", tk_version=8.5)
    assert any("Windows용 파일(Setup.exe)" in n for n in notes)
    assert any("창(화면)" in n and "Tk(8.5)" in n for n in notes)
    assert unverified_notes(session, files, system="Windows")[0].startswith("창(화면)")  # Windows에서는 exe 안내가 없다
    assert unverified_notes(session, ({"path": "plain.py", "kind": "text"},), system="Darwin") == ()


def test_model_call_timeout_keeps_room_so_the_limit_review_can_run(tmp_path):
    from ohbuba.kernel.loop import Kernel

    class Limits:
        def limit(self, run, kind):
            return 900.0

        def in_turn_cutoff_sec(self, run):
            return 5400.0

    k = Kernel.__new__(Kernel)
    k._limits = Limits()
    k._elapsed = lambda run: 895.0
    assert k._call_timeout(None) == 120.0  # 한도까지 5초 남아도 호출을 5초에 끊지 않는다
    k._elapsed = lambda run: 5390.0
    assert k._call_timeout(None) == 10.0  # 절대 상한은 넘지 않는다


def test_settings_screen_shows_only_the_essential_settings():
    import pathlib

    js = pathlib.Path("src/ohbuba/gateway/web/static/app.js").read_text(encoding="utf-8")
    block = js[js.index("var ESSENTIAL_KEYS"):js.index("var HIDDEN_KEYS")]
    keys = [k.strip('" ') for k in block.replace("\n", " ").split("{", 1)[1].split("}", 1)[0].split(",") if ":" in k for k in [k.split(":")[0]]]
    assert len(keys) == 8  # 2F-50 PR-3: 첫 화면은 8개
    assert "limits.grace.level_interactive" in keys and "budget.daily_usd" in keys
    assert "ESSENTIAL_KEYS[k]" in js


def test_exe_is_a_byproduct_only_when_it_was_compiled_from_a_source_next_to_it():
    from ohbuba.checks.runtime import _compiled_from_source

    changed = ("scores.c", "scores.exe", "dist/NeatFolder-Setup.exe", "app.py")
    assert _compiled_from_source("scores.exe", changed)  # gcc가 만든 실행 파일(Windows)은 부산물
    assert not _compiled_from_source("dist/NeatFolder-Setup.exe", changed)  # 설치 파일은 받을 수 있는 결과 파일
    assert not _compiled_from_source("app.py", changed)

def test_leaving_the_guide_for_the_telegram_screen_moves_the_saved_step_on():
    """안내 2/3에서 [Telegram 연결 화면 열기]를 누르면 저장된 단계를 3으로 넘겨, 토큰 저장 뒤 화면을 다시 불러와도 2/3이 다시 뜨지 않는다."""
    js = pathlib.Path("src/ohbuba/gateway/web/static/app.js").read_text(encoding="utf-8")
    body = js[js.index("function guideTelegram()"):js.index("function guidePickMode")]
    assert 'guideStore("open:3")' in body and "guide\").hidden = true" in body
