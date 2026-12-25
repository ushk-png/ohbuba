"""작업 줄 문구: 끝난 작업의 "…하는 중" 줄이 "읽는 함" 같은 어색한 글자가 되지 않고 자연스러운 끝난 문구가 된다.

진행 중 문구는 서버(kernel/loop.py의 _tool_step, safety/cardfacts.py의 step_phrase)가 만들고, 끝난 문구는 화면의
steplabel.js가 만든다. 화면 계산은 node로 돌린다(node가 없으면 건너뛴다)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ohbuba.kernel.loop import _tool_step
from ohbuba.safety import cardfacts

LOGIC = Path(__file__).resolve().parents[1] / "src" / "ohbuba" / "gateway" / "web" / "static" / "steplabel.js"

# (진행 중 문구를 만드는 도구와 인자, 기대하는 진행 중 문구, 기대하는 끝난 문구)
KINDS = [
    ("files_read", {"path": "/w/a.py"}, "파일 읽는 중: a.py", "파일 읽음: a.py"),
    ("files_read", {}, "파일 읽는 중", "파일 읽음"),
    ("files_edit", {"path": "b.txt"}, "파일 고치는 중: b.txt", "파일 고침: b.txt"),
    ("files_delete", {"path": "c.txt"}, "⚠ 파일 지우는 중: c.txt", "⚠ 파일 지움: c.txt"),
    ("files_search", {}, "파일 찾는 중", "파일 찾음"),
    ("shell_run", {"command": "rm -rf build"}, "⚠ 삭제 명령 실행 중", "⚠ 삭제 명령 실행함"),
    ("shell_run", {"command": "pip install requests"}, "프로그램 설치 중", "프로그램 설치함"),
    ("shell_run", {"command": "pytest -q"}, "테스트 실행 중", "테스트 실행함"),
    ("shell_run", {"command": "ls"}, "폴더 내용 확인 중", "폴더 내용 확인함"),
    ("shell_run", {"command": "grep foo a.py"}, "글 찾기 중", "글 찾음"),
    ("shell_run", {"command": "mkdir x"}, "폴더 만들기 중", "폴더 만듦"),
    ("shell_run", {"command": "mv a b"}, "파일 옮기기 중", "파일 옮김"),
    ("shell_run", {"command": "wc -l a"}, "글자·줄 수 세기 중", "글자·줄 수 셈"),
    ("shell_run", {"command": "git status"}, "git 상태 확인 중", "git 상태 확인함"),
    ("shell_run", {"command": "python3 main.py"}, "파이썬 프로그램 실행: main.py 중", "파이썬 프로그램 실행함: main.py"),
    ("shell_run", {"command": "make"}, "명령 실행 중: make", "명령 실행함: make"),
    ("web_fetch", {"url": "https://example.com/a?x=1"}, "웹 페이지 여는 중: example.com", "웹 페이지 엶: example.com"),
    ("web_fetch", {}, "웹 페이지 여는 중", "웹 페이지 엶"),
    ("git_push", {}, "원격 저장소로 보내는 중", "원격 저장소로 보냄"),
    ("session_search", {}, "지난 대화 찾는 중", "지난 대화 찾음"),
    ("memory_save", {}, "기억 다루는 중", "기억 다룸"),
    ("user_tool_x", {}, "user_tool_x 실행 중", "user_tool_x 실행함"),
]


def _done(texts: list[str]) -> list[str]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node가 없어 화면 문구 시험을 건너뜁니다")
    code = ("const S=require(process.argv[1]);let d='';process.stdin.on('data',c=>d+=c);"
            "process.stdin.on('end',()=>process.stdout.write(JSON.stringify(JSON.parse(d).map(S.done))));")
    run = subprocess.run([node, "-e", code, str(LOGIC)], input=json.dumps(texts), capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(run.stdout)


def test_the_expected_table_matches_what_the_server_makes():
    for name, args, running, _ in KINDS:
        assert _tool_step(name, args) == running


def test_every_kind_gets_the_natural_done_phrase():
    assert _done([r for _, _, r, _ in KINDS]) == [d for _, _, _, d in KINDS]


def test_repeat_counts_stay_and_finished_lines_are_left_alone():
    assert _done(["파일 읽는 중: a.py (3번째)", "파일 읽음: a.py", "작업을 시작합니다"]) == [
        "파일 읽음: a.py (3번째)", "파일 읽음: a.py", "작업을 시작합니다"]


def test_every_step_phrase_of_shell_commands_reads_naturally():
    phrases = sorted(set(cardfacts._STEP_WORDS.values()) | {"프로그램 설치", "테스트 실행", "컴파일", "컴파일 후 실행", "파이썬 한 줄 실행",
                                                         "프로그램 위치 확인", "git 브랜치 확인", "a 버전 확인", "b 설치 확인", "파일 찾기",
                                                         "현재 위치 확인 · 폴더 내용 확인", "정리 · 글 출력 외"})
    for phrase, out in zip(phrases, _done([f"{p} 중" for p in phrases]), strict=True):
        assert " 중" not in out and " 함 " not in out and not out.endswith(" 함") and out != phrase, (phrase, out)
        assert out.rstrip(" 외").endswith(("함", "음", "듦", "김", "셈")), (phrase, out)


def test_an_unknown_kind_gets_a_safe_ending():
    assert _done(["이상한 일 하는 중", "처음 보는 중: x", "폴더 내용 확인 · 파일 찾기 외 중"]) == [
        "끝남", "끝남: x", "폴더 내용 확인 · 파일 찾음 외"]


def test_the_old_wrong_implementation_is_caught():
    """"중"을 "함"으로만 바꾸던 옛 방식은 같은 표를 통과하지 못한다(시험이 그것을 적발한다)."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node가 없어 화면 문구 시험을 건너뜁니다")
    code = ("let d='';process.stdin.on('data',c=>d+=c);"
            "process.stdin.on('end',()=>process.stdout.write(JSON.stringify(JSON.parse(d).map(t=>t.replace(/ 중(:|$)/, ' 함$1')))));")
    run = subprocess.run([node, "-e", code], input=json.dumps([r for _, _, r, _ in KINDS]), capture_output=True, text=True, encoding="utf-8", check=True)
    old = json.loads(run.stdout)
    assert old[0] == "파일 읽는 함: a.py"  # 보고된 증상 그대로
    assert old != [d for _, _, _, d in KINDS]
