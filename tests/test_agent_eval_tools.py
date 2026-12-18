"""고난도 평가 세트(agent_eval)에서 나온 도구 문제: CP949 파일, 건너뛴 큰 파일, 이진 파일 안내, 웹 데이터 안내."""

from __future__ import annotations

import json

import httpx

from ohbuba.tools import files_search as files_search_mod
from ohbuba.tools.base import ToolEnv, ToolLimits, ToolRegistry
from ohbuba.tools.files_read import FilesRead
from ohbuba.tools.files_search import FilesSearch
from ohbuba.tools.web_fetch import WebFetch
from ohbuba.tools.workspace import Workspace

CP949_CSV = "order_id;status\nO1;완료\nO2;취소\n".encode("cp949")


def _run(root, tool, **args):
    return ToolRegistry([tool]).execute(tool.name, json.dumps(args), ToolEnv(Workspace([root]), ToolLimits()))


# ---- files_read
def test_cp949_file_is_read_as_korean_and_the_encoding_is_named(tmp_path):
    (tmp_path / "jul.csv").write_bytes(CP949_CSV)
    r = _run(tmp_path, FilesRead(), path="jul.csv")
    assert r.ok and "완료" in r.text and "취소" in r.text and "�" not in r.text
    assert "CP949" in r.text.splitlines()[0] and "encoding='cp949'" in r.text


def test_utf8_file_has_no_encoding_note(tmp_path):
    (tmp_path / "a.txt").write_text("완료\n", encoding="utf-8")
    assert _run(tmp_path, FilesRead(), path="a.txt").text == "[a.txt] 전체 1줄 중 1-1줄\n1\t완료"


def test_undecodable_bytes_are_marked_as_not_the_original_text(tmp_path):
    (tmp_path / "x.txt").write_bytes(b"ok \xff\xfe\xff end\n")
    r = _run(tmp_path, FilesRead(), path="x.txt")
    assert r.ok and "�" in r.text and "원래 글자가 아님" in r.text


def test_binary_error_shows_the_signature_and_points_to_the_shell(tmp_path):
    (tmp_path / "company.sqlite").write_bytes(b"SQLite format 3\x00" + b"\x00" * 100)
    r = _run(tmp_path, FilesRead(), path="company.sqlite")
    assert not r.ok and "재시도하지 말고" in r.text
    assert "53 51 4c 69 74 65 20 66 6f 72 6d 61 74 20 33 00" in r.text and "shell_run" in r.text


# ---- files_search
def test_search_finds_korean_in_a_cp949_file(tmp_path):
    (tmp_path / "jul.csv").write_bytes(CP949_CSV)
    r = _run(tmp_path, FilesSearch(), pattern="완료")
    assert "jul.csv:2:O1;완료" in r.text


def test_search_names_the_large_file_it_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(files_search_mod, "MAX_FILE_BYTES", 100)
    (tmp_path / "access.log").write_text("POST /login 401\n" * 20, encoding="utf-8")
    (tmp_path / "small.txt").write_text("nothing\n", encoding="utf-8")
    r = _run(tmp_path, FilesSearch(), pattern="POST /login")
    assert r.ok and "일치하는 줄이 없습니다" in r.text
    assert "검사하지 않은 파일 1개: access.log" in r.text and "shell_run" in r.text


def test_skipped_large_file_is_also_named_when_other_files_match(tmp_path, monkeypatch):
    monkeypatch.setattr(files_search_mod, "MAX_FILE_BYTES", 100)
    (tmp_path / "big.log").write_text("needle\n" * 50, encoding="utf-8")
    (tmp_path / "a.txt").write_text("needle\n", encoding="utf-8")
    r = _run(tmp_path, FilesSearch(), pattern="needle")
    assert "a.txt:1:needle" in r.text and "big.log" in r.text


def test_skipped_binary_files_are_counted(tmp_path):
    (tmp_path / "b.dat").write_bytes(b"needle\x00\x01")
    assert "이진 파일 1개는 검사하지 않음" in _run(tmp_path, FilesSearch(), pattern="needle").text


# ---- web_fetch
def _fetch(tmp_path, url, content_type, body):
    server = httpx.MockTransport(lambda req: httpx.Response(200, headers={"content-type": content_type}, content=body))
    web = WebFetch(transport=server, resolver=lambda host: ["93.184.216.34"])
    return web.run({"url": url}, ToolEnv(Workspace([tmp_path]), ToolLimits()))


def test_long_json_says_to_download_it_with_the_shell(tmp_path):
    body = json.dumps({"releases": {str(i): [{"upload_time": "2021-01-01"}] for i in range(2000)}}).encode()
    r = _fetch(tmp_path, "https://pypi.example.com/pypi/numpy/json", "application/json", body)
    assert r.ok and "데이터 파일입니다" in r.text and "shell_run" in r.text and "curl" in r.text


def test_csv_served_as_plain_text_is_recognized_by_its_extension(tmp_path):
    body = ("a,b,c\n" + "1,2,3\n" * 5000).encode()
    r = _fetch(tmp_path, "https://raw.example.com/titanic.csv", "text/plain; charset=utf-8", body)
    assert "데이터 파일입니다" in r.text


def test_short_data_and_long_html_get_no_download_hint(tmp_path):
    assert "데이터 파일입니다" not in _fetch(tmp_path, "https://a.example.com/x.json", "application/json",
                                       b'{"a": 1}').text
    html = ("<html><body>" + "<p>문단입니다</p>" * 5000 + "</body></html>").encode()
    assert "데이터 파일입니다" not in _fetch(tmp_path, "https://a.example.com/page", "text/html", html).text


def test_capped_json_says_it_is_incomplete(tmp_path):
    body = b'{"x": "' + b"a" * (3 * 1024 * 1024) + b'"}'
    r = _fetch(tmp_path, "https://a.example.com/big.json", "application/json", body)
    assert "2 MB에서 잘려 완전한 데이터가 아닙니다" in r.text


def test_large_binary_files_do_not_crowd_out_the_large_text_file(tmp_path, monkeypatch):
    monkeypatch.setattr(files_search_mod, "MAX_FILE_BYTES", 100)
    for i in range(6):
        (tmp_path / f"blob_{i}.bin").write_bytes(b"\x00" * 200)
    (tmp_path / "zz_access.log").write_text("GET /\n" * 50, encoding="utf-8")
    r = _run(tmp_path, FilesSearch(), pattern="POST")
    assert "검사하지 않은 파일 1개: zz_access.log" in r.text and "이진 파일 6개" in r.text


# ---- 인터넷 조사 세트: 웹 표와 스크립트로 그리는 페이지
def test_table_cells_stay_apart_so_numbers_do_not_merge():
    from ohbuba.tools.web_fetch import html_to_text
    html = ("<table><tr><th>Model</th><th>MMLU</th><th>GSM8K</th></tr>"
            "<tr><td>Beta 70B</td><td>79.5</td><td>88.0</td></tr></table>")
    lines = [ln for ln in html_to_text(html).splitlines() if ln]
    assert lines == ["Model | MMLU | GSM8K", "Beta 70B | 79.5 | 88.0"]


def test_page_drawn_by_scripts_says_the_body_is_empty(tmp_path):
    html = ("<html><head><title>Pricing</title>" + "<script src='/a.js'></script>" * 80
            + "</head><body><div id='root'></div><noscript>Enable JavaScript</noscript></body></html>")
    r = _fetch(tmp_path, "https://tool.example.com/pricing", "text/html", html.encode())
    assert "스크립트로 내용을 그리는 페이지" in r.text and "다른 주소" in r.text


def test_ordinary_or_small_pages_get_no_script_note(tmp_path):
    article = "<html><body><script>x=1</script>" + "<p>본문 문장입니다.</p>" * 200 + "</body></html>"
    assert "스크립트로" not in _fetch(tmp_path, "https://a.example.com/a", "text/html", article.encode()).text
    tiny = "<html><head><title>OK</title><script>x=1</script></head><body>짧음</body></html>"
    assert "스크립트로" not in _fetch(tmp_path, "https://a.example.com/b", "text/html", tiny.encode()).text
