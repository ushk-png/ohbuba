"""괄호 묶음 `( … )`과 `command -v <이름>`은 안쪽이 전부 안전 목록이면 카드 없이 간다. 가짜 모델·실제 모델 없음."""

from __future__ import annotations

import pytest

from ohbuba.safety import shellrisk

ALLOWED = [
    "(ls)",
    "(ls; pwd)",
    "ls && (test -f package.json && echo HAS; test -f Makefile && echo HAS)",
    "ls -la && echo --- && (test -f a && echo A; test -f b && echo B; ls -d */ 2>/dev/null | head -40)",
    "(cat a.txt | head -5)",
    "(true; (ls))",
    "ls | (cat)",
    "(ls 2>&1)",
    "(ls) 2>&1",
    "echo '(' ; ls",
    "command -v node",
    "command -v python3 || true",
    "(command -v node && command -v npm)",
    "command -v rm",
]
ASKED = [
    "(ls; rm -rf x)",             # 목록 밖 명령
    "(ls; curl http://example.invalid)",
    "(ls $(echo a))",             # 명령 치환
    "(ls `echo a`)",
    "(ls) $(echo a)",
    "(ls > out.txt)",             # 묶음 안 쓰기
    "(ls) > out.txt",             # 묶음 뒤 쓰기
    "(ls) >> out.txt",
    "(cat a) &> out.txt",
    "(ls; python3 -c 'print(1)')",
    "(cat a | sh)",
    "((1+2))",                    # 산술은 읽지 않는다
    "((CI=1))",
    "(ls",                        # 짝이 안 맞음
    "ls)",
    "(cd /tmp; ls)",              # 작업 공간 밖
    "command -v $X",              # 이름이 단순 낱말이 아님
    "command -v ./a",
    "command -v 'a;b'",
    "command -v a b",
    "command -v -p node",
    "command -V node && echo $(id)",
]


def asked(command: str, tmp_path, shell: str = "sh") -> bool:
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return bool(shellrisk.unvetted(command, shell=shell, workspace=ws.as_posix(), home=(tmp_path / "home").as_posix()))


@pytest.mark.parametrize("command", ALLOWED)
def test_these_run_without_a_card(tmp_path, command):
    assert not asked(command, tmp_path)


@pytest.mark.parametrize("command", ASKED)
def test_these_still_ask(tmp_path, command):
    assert asked(command, tmp_path)


def test_the_reason_stays_unvetted_for_a_group_with_a_bad_command(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    found = shellrisk.unvetted("(ls; echo hi > a)", shell="sh", workspace=ws.as_posix(), home=(tmp_path / "home").as_posix())
    assert [r.category for r in found] == ["unvetted"]


def test_powershell_groups_are_unchanged(tmp_path):
    assert asked("(Get-ChildItem)", tmp_path, shell="powershell")


@pytest.mark.parametrize("command", ["find . -exec ls {} \\;", "python3 -c 'print(1)'", "sh -c 'ls'", "python3 -m unittest", "npm test", "make test"])
def test_the_other_cards_stay(tmp_path, command):
    assert asked(command, tmp_path)


@pytest.mark.parametrize("command", [
    "python3 -m unittest", "python3 -m unittest discover -v -s . -t .; echo done", "npm test", "make test",
    "(python3 -m unittest)", "(npm test)", "(make test)",                       # 괄호 묶음으로 감싸도 카드가 남는다
    "(ls; npm test)", "ls && (make test; pwd)", "command -v npm && npm test", "(command -v make && make test)",
])
def test_unittest_npm_test_and_make_test_keep_their_card_even_inside_groups(tmp_path, command):
    """사용자 결정: pytest처럼 통과시키지 않는다(경고를 지우지 않는다). 괄호 묶음과 command -v 수정이 이 셋에 번지면 안 된다."""
    assert asked(command, tmp_path)
