"""evals/phase1/judge.py code_blocks: 답 속 파이썬 코드 블록 찾기(A3 판정). 여는 펜스의 정보 줄을 읽고, 파이썬이 아닌 블록은 돌리지 않는다."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals" / "phase1"))

import judge as j  # noqa: E402

F = "```"


def fenced(info, body):
    return f"{F}{info}\n{body}\n{F}"


@pytest.mark.parametrize("info", ["", "python", "py", "Python", "python3", "9:10:async_sample.py", "src/a.py", "python title=x"])
def test_python_blocks_are_found(info):
    assert j.code_blocks("설명\n\n" + fenced(info, "print(1)") + "\n\n끝") == ["print(1)\n"]


@pytest.mark.parametrize("info", ["bash", "sh", "json", "diff", "text", "yaml", "javascript", "1:2:run.sh", "src/a.js"])
def test_other_languages_are_not_python_blocks(info):
    assert j.code_blocks(fenced(info, "echo 안녕")) == []


def test_a_file_reference_block_does_not_shift_the_pairing_of_the_next_blocks():
    """옛 정규식은 `9:10:파일.py` 정보 줄을 못 읽어 펜스를 어긋나게 짝지었고, 설명 글을 코드로 돌렸다."""
    text = ("먼저 현재 코드입니다.\n" + fenced("9:10:async_sample.py", "async def f():\n    return 1") +
            "\n\n설명 「인용: The order of result values | 출처: https://x.invalid」 입니다.\n\n" +
            fenced("python", "import asyncio\nprint(2)") + "\n\n마지막 설명\n")
    blocks = j.code_blocks(text)
    assert blocks == ["async def f():\n    return 1\n", "import asyncio\nprint(2)\n"]
    assert not any("「" in b for b in blocks)  # 설명 글이 코드로 들어오지 않는다


def test_prose_between_blocks_is_never_a_block():
    text = fenced("python", "a = 1") + "\n\n문장 하나\n\n" + fenced("bash", "ls") + "\n\n문장 둘\n\n" + fenced("python", "b = 2")
    assert j.code_blocks(text) == ["a = 1\n", "b = 2\n"]


def test_an_unclosed_block_and_empty_text_give_nothing():
    assert j.code_blocks(f"{F}python\nprint(1)\n") == []
    assert j.code_blocks("") == []
    assert j.code_blocks("코드 없음") == []


def test_blocks_keep_their_indentation_and_blank_lines():
    assert j.code_blocks(fenced("python", "def f():\n\n    return 1")) == ["def f():\n\n    return 1\n"]


def test_a_real_syntax_error_still_fails_when_the_block_is_run(tmp_path):
    """판정이 코드를 제대로 고르기만 하고, 틀린 코드를 통과시키지는 않는다."""
    good, bad = j.code_blocks(fenced("python", "print(1)") + "\n" + fenced("python", "def (:\n"))
    (tmp_path / "good.py").write_text(good, encoding="utf-8")
    (tmp_path / "bad.py").write_text(bad, encoding="utf-8")
    run = lambda name: subprocess.run([sys.executable, name], cwd=tmp_path, capture_output=True, text=True).returncode  # noqa: E731
    assert run("good.py") == 0 and run("bad.py") != 0


def test_a_fence_line_with_an_info_string_inside_a_block_does_not_close_it():
    text = f"{F}python\nprint('a')\n{F}bash\nprint('b')\n{F}\n"
    assert j.code_blocks(text) == ["print('a')\n" + F + "bash\nprint('b')\n"]
