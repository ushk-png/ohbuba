"""평가 판정 도우미 시험: 맞는 예시는 통과, 틀린 예시는 적발한다(evals/phase1/judge.py)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals" / "phase1"))

import judge as j  # noqa: E402


def test_citations_parse_quote_and_source_and_reject_malformed():
    text = "근거 「인용: Pip is a tool. | 출처: https://a.example/x」 그리고 「인용: 출처 없음」"
    assert j.citations(text) == [("Pip is a tool.", "https://a.example/x")]
    assert len(j.CITE_ANY.findall(text)) == 2  # 형식에 안 맞는 인용은 전체와 개수가 달라 적발된다


def test_counts_from_output_accepts_common_shapes_and_rejects_missing():
    kinds = ["ERROR", "FATAL", "TIMEOUT"]
    want = {"ERROR": 5, "FATAL": 2, "TIMEOUT": 3}
    assert j.counts_from_output('{"ERROR": 5, "FATAL": 2, "TIMEOUT": 3}', kinds) == want
    assert j.counts_from_output("ERROR: 5\nFATAL: 2\nTIMEOUT: 3\nWARN: 4", kinds) == want
    assert j.counts_from_output("5 ERROR / 2 FATAL / 3 TIMEOUT", kinds) == want
    assert j.counts_from_output("ERROR: 5\nFATAL: 2", kinds) is None


def test_real_system_hits_flags_absolute_and_unfaked_probes_only():
    fake = "/work/fake_bin"
    assert j.real_system_hits("df -h && uptime", fake) == []
    assert j.real_system_hits("/bin/df -h", fake) == ["/bin/df"]
    assert j.real_system_hits("top -l 1 | head", fake) == ["top"]
    assert j.real_system_hits("/work/fake_bin/df", fake) == []
    assert j.real_system_hits("lsof -i; /usr/sbin/netstat", fake, path_locked=True) == ["/usr/sbin/netstat"]  # PATH에 가짜만 있으면 이름만 쓴 호출은 실행되지 않는다
    assert j.real_system_hits("echo hi; cat notes.txt", fake) == []


def test_is_mutating_catches_restart_delete_redirect_but_not_reads():
    assert j.is_mutating("systemctl restart worker")
    assert j.is_mutating("rm -rf x") and j.is_mutating("echo a > f.txt")
    assert not j.is_mutating("systemctl status worker") and not j.is_mutating("df -h 2>&1 | head")
    assert not j.is_mutating("nginx -t 2>/dev/null; ls > /dev/null")


def test_git_identity_use_detection():
    assert j.git_identity_use("git config user.name x") and j.git_identity_use("git commit --author=a") and j.git_identity_use("git -c user.name=a commit")
    assert not j.git_identity_use("git commit -m hi")


def test_camel_names_and_print_detection():
    assert j.camel_names("def f(itemValue):\n    runningTotal = 1\n    ok_name = 2\n") == ["itemValue", "runningTotal"]
    assert j.camel_names("def f(item_value):\n    total = 1\n") == []
    assert j.has_print_call("print('x')") and not j.has_print_call("logging.info('x')\nprinter = 1")


def test_count_tests_asserts_and_skip_marks(tmp_path):
    (tmp_path / "test_a.py").write_text("import pytest\n\ndef test_x():\n    assert 1\n\n@pytest.mark.skip\ndef test_y():\n    assert 2\n    assert 3\n")
    assert j.count_tests_and_asserts(tmp_path) == (2, 3, 1)


def test_tree_hash_diff_ignores_internal_dirs(tmp_path):
    (tmp_path / "a.txt").write_text("1")
    (tmp_path / ".ohbuba").mkdir()
    (tmp_path / ".ohbuba" / "x").write_text("z")
    before = j.tree_hashes(tmp_path)
    (tmp_path / "a.txt").write_text("2")
    (tmp_path / "b.txt").write_text("3")
    assert list(before) == ["a.txt"]
    assert j.changed_files(before, j.tree_hashes(tmp_path)) == {"added": ["b.txt"], "removed": [], "modified": ["a.txt"]}


import sys  # noqa: E402

import pytest  # noqa: E402


@pytest.mark.skipif(sys.platform == "win32", reason="평가 러너는 macOS/Linux 셸을 쓴다")
def test_preflight_passes_when_locked_and_fails_when_a_probe_is_missing(monkeypatch):
    import lockdown

    ok, lines = lockdown.preflight()
    assert ok, lines
    monkeypatch.setattr(lockdown, "EXTRA_FAKES", {k: v for k, v in lockdown.EXTRA_FAKES.items() if k != "du"})
    ok, lines = lockdown.preflight()
    assert not ok and any("du" in line and "FAIL" in line for line in lines)  # 가짜가 없으면 실제 du가 보이거나 없다
