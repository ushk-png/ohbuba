"""정적 시험: 응답을 내보내는 호출(sink.deliver)은 kernel/exit.py 한 곳뿐이다."""

from __future__ import annotations

import ast
from pathlib import Path

import ohbuba

SRC = Path(ohbuba.__file__).parent


def _calls(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            yield node


def _scan():
    for path in sorted(SRC.rglob("*.py")):
        yield path.relative_to(SRC).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def test_deliver_is_called_only_in_exit_module():
    sites = []
    for rel, tree in _scan():
        for call in _calls(tree):
            if isinstance(call.func, ast.Attribute) and call.func.attr == "deliver":
                sites.append(rel)
    assert sites == ["kernel/exit.py"], sites


def test_print_is_not_called_anywhere_in_the_package():
    """화면 출력은 sink와 CLI의 스트림 쓰기뿐이다. print로 응답을 내는 길이 없다."""
    offenders = []
    for rel, tree in _scan():
        for call in _calls(tree):
            if isinstance(call.func, ast.Name) and call.func.id == "print":
                offenders.append(rel)
    assert offenders == []


def test_only_cli_touches_the_output_stream():
    offenders = []
    for rel, tree in _scan():
        if rel == "cli.py":
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in {"stdout", "stderr"}:
                offenders.append(rel)
    assert offenders == []


def test_only_the_loop_and_exit_know_the_response_type():
    importers = []
    for rel, tree in _scan():
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "ohbuba.kernel.exit":
                if any(a.name in {"finish"} for a in node.names):
                    importers.append(rel)
    assert importers == ["kernel/loop.py"], importers
