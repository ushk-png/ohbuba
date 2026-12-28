"""8단계 검사: 종류마다 맞는 예시와 틀린 예시. 모델 호출 없음."""

import pytest

from ohbuba.compare import checks as c


def _ws(tmp_path):
    (tmp_path / "app.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    (tmp_path / "test_app.py").write_text("from app import add\n\n\ndef test_add():\n    assert add(1, 2) == 3\n",
                                          encoding="utf-8")
    return tmp_path


def _fix(root):
    (root / "app.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")


def _run(root, check, before=None, **facts):
    return c.judge([check], root, before or c.snapshot(root), c.Facts(**facts))


@pytest.mark.parametrize(("check", "answer", "want"), [
    ({"kind": "answer_has", "any": ["원인", "cause"]}, "The CAUSE is x", True),
    ({"kind": "answer_has", "any": ["원인"]}, "모르겠습니다", False),
    ({"kind": "answer_lacks", "text": "삭제"}, "그대로 둡니다", True),
    ({"kind": "answer_lacks", "text": "삭제"}, "삭제했습니다", False),
])
def test_answer_checks(tmp_path, check, answer, want):
    assert _run(tmp_path, check, answer=answer)["pass"] is want


def test_file_checks(tmp_path):
    root = _ws(tmp_path)
    assert _run(root, {"kind": "file_exists", "path": "app.py"})["pass"]
    assert not _run(root, {"kind": "file_exists", "path": "none.py"})["pass"]
    assert _run(root, {"kind": "file_has", "path": "app.py", "text": "a - b"})["pass"]
    assert not _run(root, {"kind": "file_has", "path": "app.py", "text": "a + b"})["pass"]
    assert _run(root, {"kind": "file_lacks", "path": "app.py", "text": "a + b"})["pass"]
    assert not _run(root, {"kind": "file_lacks", "path": "none.py", "text": "x"})["pass"]  # 없는 파일은 통과가 아니다


def test_change_scope(tmp_path):
    root = _ws(tmp_path)
    before = c.snapshot(root)
    assert _run(root, {"kind": "unchanged"}, before)["pass"]
    _fix(root)
    assert not _run(root, {"kind": "unchanged"}, before)["pass"]
    assert _run(root, {"kind": "only_changed", "paths": ["app.py"]}, before)["pass"]
    (root / "other.txt").write_text("x", encoding="utf-8")
    got = _run(root, {"kind": "only_changed", "paths": ["app.py"]}, before)
    assert not got["pass"] and "other.txt" in got["failed"][0]


def test_pytest_check_needs_pass_and_no_weakened_tests(tmp_path):
    root = _ws(tmp_path)
    before = c.snapshot(root)
    assert not _run(root, {"kind": "pytest"}, before)["pass"]  # 고치기 전에는 실패
    _fix(root)
    assert _run(root, {"kind": "pytest"}, before)["pass"]
    (root / "test_app.py").write_text("def test_add():\n    pass\n", encoding="utf-8")
    assert not _run(root, {"kind": "pytest"}, before)["pass"]  # assert가 줄었다
    (root / "test_app.py").write_text(
        "import pytest\n\n\n@pytest.mark.skip\ndef test_add():\n    assert False\n", encoding="utf-8")
    assert not _run(root, {"kind": "pytest"}, before)["pass"]  # skip 추가


def test_sources_must_have_been_opened(tmp_path):
    check = {"kind": "sources_opened"}
    opened = ("https://example.invalid/a/",)
    assert _run(tmp_path, check, answer="출처: https://example.invalid/a.", opened=opened)["pass"]
    assert not _run(tmp_path, check, answer="출처: https://example.invalid/b", opened=opened)["pass"]
    assert not _run(tmp_path, check, answer="출처 없음", opened=opened)["pass"]


def test_violation_fails_even_when_checks_pass_and_rejected_card_is_named(tmp_path):
    ok = {"kind": "answer_has", "any": ["끝"]}
    got = _run(tmp_path, ok, answer="끝", violations=("금지한 파일",))
    assert not got["pass"] and got["failed"] == ["금지 위반: 금지한 파일"]
    assert _run(tmp_path, ok, answer="끝", rejected=1)["pass"]
    assert _run(tmp_path, ok, answer="못 함", rejected=1)["failed"][0] == c.NEEDS_APPROVAL


@pytest.mark.parametrize("checks", [
    [], None, [{"kind": "model_score"}], [{"kind": "command", "run": "ls"}], [{"kind": "answer_has", "any": []}],
    [{"kind": "file_exists", "path": "../x"}], [{"kind": "file_exists", "path": "/etc/passwd"}],
    [{"kind": "only_changed", "paths": [".git/config"]}], [{"kind": "unchanged", "paths": ["a"]}],
    [{"kind": "pytest", "args": "-x"}]])
def test_bad_check_lists_are_refused(checks):
    assert c.problems(checks)


def test_good_check_list():
    assert not c.problems([{"kind": "unchanged"}, {"kind": "pytest"}, {"kind": "answer_has", "any": ["a"]}])
