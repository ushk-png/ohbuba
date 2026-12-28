"""7단계: 조건 대조·의심·비슷함·한 번뿐인 수정 판정과 보호 경로."""

from pathlib import Path

import pytest

from ohbuba.kernel.intent import TYPES
from ohbuba.knowhow import match
from ohbuba.skills import guard

FIX = TYPES.index("고치기")


def cond(types=None, exts="", words="", avoid=""):
    return match.conditions(types or [], exts, words, avoid)


@pytest.mark.parametrize("c, text, types, expected", [
    (cond(), "아무 말", [], (0, 0)),
    (cond([FIX]), "버그 고쳐 줘", [FIX], (1, 1)),
    (cond(exts=".py"), "main.py 고쳐 줘", [], (1, 0)),
    (cond(words="배포, 릴리스"), "배포 전에 봐 줘", [], (1, 0)),
    (cond([FIX], "py", "시험"), "a.py 시험 고쳐", [FIX], (1, 1)),
    (cond(avoid="급해"), "천천히 해", [], (0, 0)),
])
def test_match(c, text, types, expected):
    assert match.match(c, text, types) == expected


@pytest.mark.parametrize("c, text, types", [
    (cond([FIX]), "버그 고쳐 줘", []),                  # 유형을 아직 모른다
    (cond([FIX]), "조사해 줘", [TYPES.index("조사·비교")]),
    (cond(exts="py"), "main.js 고쳐", []),
    (cond(exts="py"), "https://example.com/a.py 읽어", []),  # 웹 주소는 파일이 아니다
    (cond(words="배포"), "시험해 줘", []),
    (cond([FIX], "py"), "a.py 봐", []),                  # 갈래는 모두 맞아야 한다
    (cond(words="배포", avoid="급해"), "급해 배포해", []),
])
def test_no_match(c, text, types):
    assert match.match(c, text, types) is None


def test_conditions_are_cleaned():
    got = match.conditions([0, FIX, 99, "7"], ".PY, js, a/b", "하나,둘,셋,넷", None)
    assert got == {"types": [FIX], "exts": ["py", "js"], "words": ["하나", "둘", "셋"], "avoid": []}


@pytest.mark.parametrize("uses, helped, harmed, blamed, expected", [
    (5, 1, 2, 0, True), (1, 0, 0, 2, True),
    (4, 0, 4, 0, False), (5, 2, 2, 0, False), (20, 9, 3, 1, False), (5, 0, 0, 0, False),
])
def test_suspicious(uses, helped, harmed, blamed, expected):
    assert match.suspicious(uses, helped, harmed, blamed) is expected


def test_similar():
    a = cond([FIX], words="배포,태그")
    assert match.similar("태그를 먼저 만든다.", {}, "태그를  먼저 만든다", {})
    assert match.similar("가", a, "나", cond([FIX], words="태그,배포,x"))
    assert not match.similar("가", a, "나", cond([FIX], words="배포"))          # 핵심어 1개
    assert not match.similar("가", a, "나", cond([TYPES.index("만들기")], words="배포,태그"))
    assert not match.similar("가", {}, "나", {})


@pytest.mark.parametrize("said, fact", [
    ("김 팀장이 아니라 박 팀장이야", True), ("날짜 오타 고쳐 줘", True),
    ("앞으로 이름은 아니라고 하기 전에 먼저 확인해", False),
    ("배포 전에 시험을 돌리지 않았잖아", False),
    ("이건 내가 말한 게 아니라 " + "설명을 길게 " * 12, False),
])
def test_one_off_fact(said, fact):
    assert match.one_off_fact(said) is fact


@pytest.mark.parametrize("text", ["~/work/a 를 본다", "/usr/local/bin/x", "메일 a@b.co 로", "http://x.io 참고",
                                  "키는 sk-abcdefghijklmnopqrstuvwx1234 이다", "  ", "첫 줄\n둘째 줄"])
def test_line_problem(text):
    assert match.line_problem(text)


def test_line_ok():
    assert match.line_problem("배포 전에는 태그를 먼저 확인한다") is None


def test_sources_have_no_local_path():
    got = match.sources("https://example.com/p?token=abc#x 와 https://u:pw@host/x 를 노하우로",
                        ["/Users/someone/papers/trace.pdf"])
    assert got == "https://example.com/p, trace.pdf"


@pytest.mark.parametrize("name", ["knowhow.jsonl", "knowhow_meta.jsonl", "knowhow_candidates.jsonl"])
def test_model_cannot_write_knowhow_files(tmp_path, name):
    home = tmp_path / "home"
    obu = home / ".ohbuba"
    obu.mkdir(parents=True)
    assert guard.path_denied(f"{obu}/safety/{name}", write=True, ohbuba_home=str(obu), home=str(home),
                             ws_root=str(Path(tmp_path)))
    assert guard.shell_denied(f"echo x >> ~/.ohbuba/safety/{name}", ohbuba_home=str(obu), home=str(home))
