"""S9: 실행기. 시간 초과는 자식까지 끝낸다, 큰 출력은 64KB로 자르고 표시, 토큰 가림, env에 없는 비밀은 넘기지 않음,
동시에 하나씩, 인자는 명령으로 해석되지 않고 값 그대로, -로 시작하는 값은 allow_leading_dash 없으면 거부."""

from __future__ import annotations

import threading
import time

import pytest
from tools2e_helpers import install, spec, store_now  # noqa: I001

from ohbuba.errors import ToolError
from ohbuba.skills import executor


def _run(tmp_path, data, args, **kw):
    install(data)
    store = store_now()
    meta = store.read_meta(data["name"])
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return meta, executor.run(meta, args, tool_dir=store.active_dir(data["name"]), cwd=ws, tmp_dir=ws / ".ohbuba" / "tmp", **kw)


def test_s9_timeout_kills_the_whole_process_tree(tmp_path):
    marker = tmp_path / "ws" / "child-alive.txt"
    data = spec("slow-one", script="slow.py", params={"marker": {"type": "string", "description": "표시 파일"}},
                timeout_sec=1)
    _, out = _run(tmp_path, data, {"marker": str(marker)})
    assert out.timed_out and out.exit_code is None and out.status == "시간 초과"
    assert out.seconds < 8
    time.sleep(3.5)  # 자식이 살아 있었다면 이때 표시 파일을 남긴다
    assert not marker.exists()


def test_s9_big_output_is_cut_and_marked(tmp_path):
    _, out = _run(tmp_path, spec("big-one", script="big.py", params={}), {}, output_max_kb=64)
    assert out.truncated and len(out.output.encode()) <= 64 * 1024
    assert "출력이 한도를 넘어 잘림" in out.for_model("big-one")


def test_s9_tokens_in_output_are_masked_and_secret_env_is_not_passed(tmp_path):
    _, out = _run(tmp_path, spec("token-one", script="token.py", params={}), {})
    assert "ghp_" not in out.output and "AAAA" not in out.output and "[비밀" in out.output
    _, out = _run(tmp_path, spec("echo-one"), {"text": "hi"})
    assert "SECRET=<없음>" in out.output  # FAKE_SECRET_TOKEN은 env 목록에 없어 넘기지 않는다


@pytest.mark.parametrize("value", ["; echo X", "$(echo X)", "`echo X`", "a && rm -rf b", "| cat", "{tool_dir}"])
def test_s9_arguments_reach_the_program_as_plain_values(tmp_path, value):
    _, out = _run(tmp_path, spec("echo-one"), {"text": value})
    assert out.exit_code == 0
    assert f"ARGV=[{value!r}]" in out.output  # 쉘이 해석하지 않고 값 하나로 그대로 왔다
    assert "\nX\n" not in "\n" + out.output


def test_s9_leading_dash_is_refused_unless_allowed(tmp_path):
    with pytest.raises(ToolError) as exc:
        _run(tmp_path, spec("echo-one"), {"text": "-rf"})
    assert "-로 시작" in exc.value.what
    _, out = _run(tmp_path, spec("echo-two", allow_leading_dash=True), {"text": "-n"})
    assert "ARGV=['-n']" in out.output


def test_s9_newline_and_nul_are_refused(tmp_path):
    for bad in ("a\nb", "a\x00b"):
        with pytest.raises(ToolError):
            _run(tmp_path, spec("echo-one"), {"text": bad})


def test_s9_two_calls_run_one_at_a_time(tmp_path):
    log = tmp_path / "ws" / "stamps.txt"
    data = spec("stamp-one", script="stamp.py", params={"log": {"type": "string", "description": "기록 파일"}})
    install(data)
    store = store_now()
    meta = store.read_meta("stamp-one")
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)

    def one():
        executor.run(meta, {"log": str(log)}, tool_dir=store.active_dir("stamp-one"), cwd=ws, tmp_dir=ws / ".ohbuba" / "tmp")

    threads = [threading.Thread(target=one) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    lines = [ln.split()[0] for ln in log.read_text(encoding="utf-8").splitlines()]
    assert lines == ["start", "end", "start", "end"]  # 겹치지 않았다


def test_s9_runs_in_the_workspace_with_python_resolved_to_this_interpreter(tmp_path):
    target = "made.txt"
    data = spec("write-one", script="write.py", risk="medium",
                params={"out": {"type": "string", "kind": "path", "access": "write", "description": "쓸 파일"}})
    _, out = _run(tmp_path, data, {"out": target})
    assert out.exit_code == 0 and (tmp_path / "ws" / target).read_text(encoding="utf-8") == "written\n"
