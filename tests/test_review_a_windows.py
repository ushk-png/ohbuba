"""점검 A 중간(4) Windows·시험 빈틈: 어느 OS에서나 도는 Windows 모양 판정과 Windows에서만 도는 실제 확인."""

from __future__ import annotations

import json
import sys

import pytest

from ohbuba.tools.base import ToolEnv, ToolLimits, ToolRegistry
from ohbuba.tools.shell_run import ShellRun
from ohbuba.tools.workspace import Workspace


def shell(root, **args):
    env = ToolEnv(Workspace([root]), ToolLimits())
    return ToolRegistry([ShellRun()]).execute("shell_run", json.dumps(args), env)


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell 출력 인코딩은 Windows에서만 확인한다")
def test_powershell_output_keeps_korean(tmp_path):
    """PowerShell이 콘솔 코드 페이지로 내보낸 한글을 UTF-8로 풀면 깨진다(점검 A 중간 #12)."""
    (tmp_path / "한글파일.txt").write_text("x", encoding="utf-8")
    r = shell(tmp_path, command="Write-Output '한글 확인'; (Get-ChildItem).Name")
    assert r.ok, r.text
    assert "한글 확인" in r.text and "한글파일.txt" in r.text


# ------------------------------------------------------------------ #19 시험이 한 번도 부르지 않던 흐름
def test_context_overflow_drops_earlier_turns_and_still_answers(tmp_path):
    """문맥 초과면 시스템 지시와 이번 턴만 남겨 한 번 더 묻는다(kernel._compact_request)."""
    from fakes import make_rig
    from ohbuba.models.fake import text_response
    from ohbuba.models.recovery import CONTEXT, ProviderError

    def overflow(_req):
        raise ProviderError("문맥 초과", "이유", "다음", kind=CONTEXT)

    (tmp_path / "ws").mkdir()
    rig = make_rig(tmp_path, [text_response("첫 답"), overflow, text_response("둘째 답")], workspace_root=tmp_path / "ws")
    rig.kernel.handle("첫 질문")
    rig.kernel.handle("둘째 질문")
    assert rig.sink.responses[-1].outcome == "answer" and "둘째 답" in rig.sink.responses[-1].text
    before, after = rig.model.requests[-2], rig.model.requests[-1]
    assert "첫 질문" in json.dumps(before.messages, ensure_ascii=False)
    sent = json.dumps(after.messages, ensure_ascii=False)
    assert "첫 질문" not in sent and "둘째 질문" in sent
    assert after.messages[0]["role"] == "system"


def test_compact_request_keeps_nothing_new_when_it_cannot_shrink():
    from ohbuba.kernel.loop import Kernel
    from ohbuba.models.base import ModelRequest

    only_turn = ModelRequest(messages=[{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
                             tools=[], conv_id="c", model="m")
    assert Kernel._compact_request(only_turn) is None  # 줄일 것이 없으면 다시 묻지 않는다
    no_user = ModelRequest(messages=[{"role": "system", "content": "s"}], tools=[], conv_id="c", model="m")
    assert Kernel._compact_request(no_user) is None


def test_compact_request_starts_the_turn_at_the_users_own_message():
    """재촉·꼬리 상태처럼 코드가 사용자 역할로 붙인 글은 턴의 시작으로 보지 않는다."""
    from ohbuba.context import TAIL_HEADER
    from ohbuba.kernel.loop import NUDGE_TEXT, Kernel
    from ohbuba.models.base import ModelRequest

    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "지난 질문"},
            {"role": "assistant", "content": "지난 답"}, {"role": "user", "content": "이번 질문"},
            {"role": "assistant", "content": "하겠습니다"}, {"role": "user", "content": NUDGE_TEXT},
            {"role": "user", "content": TAIL_HEADER + "\n현재 프로필: coder"}]
    out = Kernel._compact_request(ModelRequest(messages=msgs, tools=[], conv_id="c", model="m"))
    assert out is not None
    assert [m["content"] for m in out.messages][:2] == ["s", "이번 질문"] and len(out.messages) == 5


# ------------------------------------------------------------------ #13 Windows 드라이브 루트
@pytest.mark.parametrize("word", ["D:\\", "D:/", "D:\\data", "D:/data", "d:/Data/"])
def test_drive_root_and_one_level_below_are_too_broad(word):
    """`D:\\`라고 쓰면 그 드라이브 전체가 "사용자가 말한 경로"가 되지 않는다(`/mnt`와 같은 규칙, 어느 OS에서나)."""
    from ohbuba.safety.origin import _resolve, path_basis

    assert _resolve(word, "/tmp/ws") is None
    assert path_basis("D:/data/x.txt", f"{word} 정리해 줘", "/tmp/ws") is None


def test_deeper_windows_path_is_still_a_basis():
    from ohbuba.safety.origin import path_basis

    assert path_basis("D:/data/proj/x.txt", "D:\\data\\proj 정리해 줘", "/tmp/ws") == "D:\\data\\proj"


# ------------------------------------------------------------------ #11 encoding 없는 하위 프로세스 출력
BAD_BYTES = "import sys; sys.stdout.buffer.write(b'\\xff\\xfe ok')"


def test_port_and_service_helpers_survive_undecodable_output():
    """lsof·launchctl 출력에 풀 수 없는 바이트가 섞여도 예외로 끝나지 않는다."""
    from ohbuba import portinfo, service

    assert portinfo._run([sys.executable, "-c", BAD_BYTES]).endswith(" ok")
    code, text = service._run([sys.executable, "-c", BAD_BYTES])
    assert code == 0 and text.endswith("ok")


# ------------------------------------------------------------------ #19 Telegram 연결 점검의 쉬운 말
@pytest.mark.parametrize("code,word", [(401, "토큰이 올바르지"), (404, "토큰이 올바르지"), (409, "다른 곳에서"),
                                       (0, "네트워크"), (500, "오류 500")])
def test_telegram_errors_are_explained_without_the_token(code, word):
    from ohbuba.gateway.telegram.api import TelegramError
    from ohbuba.telegram_runtime import explain

    text = explain(TelegramError(code, "bot123456:SECRETTOKEN 거부"))
    assert word in text and "SECRETTOKEN" not in text


def test_telegram_probe_reports_each_outcome():
    from ohbuba.gateway.telegram.api import TelegramError
    from ohbuba.telegram_runtime import TelegramRuntime

    class Api:
        def __init__(self, result):
            self.result = result

        def call(self, method, *a, **k):
            assert method == "getMe"
            if isinstance(self.result, Exception):
                raise self.result
            return self.result

    def probe(result):
        return TelegramRuntime(None, api_factory=lambda _token: Api(result))._probe("t")

    assert probe({"id": 1}) is None
    assert "토큰이 올바르지" in probe(TelegramError(401))
    assert probe(OSError("연결 끊김")) == "Telegram에 연결하지 못했습니다."


# ------------------------------------------------------------------ #19 /도구 가져오기 (ToolStore.import_path)
def _tool_store():
    from tools_2e.tools2e_helpers import store_now, tools_config

    return store_now(tools_config())


def _tool_folder(root, name="echo-tool"):
    from tools_2e.tools2e_helpers import spec, tool_files

    root.mkdir(parents=True, exist_ok=True)
    for rel, text in tool_files(spec(name)).items():
        (root / rel).write_text(text, encoding="utf-8")
    return root


def test_import_path_makes_a_draft_from_a_local_folder(tmp_path):
    store = _tool_store()
    folder = _tool_folder(tmp_path / "가져올 도구")
    draft = store.import_path(str(folder))
    assert draft.meta.get("name") == "echo-tool" and draft.meta.get("mode") == "new"
    # 상대 경로와 tool.yaml 자체를 가리켜도 같은 폴더를 가져온다
    again = store.import_path("가져올 도구/tool.yaml", cwd=tmp_path)
    assert again.meta.get("name") == "echo-tool"


@pytest.mark.parametrize("raw", ["https://example.com/tool.zip", "file:///tmp/tool"])
def test_import_path_refuses_addresses(raw):
    from ohbuba.errors import ToolError

    with pytest.raises(ToolError, match="주소"):
        _tool_store().import_path(raw)


def test_import_path_refuses_a_folder_without_tool_yaml(tmp_path):
    from ohbuba.errors import ToolError

    (tmp_path / "빈").mkdir()
    with pytest.raises(ToolError, match="tool.yaml"):
        _tool_store().import_path(str(tmp_path / "빈"))


def test_import_path_refuses_a_folder_with_a_link(tmp_path):
    from ohbuba.errors import ToolError

    folder = _tool_folder(tmp_path / "링크")
    try:
        (folder / "밖.md").symlink_to(tmp_path / "없는파일.md")
    except OSError:
        pytest.skip("이 컴퓨터에서는 링크를 만들 수 없다(Windows 권한)")
    with pytest.raises(ToolError, match="링크"):
        _tool_store().import_path(str(folder))


def test_import_path_refuses_files_a_tool_cannot_hold(tmp_path):
    from ohbuba.errors import ToolError

    folder = _tool_folder(tmp_path / "그림")
    (folder / "그림.png").write_bytes(b"\x89PNG")
    with pytest.raises(ToolError, match="넣을 수 없는 파일"):
        _tool_store().import_path(str(folder))


# ------------------------------------------------------------------ #19 웹 설정 화면의 도구 목록(tools_api)
def test_web_tools_api_lists_locally_and_keeps_changes_to_this_computer(tmp_path):
    from types import SimpleNamespace

    from ohbuba.gateway.web.run import tools_api
    from tools_2e.tools2e_helpers import install, spec, tools_config

    config = tools_config()
    install(spec("echo-tool"), config=config)
    store = _tool_store()
    kernel = SimpleNamespace(user_tools=lambda: SimpleNamespace(store=store))

    code, body = tools_api(kernel, "list", {}, True)
    assert code == 200 and [t["name"] for t in body["tools"]] == ["echo-tool"] and body["tools"][0]["description"]
    code, body = tools_api(kernel, "list", {}, False)  # 원격은 켜진 도구 이름과 상태만
    assert code == 200 and body["drafts"] == [] and set(body["tools"][0]) == {"name", "state"}

    assert tools_api(kernel, "on", {"name": "echo-tool"}, False)[0] == 403
    assert tools_api(kernel, "off", {"name": "echo-tool"}, True) == (200, {"line": "/도구 끄기 echo-tool"})
    assert tools_api(kernel, "rollback", {"name": "echo-tool", "version": 2}, True) == (200, {"line": "/도구 되돌리기 echo-tool 2"})
    assert tools_api(kernel, "view", {"name": "없는도구"}, True)[0] == 404
    assert tools_api(kernel, "delete", {"name": "echo-tool; rm"}, True)[0] == 400  # 빈칸 든 이름은 명령 줄로 만들지 않는다
    assert tools_api(kernel, "모르는일", {"name": "echo-tool"}, True)[0] == 400


# ------------------------------------------------------------------ #11 검사 자식 프로세스의 출력 인코딩
def test_check_runner_reads_korean_output_whatever_the_child_encoding(tmp_path, monkeypatch):
    """한국어 Windows의 자식 파이썬은 cp949로 출력한다. 검사 실행기는 UTF-8로 풀므로 자식 출력도 UTF-8로 맞춘다."""
    from ohbuba.checks.runner import run_command, run_module_full

    monkeypatch.setenv("PYTHONIOENCODING", "cp949")
    ok, summary = run_command([sys.executable, "-c", "print('검사 끝')"], tmp_path, 30, name="한글 출력")
    assert ok and "검사 끝" in summary
    (tmp_path / "hangul_print.py").write_text("print('모듈 끝')\n", encoding="utf-8")
    code, text = run_module_full("hangul_print", [], tmp_path, 30)
    assert code == 0 and "모듈 끝" in text


# ------------------------------------------------------------------ Windows 모양의 "프로그램 직접 실행" 판정
@pytest.mark.parametrize("command,ran", [
    (r"C:\Python313\python.exe calc.py", True),
    (r"C:\Python313\python.exe calc.py && C:\Python313\python.exe calc.py | sort", True),
    ("python.exe calc.py", True),
    ("py calc.py", True),
    ("py -c \"print(1)\"", True),
    (r".\scores.exe", True),
    ("./scores", True),
    ("py -m pytest", False),
    (r"C:\Python313\python.exe -m pytest -q", False),
    (r"C:\tools\pytest.exe", False),
    ("gcc -o scores scores.c", False),
    ("pyright calc.py", False),
])
def test_windows_program_runs_are_recognised(command, ran):
    """Windows에서 `C:\\...\\python.exe 파일.py`로 실행해도 "직접 실행해 확인함"으로 센다."""
    from ohbuba.safety.cardfacts import runs_program

    assert runs_program(command) is ran
