"""H1(2F-6a): 사용자가 터미널에서 직접 실행하는 `ohbuba update`.

가짜 저장소 응답(fetch_latest)과 가짜 설치 함수(installer)만 쓴다. 실제 네트워크 접속과 실제 pip 설치는 하지 않는다."""

from __future__ import annotations

import io
import sys
import time

import pytest

from ohbuba import update as upd
from ohbuba.cli import build_parser, main


class FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class Rig:
    def __init__(self, answer: str = "y\n", *, tty: bool = True, latest: str | Exception = "0.2.0", kind: str = "pip",
                 install_result: tuple[int, str] = (0, ""), versions: tuple[str, ...] = ("0.1.0",), service: bool = False):
        self.out = io.StringIO()
        self.inp = FakeTTY(answer) if tty else io.StringIO(answer)
        self.latest, self.kind, self.install_result = latest, kind, install_result
        self.versions = list(versions)
        self.service = service
        self.installs: list[tuple[str, str, str]] = []
        self.fetches = 0

    def fetch(self) -> str:
        self.fetches += 1
        if isinstance(self.latest, Exception):
            raise self.latest
        return self.latest

    def install(self, package: str, version: str, kind: str) -> tuple[int, str]:
        self.installs.append((package, version, kind))
        return self.install_result

    def current(self) -> str:
        return self.versions.pop(0) if len(self.versions) > 1 else self.versions[0]

    def run(self) -> int:
        return upd.run_update(self.out, self.inp, fetch_latest=self.fetch, installer=self.install,
                              current_version=self.current, install_kind=lambda: self.kind,
                              service_installed=lambda: self.service)

    @property
    def text(self) -> str:
        return self.out.getvalue()


def test_h1_1_ga_yes_installs_once_with_fixed_name_and_new_version_then_says_restart():
    r = Rig("y\n")
    assert r.run() == 0
    assert r.installs == [("ohbuba", "0.2.0", "pip")]
    assert "현재 0.1.0 → 새 0.2.0을 설치합니다. 계속할까요? [y/N]" in r.text
    assert "다시 시작" in r.text


def test_h1_1_ga_macos_service_gets_its_restart_hint():
    r = Rig("y\n", service=True)
    r.run()
    assert "ohbuba service restart" in r.text


def test_h1_1_na_no_or_empty_answer_installs_nothing():
    for answer in ("n\n", "\n", ""):
        r = Rig(answer)
        r.run()
        assert r.installs == []


def test_h1_1_da_not_a_tty_does_nothing_and_does_not_touch_the_network():
    r = Rig("y\n", tty=False)
    assert r.run() != 0
    assert r.installs == [] and r.fetches == 0
    assert "터미널에서 직접" in r.text


def test_h1_1_ra_dev_install_says_use_git():
    r = Rig("y\n", kind="dev")
    r.run()
    assert r.installs == [] and "git" in r.text


def test_h1_1_ma_already_latest():
    for latest in ("0.1.0", "0.0.9"):
        r = Rig("y\n", latest=latest)
        assert r.run() == 0
        assert r.installs == [] and "최신" in r.text


def test_h1_pypi_version_lower_than_installed_is_never_offered_as_an_update():
    """PyPI의 `ohbuba`는 이름만 잡아 둔 0.0.1이다. 설치된 것보다 낮거나 같은 버전은 새 버전이 아니며, 묻지도 설치하지도 않는다."""
    for latest in ("0.0.1", "0.1", "0.1.0rc1", "0.1.0.dev3", "0.1.0a1"):
        r = Rig("y\n", latest=latest, versions=("0.1.0",))
        assert r.run() == 0, latest
        assert r.installs == [] and "[y/N]" not in r.text and "새 " not in r.text, latest
        assert "최신" in r.text, latest


def test_h1_higher_release_is_still_offered():
    for latest in ("0.1.1", "0.2.0rc1", "1.0"):
        r = Rig("n\n", latest=latest, versions=("0.1.0",))
        r.run()
        assert f"새 {latest}을 설치합니다" in r.text, latest


def test_h1_install_that_hangs_is_stopped_within_the_limit(monkeypatch, tmp_path):
    """pip가 멈추면 시간 제한 뒤 자손까지 끝내고 돌아온다(예전에는 with Popen이 끝없이 기다렸다). 실제 pip는 돌리지 않는다."""
    script = tmp_path / "hang.py"
    script.write_text("import subprocess, sys, time\n"
                      "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])\n"
                      "time.sleep(20)\n", encoding="utf-8")
    monkeypatch.setattr(upd, "install_command", lambda kind, version: [sys.executable, str(script)])
    monkeypatch.setattr(upd, "INSTALL_TIMEOUT_SEC", 1)
    started = time.monotonic()
    code, detail = upd.pip_install("ohbuba", "0.2.0", "pip")
    assert time.monotonic() - started < 5
    assert code != 0 and "1초 안에 끝나지 않아" in detail


def test_h1_install_output_is_read_as_utf8(monkeypatch):
    """설치 명령의 오류 출력은 이 컴퓨터의 기본 인코딩과 상관없이 UTF-8로 읽는다(가짜 명령, 실제 pip 아님)."""
    code_text = "import sys; sys.stderr.buffer.write('오류 한글'.encode('utf-8')); sys.exit(3)"
    monkeypatch.setattr(upd, "install_command", lambda kind, version: [sys.executable, "-c", code_text])
    assert upd.pip_install("ohbuba", "0.2.0", "pip") == (3, "오류 한글")


def test_h1_1_ba_install_failure_shows_one_line_and_current_version():
    r = Rig("y\n", install_result=(1, "ERROR: boom token=abc123secretvalue\nmore lines\n"), versions=("0.1.0", "0.1.0"))
    assert r.run() != 0
    assert r.text.count("설치 실패: ERROR: boom") == 1 and "more lines" not in r.text  # 오류는 한 줄
    assert "현재 버전: 0.1.0" in r.text
    assert "abc123secretvalue" not in r.text


def test_h1_network_failure_installs_nothing():
    r = Rig("y\n", latest=OSError("no network"))
    assert r.run() != 0
    assert r.installs == [] and "설치하지 않았습니다" in r.text


def test_h1_strange_version_from_the_repository_is_refused():
    r = Rig("y\n", latest="1.0 --index-url http://evil")
    r.run()
    assert r.installs == []


def test_h1_install_kind_and_commands(monkeypatch):
    monkeypatch.setenv("OHBUBA_DEV", "1")
    assert upd.detect_install_kind() == "dev"
    monkeypatch.delenv("OHBUBA_DEV")
    monkeypatch.setattr(upd, "_editable", lambda: False)
    monkeypatch.setattr(sys, "prefix", "/home/u/.local/share/pipx/venvs/ohbuba")
    assert upd.detect_install_kind() == "pipx"
    monkeypatch.setattr(sys, "prefix", "/home/u/venv")
    assert upd.detect_install_kind() == "pip"
    assert upd.install_command("pip", "0.2.0") == [sys.executable, "-m", "pip", "install", "--upgrade", "ohbuba==0.2.0"]
    assert upd.install_command("pipx", "0.2.0")[:3] == ["pipx", "upgrade", "ohbuba"]


def test_h1_no_skip_confirmation_or_package_options():
    for extra in (["--yes"], ["-y"], ["--package", "x"], ["--index-url", "http://x"]):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["update", *extra])


def test_h1_2_cli_without_a_tty_installs_nothing(monkeypatch):
    def forbidden(*a, **kw):
        raise AssertionError("비대화형에서 접속이나 설치를 하면 안 됨")

    monkeypatch.setattr(upd, "fetch_latest_version", forbidden)
    monkeypatch.setattr(upd, "pip_install", forbidden)
    out = io.StringIO()
    code = main(["update"], stdin=io.StringIO("y\n"), stdout=out, stderr=out)  # 모델의 셸·예약·웹·Telegram처럼 TTY가 아님
    assert code != 0 and "터미널에서 직접" in out.getvalue()


def test_h1_2_not_exposed_as_channel_command_model_tool_or_spoken_command():
    from ohbuba import command_registry
    from ohbuba.channel_commands import channel_commands
    from ohbuba.safety.scope import shell_protected
    from ohbuba.tools.registry import default_registry

    class Q:
        running = None

    class G:
        queue = Q()
        session_id = "s"

    names = [c.name for c in channel_commands(G(), object())]
    assert not any("update" in n or "업데이트" in n for n in names)
    assert not {"update", "ohbuba_update", "self_update", "업데이트"} & set(default_registry().names)
    assert not any("update" in c.slash or "업데이트" in c.name for c in command_registry.COMMANDS)
    assert shell_protected("ohbuba update", shell="bash", ohbuba_home="/tmp/h/.ohbuba", home="/tmp/h")  # 셸에서는 보호 항목
