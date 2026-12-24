"""2F-44 C: 같은 읽기를 반복하면 reread_detected 이벤트(숫자만)를 남기고, 읽기 결과는 바꾸지 않는다. 가짜 모델만 쓴다."""
from __future__ import annotations

import os
import re

import pytest

from fakes import make_rig
from gitrepo import make_repo
from ohbuba.models.fake import text_response, tool_response


@pytest.fixture
def repo(tmp_path):
    return make_repo(tmp_path / "ws", {"app.py": "x = 1\ny = 2\nz = 3\n", "notes.txt": "a\nb\n"})


def rereads(rig):
    return [r["detail"] for r in rig.observer.rows("events") if r["kind"] == "reread_detected"]


def tool_texts(rig):
    return [m["content"] for m in rig.session.conversation if m["role"] == "tool"]


def run(tmp_path, repo, steps):
    rig = make_rig(tmp_path, [*steps, text_response("끝")], workspace_root=repo)
    rig.kernel.handle("읽어 줘")
    return rig


def read(**a):
    return tool_response(("files_read", a))


def test_same_read_twice_makes_one_record_with_numbers_only(tmp_path, repo):
    rig = run(tmp_path, repo, [read(path="app.py", start_line=1, end_line=2), read(path="app.py", start_line=1, end_line=2)])
    (line,) = rereads(rig)
    assert re.fullmatch(r"n=2,tokens=\d+,ext=py,compacted=(no|yes|unknown)", line)
    assert "app" not in line and str(repo) not in line  # 경로, 파일 이름이 없다
    assert tool_texts(rig)[0] == tool_texts(rig)[1]  # 읽기 결과는 그대로(두 번 다 같은 본문)


def test_third_read_counts_n3_and_a_full_read_cache_hit_is_also_counted(tmp_path, repo):
    rig = run(tmp_path, repo, [read(path="app.py"), read(path="app.py"), read(path="app.py")])
    assert [d.split(",")[0] for d in rereads(rig)] == ["n=2", "n=3"]
    assert "변경 없음" in tool_texts(rig)[1]  # 기존 읽기 캐시 동작은 그대로


def test_different_range_or_other_file_is_not_a_reread(tmp_path, repo):
    rig = run(tmp_path, repo, [read(path="app.py", start_line=1, end_line=2), read(path="app.py", start_line=2, end_line=3),
                                read(path="app.py", start_line=1, end_line=3), read(path="notes.txt", start_line=1, end_line=2)])
    assert rereads(rig) == []  # 범위가 다르거나 다른 파일


def test_file_changed_between_reads_is_not_counted(tmp_path, repo):
    f = repo / "app.py"
    rig = make_rig(tmp_path, [read(path="app.py", start_line=1, end_line=2), read(path="app.py", start_line=1, end_line=2),
                              text_response("끝")], workspace_root=repo)
    original = rig.kernel._tools.run_prepared
    calls = {"n": 0}

    def changing(prepared, env):
        calls["n"] += 1
        if calls["n"] == 2:  # 두 번째 읽기 직전에 파일이 바뀐다(크기와 수정 시각이 달라진다)
            f.write_text("x = 1\ny = 2\nz = 3\nw = 4\n", encoding="utf-8")
            st = f.stat()
            os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        return original(prepared, env)

    rig.kernel._tools.run_prepared = changing
    rig.kernel.handle("읽어 줘")
    assert calls["n"] == 2 and rereads(rig) == []


def test_each_run_counts_on_its_own(tmp_path, repo):
    rig = make_rig(tmp_path, [read(path="app.py", start_line=1, end_line=2), text_response("끝"),
                              read(path="app.py", start_line=1, end_line=2), text_response("끝")], workspace_root=repo)
    rig.kernel.handle("읽어 줘")
    rig.kernel.handle("또 읽어 줘")
    assert rereads(rig) == []  # 다른 실행이므로 반복이 아니다


def test_a_failed_read_is_not_counted(tmp_path, repo):
    rig = run(tmp_path, repo, [read(path="nothere.py"), read(path="nothere.py")])
    assert rereads(rig) == []


def test_a_recording_failure_does_not_change_the_read_result(tmp_path, repo):
    rig = make_rig(tmp_path, [read(path="app.py", start_line=1, end_line=2), read(path="app.py", start_line=1, end_line=2),
                              text_response("끝")], workspace_root=repo)

    def boom(*a, **k):
        raise RuntimeError("기록 실패")

    original = rig.observer.note_event
    rig.observer.note_event = lambda run_id, kind, detail="": boom() if kind == "reread_detected" else original(run_id, kind, detail)
    rig.kernel.handle("읽어 줘")
    texts = tool_texts(rig)
    assert len(texts) == 2 and texts[0] == texts[1] and "1\tx = 1" in texts[1]


def test_compaction_between_the_reads_is_marked_yes(tmp_path, repo):
    from ohbuba.kernel.compact import _State

    rig = make_rig(tmp_path, [read(path="app.py", start_line=1, end_line=2), read(path="app.py", start_line=1, end_line=2),
                              text_response("끝")], workspace_root=repo)
    original = rig.kernel._tools.run_prepared
    calls = {"n": 0}

    def compacting(prepared, env):
        calls["n"] += 1
        if calls["n"] == 2:  # 두 읽기 사이에 압축이 있었다고 압축기 상태에 알린다
            run_id = rig.observer.rows("runs")[-1]["id"]
            rig.kernel._compactor._state = _State(run_id=run_id, compacted_at=99)
        return original(prepared, env)

    rig.kernel._tools.run_prepared = compacting
    rig.kernel.handle("읽어 줘")
    assert rereads(rig)[0].endswith("compacted=yes")
