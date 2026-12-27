"""2F-54 PR 8b: 상한 2에서 첨부 처리기(Intake)는 첨부를 저장할 때 도는 대화의 세션 번호를 쓴다. 가짜 모델·임시 HOME만 쓴다."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from ohbuba.attachments.intake import Intake
from ohbuba.attachments.names import uploads_root
from ohbuba.errors import ToolError
from ohbuba.kernel.context import bind_conversation
from test_attachments import DEFAULTS, Notes, drop
from test_conv_cross_safety import build, text_response, two


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "home" / ".ohbuba"))


def attach(tmp_path, name):
    return SimpleNamespace(text="읽어 줘", attachments=(drop(tmp_path, name, b"hello"),), channel="web")


def folders():
    root = uploads_root()
    return sorted(p.name for p in root.iterdir()) if root.exists() else []


def test_intake_saves_each_conversations_attachment_under_its_own_session_number(tmp_path):
    env = build(tmp_path)
    ctx_a, ctx_b, a_hold, _ = two(env, "[A] 대기", "[B] 대기", a_steps=[text_response("A 끝")], b_steps=[text_response("B 끝")])
    k = env.k
    intake = Intake(DEFAULTS, lambda: k._session.session_id, Notes())
    sid_a, sid_b = ctx_a.session.session_id, ctx_b.session.session_id
    assert sid_a != sid_b
    out = {}

    # 올라온 파일은 스레드를 띄우기 전에 만든다. drop()은 개수로 이름을 정해, 동시에 부르면 같은 파일을 쓸 수 있다
    tasks = {"a": attach(tmp_path, "a.txt"), "b": attach(tmp_path, "b.txt")}

    def run(ctx, key):
        with bind_conversation(env.gw, k, ctx):
            out[key] = intake.prepare(tasks[key])[0]

    threads = [threading.Thread(target=run, args=(ctx_a, "a")), threading.Thread(target=run, args=(ctx_b, "b"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert folders() == sorted([sid_a, sid_b])  # 둘째 대화의 첨부가 첫 세션 폴더로 가지 않는다
    assert [p.name for p in (uploads_root() / sid_a).iterdir() if not p.name.endswith(".extracted.txt")][0].endswith("a.txt")
    assert [p.name for p in (uploads_root() / sid_b).iterdir() if not p.name.endswith(".extracted.txt")][0].endswith("b.txt")
    a_hold.set()
    for t in env.threads:
        t.join(20)


def test_a_fixed_string_session_number_still_works(tmp_path):
    Intake(DEFAULTS, "s1", Notes()).prepare(attach(tmp_path, "x.txt"))
    assert folders() == ["s1"]


def test_a_conversations_files_tool_cannot_read_the_other_sessions_upload_folder(tmp_path):
    """동시 대화 마무리 1단계: 읽기 도구는 지금 대화의 세션 폴더 첨부만 읽는다(이전에는 보관 폴더 전체를 읽었다)."""
    Intake(DEFAULTS, "sid-B", Notes()).prepare(attach(tmp_path, "b.txt"))
    stored = next((uploads_root() / "sid-B").glob("*b.txt"))
    env = build(tmp_path)
    ws = env.k._session.workspace
    with pytest.raises(ToolError):
        ws.resolve(str(stored), allow_uploads=True, uploads_session=env.k._session.session_id)
    assert ws.resolve(str(stored), allow_uploads=True, uploads_session="sid-B") == stored.resolve()


def test_run_web_hands_intake_a_function_not_the_first_sessions_number():
    import inspect

    from ohbuba.gateway.web import run

    src = inspect.getsource(run)
    line = next(x for x in src.splitlines() if "Intake(" in x and "import" not in x)
    assert "lambda" in line and "kernel._session.session_id" in line and "Intake(config.raw, session.session_id" not in line
