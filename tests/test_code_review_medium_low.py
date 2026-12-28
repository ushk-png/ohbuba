"""코드 점검의 Medium·Low 항목: 잠금·일회성 승인 정리, 첨부 압축·XML 한도, 공유 DB 읽기, fd와 자손 프로세스."""

from __future__ import annotations

import io
import os
import re
import struct
import subprocess
import sys
import threading
import time
import warnings
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from fakes import ScriptedApprover, make_rig
from ohbuba import dbconn, locks
from ohbuba.attachments import extract
from ohbuba.attachments.errors import AttachmentError
from ohbuba.compare import judge_core
from ohbuba.kernel import original_watch, prohibit_hooks
from ohbuba.models.fake import text_response, tool_response
from ohbuba.safety.approval import Grant, action_hash
from ohbuba.tools import shell_run

POSIX = pytest.mark.skipif(sys.platform == "win32", reason="POSIX의 fd 확인")


# ---- kernel/loop.py: 훅에서 예외가 나도 잠금과 일회성 승인이 남지 않는다

@pytest.mark.parametrize(("module", "hook"), [
    (prohibit_hooks, "before_shell"), (original_watch, "before"),
    (prohibit_hooks, "after_shell"), (original_watch, "after"),
])
def test_a_failing_hook_leaves_no_lock_and_no_one_time_grant(tmp_path, monkeypatch, module, hook):
    rig = make_rig(tmp_path, [tool_response(("shell_run", {"command": "echo hi"})), text_response("끝")],
                   approver=ScriptedApprover(True))
    review = rig.kernel._gate.review

    def granted(*args, **kwargs):  # 일회성 승인이 모두 실린 판정
        grant = Grant("shell_run", action_hash("shell_run", {"command": "echo hi"}))
        return replace(review(*args, **kwargs), grant=grant, outside_ok=True, tags=frozenset({"private"}))

    reached = []

    def boom(*args, **kwargs):
        reached.append(True)
        raise RuntimeError("훅 실패")

    monkeypatch.setattr(rig.kernel._gate, "review", granted)
    monkeypatch.setattr(module, hook, boom)
    try:
        rig.kernel.handle("해 줘")
    except RuntimeError:
        pass
    env = rig.kernel._env
    assert reached
    assert (env.grant, env.outside_ok, env.approved_risks) == (None, False, frozenset())
    lock = locks.folder_lock(str(env.workspace.original_root))
    free = lock.acquire(blocking=False)
    if free:
        lock.release()
    assert free


def test_moving_files_takes_the_folder_lock():
    assert "files_move" in locks.WRITE_TOOLS


# ---- attachments/extract.py

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
BODY = f"<w:document {W}><w:body><w:p><w:r><w:t>본문</w:t></w:r></w:p></w:body></w:document>"
DTD = '<!DOCTYPE d [<!ENTITY x "펼친 글">]>'


def docx(*entries, method=zipfile.ZIP_DEFLATED):
    buf = io.BytesIO()
    with warnings.catch_warnings(), zipfile.ZipFile(buf, "w", method) as z:
        warnings.simplefilter("ignore")  # 같은 이름 항목
        for name, body in entries:
            z.writestr(name, body)
    return buf.getvalue()


@pytest.mark.parametrize("xml", [
    (DTD + BODY).encode(),
    ("<!--" + " " * 5000 + "-->" + DTD + BODY).encode(),
    ("<?xml version='1.0' encoding='UTF-16'?>" + DTD + BODY).encode("utf-16"),
    (DTD + BODY).encode("utf-16-be"),
    ("<!DOCTYPE d>" + BODY).encode(),
])
def test_a_dtd_is_refused_wherever_it_is_and_however_it_is_encoded(xml):
    with pytest.raises(AttachmentError, match="안전하지 않은 XML"):
        extract.docx(docx(("word/document.xml", xml)))


@pytest.mark.parametrize("xml", [
    BODY.encode(), ("<!-- <!DOCTYPE 는 주석 속 글 -->" + BODY).encode(),
    ("<?xml version='1.0' encoding='UTF-16'?>" + BODY).encode("utf-16"),
])
def test_ordinary_documents_are_still_read(xml):
    assert extract.docx(docx(("word/document.xml", xml)))[0] == "본문"


def test_the_limit_counts_bytes_actually_unzipped(monkeypatch):
    monkeypatch.setattr(extract, "MAX_UNZIPPED", 100_000)
    header = f"<w:hdr {W}>" + " " * 60_000 + "</w:hdr>"
    # 같은 이름이 여러 번이면 마지막 것을 그때마다 다시 푼다: 적힌 크기의 합은 한도 안이다
    data = docx(("word/document.xml", BODY), *[("word/header1.xml", "")] * 3, ("word/header1.xml", header))
    with pytest.raises(AttachmentError, match="너무 큰"):
        extract.docx(data)
    assert extract.docx(docx(("word/document.xml", BODY), ("word/header1.xml", header)))[0] == "본문"


def test_a_forged_small_size_does_not_unzip_everything_into_memory():
    import tracemalloc

    data = bytearray(docx(("word/document.xml", b"A" * (40 * 1024 * 1024))))
    for signature, offset in ((b"PK\x03\x04", 22), (b"PK\x01\x02", 24)):
        at = data.index(signature) + offset
        data[at:at + 4] = struct.pack("<I", 100)
    tracemalloc.start()
    try:
        with pytest.raises(AttachmentError):
            extract.docx(bytes(data))
        assert tracemalloc.get_traced_memory()[1] < 8 * 1024 * 1024
    finally:
        tracemalloc.stop()


@pytest.mark.parametrize("method", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_compression_that_cannot_be_read_in_bounded_pieces_is_refused(method):
    with pytest.raises(AttachmentError, match="압축한 파일"):
        extract.docx(docx(("word/document.xml", BODY), method=method))


# ---- dbconn.py

@pytest.mark.parametrize("read", [
    lambda db: dbconn.fetchall(db, "SELECT x FROM t"),
    lambda db: dbconn.fetchone(db, "SELECT x FROM t"),
])
def test_a_read_waits_for_another_threads_transaction(tmp_path, read):
    db = dbconn.SharedDb(tmp_path / "a.db")
    db.executescript("CREATE TABLE t (x INTEGER)")
    inserted, seen = threading.Event(), []

    def writer():
        try:
            with db:
                db.execute("INSERT INTO t VALUES (1)")
                inserted.set()
                time.sleep(0.3)
                raise RuntimeError("되돌림")
        except RuntimeError:
            pass

    thread = threading.Thread(target=writer)
    thread.start()
    assert inserted.wait(5)
    seen.append(read(db))
    thread.join()
    db.close()
    assert seen[0] in ([], None)  # 되돌려진 줄은 보이지 않는다


def test_shared_connections_are_not_read_through_a_loose_cursor():
    root = Path(dbconn.__file__).parent
    own = {"dbconn.py", "tools/files_read.py", "checks/replay.py"}  # 자기 연결을 열어 쓰는 곳
    loose = re.compile(r"\.execute\((?:(?!\.execute\().){0,600}?\.fetch(?:one|all|many)\(|\bin [\w.()]*db\.execute\(", re.S)
    found = [p.relative_to(root).as_posix() for p in root.rglob("*.py")
             if p.relative_to(root).as_posix() not in own and loose.search(p.read_text(encoding="utf-8"))]
    assert found == []


# ---- fd와 자손 프로세스

@POSIX
def test_collect_closes_the_pipe_when_reading_fails(monkeypatch):
    proc = subprocess.Popen(["echo", "hi"], stdout=subprocess.PIPE, start_new_session=True)
    fd = os.dup(proc.stdout.fileno())

    def boom(*args):
        raise OSError("읽기 실패")

    with monkeypatch.context() as patch:
        patch.setattr(os, "read", boom)
        with pytest.raises(OSError, match="읽기 실패"):
            shell_run._collect(proc, fd, 5)
    proc.wait()
    proc.stdout.close()
    with pytest.raises(OSError):
        os.fstat(fd)


@POSIX
def test_the_compare_worker_keeps_no_extra_null_descriptor():
    code = """
import os
from ohbuba.compare import worker
def fds():
    found = set()
    for i in range(3, 64):
        try:
            os.fstat(i)
            found.add(i)
        except OSError:
            pass
    return found
before = fds()
pipe = worker.Pipe()
os.write(2, str(len(fds() - before)).encode())
"""
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, input="", timeout=60)
    assert done.stderr.strip() == "2", done.stderr  # 통신에 쓰는 것 둘뿐


def test_a_timeout_ends_the_grandchildren_too(tmp_path):
    child = ("import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(30)']); "
             "print('시작', flush=True); time.sleep(30)")
    started = time.monotonic()
    code, out = judge_core.run([sys.executable, "-c", child], tmp_path, timeout=3,
                               env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    assert code == 124 and "시작" in out and "(시간 초과)" in out
    assert time.monotonic() - started < 15
