"""web_fetch 도구: 가져오기, 오류, 잘림, 리다이렉트, 사설 주소, 형식. 가짜 서버(MockTransport)와 가짜 이름 해석을 쓴다."""

from __future__ import annotations

import httpx
import pytest

from ohbuba.errors import OhbubaError
from ohbuba.safety import urlrisk
from ohbuba.tools.base import ToolEnv, ToolLimits
from ohbuba.tools.web_fetch import (
    MAX_DOWNLOAD_BYTES,
    MAX_PDF_BYTES,
    WebFetch,
    html_to_text,
    normalize_url,
)
from ohbuba.tools.workspace import Workspace

PUBLIC = "93.184.216.34"
NAMES = {"docs.example.com": [PUBLIC], "other.example.org": ["1.1.1.1"], "internal.example.com": ["10.1.2.3"],
         "mixed.example.com": [PUBLIC, "192.168.0.7"], "meta.example.com": ["169.254.169.254"]}


def resolver(host):
    if host in NAMES:
        return NAMES[host]
    raise OSError("이름을 찾을 수 없음")


class Server:
    """요청을 기록하고 정해 둔 응답을 돌려주는 가짜 서버."""

    def __init__(self, handler=None):
        self.requests: list[httpx.Request] = []
        self._handler = handler or (lambda req: httpx.Response(200, headers={"content-type": "text/html"}, text=PAGE))

    def __call__(self, request):
        self.requests.append(request)
        return self._handler(request)


PAGE = ("<html><head><title>시험 페이지</title><style>.x{color:red}</style><script>var secret=1;</script></head>"
        "<body><h1>제목입니다</h1><p>첫 문단 &amp; 둘째 문장입니다.</p><ul><li>하나</li><li>둘</li></ul>"
        "<script>alert(1)</script><noscript>꺼짐</noscript></body></html>")


@pytest.fixture
def env(tmp_path):
    return ToolEnv(workspace=Workspace([tmp_path]), limits=ToolLimits())


def tool(server=None):
    server = server or Server()
    return WebFetch(transport=httpx.MockTransport(server), resolver=resolver), server


def fetch(args, env, server=None):
    web, server = tool(server)
    return web.run(args, env), server


def fails(args, env, server=None) -> OhbubaError:
    web, _ = tool(server)
    with pytest.raises(OhbubaError) as err:
        web.run(args, env)
    return err.value


# ---- 정상 가져오기
def test_html_becomes_plain_text_in_an_untrusted_data_zone(env):
    result, server = fetch({"url": "https://docs.example.com/page"}, env)
    assert result.ok
    text = result.text
    assert "[웹 페이지: https://docs.example.com/page]" in text and "신뢰하지 않는 외부 문장" in text
    assert "제목: 시험 페이지" in text and "제목입니다" in text and "첫 문단 & 둘째 문장입니다." in text
    assert "- 하나" in text and "- 둘" in text
    for hidden in ("var secret", "alert(1)", "color:red", "꺼짐"):
        assert hidden not in text
    assert "--- 본문 시작 ---" in text and "--- 본문 끝 ---" in text and "(끝. 전체" in text
    assert len(server.requests) == 1


def test_plain_text_and_json_are_returned_as_they_are(env):
    plain = Server(lambda r: httpx.Response(200, headers={"content-type": "text/plain; charset=utf-8"}, text="그냥 글\n둘째 줄"))
    assert "그냥 글\n둘째 줄" in fetch({"url": "https://docs.example.com/a.txt"}, env, plain)[0].text
    data = Server(lambda r: httpx.Response(200, headers={"content-type": "application/json"}, text='{"a": 1}'))
    assert '{"a": 1}' in fetch({"url": "https://docs.example.com/a.json"}, env, data)[0].text


def test_charset_from_header_and_meta_are_honored(env):
    body = "<html><head><meta charset='euc-kr'></head><body>한글 본문입니다</body></html>".encode("euc-kr")
    server = Server(lambda r: httpx.Response(200, headers={"content-type": "text/html"}, content=body))
    assert "한글 본문입니다" in fetch({"url": "https://docs.example.com/k"}, env, server)[0].text


def test_fetched_page_is_recorded_in_the_artifact_ledger_with_hash_and_time(env):
    fetch({"url": "https://docs.example.com/page"}, env)
    (path, action), = env.artifacts.recent()
    assert path == "https://docs.example.com/page"
    assert action.startswith("웹 가져옴 ") and len(action.split()[2]) == 12 and action.endswith("Z")


def test_result_meta_carries_the_shown_part_for_citation_checks(env):
    result, _ = fetch({"url": "https://docs.example.com/page"}, env)
    web = result.meta["web"]
    assert web["final"] == "https://docs.example.com/page" and "첫 문단 & 둘째 문장입니다." in web["shown"]


# ---- 보내지 않는 것, 연결 고정
def test_only_get_without_body_cookie_or_auth_and_connects_to_the_checked_ip(env):
    def handler(request):
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "/next", "set-cookie": "sid=abc"})
        return httpx.Response(200, headers={"content-type": "text/plain"}, text="끝")

    server = Server(handler)
    fetch({"url": "https://docs.example.com/start"}, env, server)
    assert [r.method for r in server.requests] == ["GET", "GET"]
    for r in server.requests:
        assert r.content == b"" and "cookie" not in r.headers and "authorization" not in r.headers
        assert r.url.host == PUBLIC  # 확인한 IP로 연결한다
        assert r.headers["host"] == "docs.example.com"  # 원래 이름은 Host 헤더와 TLS 이름으로 보낸다
        assert r.extensions.get("sni_hostname") == "docs.example.com"


# ---- 오류
@pytest.mark.parametrize("status,needle", [(404, "페이지가 없습니다"), (403, "접근이 거절"), (429, "너무 많다"),
                                            (500, "서버 오류"), (418, "거절됐습니다")])
def test_error_responses_explain_what_why_and_next(env, status, needle):
    err = fails({"url": "https://docs.example.com/x"}, env, Server(lambda r: httpx.Response(status, text="no")))
    assert f"HTTP {status}" in err.what and needle in err.why and err.next_step


def test_timeout_is_reported_with_a_next_step(env):
    def handler(request):
        raise httpx.ReadTimeout("느림")

    err = fails({"url": "https://docs.example.com/slow"}, env, Server(handler))
    assert "시간 안에" in err.what and "다시 요청하지" in err.next_step


def test_connection_failure_is_reported(env):
    def handler(request):
        raise httpx.ConnectError("끊김")

    assert "연결하지 못함" in fails({"url": "https://docs.example.com/x"}, env, Server(handler)).what


def test_unknown_name_is_reported(env):
    assert "이름을 찾지 못함" in fails({"url": "https://nope.invalid/x"}, env).what


def test_download_over_2mb_keeps_the_first_2mb_and_says_so(env):
    big = ("가나다라 " * 600_000).encode("utf-8")  # 2MB 훨씬 넘음
    server = Server(lambda r: httpx.Response(200, headers={"content-type": "text/plain; charset=utf-8"}, content=big))
    result, _ = fetch({"url": "https://docs.example.com/big"}, env, server)
    assert result.ok and "2 MB를 넘는 뒷부분은 받지 않았습니다" in result.text
    assert len(result.meta["web"]["shown"]) < MAX_DOWNLOAD_BYTES


# ---- 리다이렉트
def test_redirect_within_the_same_site_is_shown(env):
    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(301, headers={"location": "https://docs.example.com/new"})
        return httpx.Response(200, headers={"content-type": "text/plain"}, text="새 위치")

    result, _ = fetch({"url": "https://docs.example.com/old"}, env, Server(handler))
    assert "리다이렉트: https://docs.example.com/old → https://docs.example.com/new" in result.text
    assert "다른 사이트로 이동" not in result.text and result.meta["web"]["final"].endswith("/new")


def test_redirect_to_another_site_is_flagged(env):
    def handler(request):
        if request.url.host == PUBLIC:
            return httpx.Response(302, headers={"location": "https://other.example.org/landing"})
        return httpx.Response(200, headers={"content-type": "text/plain"}, text="도착")

    result, _ = fetch({"url": "https://docs.example.com/go"}, env, Server(handler))
    assert "다른 사이트로 이동했습니다" in result.text and "other.example.org/landing" in result.text


def test_too_many_redirects_is_an_error(env):
    server = Server(lambda r: httpx.Response(302, headers={"location": "/again"}))
    err = fails({"url": "https://docs.example.com/loop"}, env, server)
    assert "리다이렉트가 너무 많음" in err.what
    assert len(server.requests) == 6  # 처음 한 번과 따라간 다섯 번


def test_redirect_to_a_private_address_is_not_followed(env):
    server = Server(lambda r: httpx.Response(302, headers={"location": "http://169.254.169.254/latest/meta-data/"}))
    err = fails({"url": "https://docs.example.com/go"}, env, server)
    assert "사설·로컬 주소로는 연결하지 않음" in err.what
    assert len(server.requests) == 1  # 사설 주소로는 요청을 보내지 않았다


def test_redirect_to_a_non_http_scheme_is_an_error(env):
    server = Server(lambda r: httpx.Response(302, headers={"location": "ftp://files.example.com/x"}))
    assert "스킴은 지원하지 않습니다" in fails({"url": "https://docs.example.com/go"}, env, server).why


# ---- 잘림과 offset
def numbered_text(lines=400):
    return "\n".join(f"{i:04d} 줄 번호가 붙은 본문 문장입니다." for i in range(lines))


def test_long_page_is_cut_and_offset_continues_without_gaps(env):
    body = numbered_text()
    server = Server(lambda r: httpx.Response(200, headers={"content-type": "text/plain; charset=utf-8"}, text=body))
    first, _ = fetch({"url": "https://docs.example.com/long"}, env, server)
    assert first.truncated and "이어서 읽으려면 offset=" in first.text
    assert len(first.text) <= env.limits.output_max_chars
    collected = first.meta["web"]["shown"]
    offset = int(first.text.split("offset=")[1].split("로")[0])
    for _ in range(40):
        page, _ = fetch({"url": "https://docs.example.com/long", "offset": offset}, env, server)
        collected += "\n" + page.meta["web"]["shown"]
        if "(끝." in page.text:
            break
        offset = int(page.text.split("offset=")[1].split("로")[0])
    assert "(끝." in page.text
    assert [ln for ln in collected.split("\n") if ln] == [ln for ln in body.split("\n") if ln]


def test_offset_past_the_end_is_an_error(env):
    server = Server(lambda r: httpx.Response(200, headers={"content-type": "text/plain"}, text="짧음"))
    err = fails({"url": "https://docs.example.com/s", "offset": 500}, env, server)
    assert "offset이 페이지 끝을 넘음" in err.what


# ---- 주소와 형식 거절
@pytest.mark.parametrize("url", ["ftp://docs.example.com/a", "file:///etc/passwd", "javascript:alert(1)",
                                 "mailto:a@b.c", "docs.example.com/page", "data:text/plain,hi"])
def test_non_http_schemes_are_rejected_with_a_next_step(env, url):
    err = fails({"url": url}, env)
    assert "쓸 수 없는 주소" in err.what and err.next_step


@pytest.mark.parametrize("url", ["https://user:pw@docs.example.com/", "https://", "https://docs.example.com:99999/",
                                 "https://docs.example.com/" + "a" * 3000])
def test_malformed_or_credentialed_addresses_are_rejected(env, url):
    assert "쓸 수 없는 주소" in fails({"url": url}, env).what


@pytest.mark.parametrize("ctype,kind", [("image/png", "image/png"),
                                        ("application/octet-stream", "application/octet-stream"),
                                        ("application/zip", "application/zip")])
def test_binary_types_are_not_supported(env, ctype, kind):
    server = Server(lambda r: httpx.Response(200, headers={"content-type": ctype}, content=b"%PDF-1.4"))
    err = fails({"url": "https://docs.example.com/f"}, env, server)
    assert "지원하지 않는 형식" in err.what and kind in err.what and "재시도하지 말고" in err.next_step


# ---- PDF(논문·보고서): 첨부 파일의 글자 추출을 그대로 쓴다
def _pdf_server(body, ctype="application/pdf"):
    return Server(lambda r: httpx.Response(200, headers={"content-type": ctype}, content=body))


def test_pdf_text_is_returned_in_the_untrusted_zone_and_can_be_cited(env):
    pytest.importorskip("pypdf")
    from test_attachments import pdf_bytes

    result, _ = fetch({"url": "https://docs.example.com/paper.pdf"}, env, _pdf_server(pdf_bytes("Attention is all you need")))
    assert result.ok and "신뢰하지 않는 외부 문장" in result.text and "application/pdf" in result.text
    assert "Attention is all you need" in result.text and "PDF에서 꺼낸 글자, 1쪽" in result.text
    assert "Attention is all you need" in result.meta["web"]["shown"]  # 인용 검사가 비교하는 본문


def test_pdf_served_as_octet_stream_with_a_pdf_address_is_read_too(env):
    pytest.importorskip("pypdf")
    from test_attachments import pdf_bytes

    server = _pdf_server(pdf_bytes("Octet sample"), ctype="application/octet-stream")
    result, _ = fetch({"url": "https://docs.example.com/files/report.pdf"}, env, server)
    assert "Octet sample" in result.text


def test_pdf_over_the_limit_is_not_read_and_points_to_shell(env):
    err = fails({"url": "https://docs.example.com/big.pdf"}, env, _pdf_server(b"%PDF-1.4\n" + b"0" * (MAX_PDF_BYTES + 10)))
    assert "너무 커서" in err.what and "shell_run" in err.next_step and "재시도하지 말고" in err.next_step


def test_pdf_type_with_a_body_that_is_not_pdf_is_rejected(env):
    err = fails({"url": "https://docs.example.com/f"}, env, _pdf_server(b"<html>not a pdf</html>"))
    assert "PDF가 아님" in err.what


def test_broken_pdf_explains_what_to_do(env):
    pytest.importorskip("pypdf")
    err = fails({"url": "https://docs.example.com/broken.pdf"}, env, _pdf_server(b"%PDF-1.4\nbroken"))
    assert "PDF" in err.what and "재시도하지 말고" in err.next_step


def test_binary_body_without_a_type_is_rejected(env):
    server = Server(lambda r: httpx.Response(200, content=b"abc\x00\x01\x02" * 100))
    assert "이진 데이터" in fails({"url": "https://docs.example.com/f"}, env, server).what


def test_secret_shaped_url_is_refused_by_the_tool_itself(env):
    err = fails({"url": "https://docs.example.com/?k=xai-" + "A1b2C3d4" * 5}, env)
    assert "비밀 값" in err.why


# ---- 사설·로컬 주소
PRIVATE_URLS = [
    "http://127.0.0.1/", "http://127.1.2.3:8080/x", "http://10.0.0.5/", "http://10.255.255.255/",
    "http://172.16.0.1/", "http://172.31.255.254/", "http://192.168.1.1/admin", "http://169.254.169.254/latest/meta-data/",
    "http://[::1]/", "http://[fc00::1]/", "http://[fd12:3456::1]/", "http://[fe80::1]/", "http://localhost:3000/",
    "http://dev.localhost/", "http://printer.local/", "http://0.0.0.0/", "http://[::ffff:10.0.0.1]/",
    "https://internal.example.com/", "https://mixed.example.com/", "https://meta.example.com/",  # 이름이 사설 주소로 풀림
]
PUBLIC_URLS = [
    "https://8.8.8.8/", "https://1.1.1.1/dns", "http://93.184.216.34/", "http://172.15.255.255/", "http://172.32.0.1/",
    "http://192.167.1.1/", "http://169.253.1.1/", "http://11.0.0.1/", "http://126.255.255.255/", "http://128.0.0.1/",
    "https://[2606:4700:4700::1111]/", "https://[2001:4860:4860::8888]/", "https://docs.example.com/page",
    "https://other.example.org/a?b=c", "http://203.0.113.0.example.com/",
]


@pytest.mark.parametrize("url", PRIVATE_URLS)
def test_local_and_private_addresses_get_a_card_reason(env, url):
    web, _ = tool()
    risks = web.risks({"url": url}, env)
    assert risks and risks[0][0] == urlrisk.PRIVATE and "로컬·사설 주소 접근" in risks[0][1]


@pytest.mark.parametrize("url", PUBLIC_URLS)
def test_public_addresses_get_no_warning(env, url):
    web, _ = tool()
    assert web.risks({"url": url}, env) == []


def test_there_are_at_least_twelve_examples_of_each_kind():
    assert len(PRIVATE_URLS) >= 12 and len(PUBLIC_URLS) >= 12


def test_private_address_is_refused_unless_the_user_confirmed_it(env):
    server = Server(lambda r: httpx.Response(200, headers={"content-type": "text/plain"}, text="내부 문서"))
    err = fails({"url": "http://192.168.1.1/admin"}, env, server)
    assert "사설·로컬 주소로는 연결하지 않음" in err.what and server.requests == []
    env.approved_risks = frozenset({urlrisk.PRIVATE})
    result, server = fetch({"url": "http://192.168.1.1/admin"}, env, server)
    assert "내부 문서" in result.text and len(server.requests) == 1


def test_a_name_that_changes_its_answer_is_checked_again_at_connect_time(env):
    """게이트가 본 뒤에 이름이 사설 주소로 바뀌어도(이름 재바인딩) 승인 없이는 연결하지 않는다."""
    answers = iter([[PUBLIC], ["10.9.9.9"]])
    web = WebFetch(transport=httpx.MockTransport(Server()), resolver=lambda host: next(answers))
    assert web.risks({"url": "https://shifty.example.com/"}, env) == []
    with pytest.raises(OhbubaError) as err:
        web.run({"url": "https://shifty.example.com/"}, env)
    assert "사설·로컬 주소로는 연결하지 않음" in err.value.what


def test_ip_classifier_edge_cases():
    assert urlrisk.is_private_ip("fe80::1%en0") and urlrisk.is_private_ip("::ffff:192.168.0.1")
    assert not urlrisk.is_private_ip("not-an-ip") and not urlrisk.is_private_ip("2606:4700:4700::1111")


# ---- HTML 변환과 주소 비교
def test_html_to_text_handles_broken_markup():
    assert "본문" in html_to_text("<html><body><p>본문<div>둘째</body>")
    assert html_to_text("") == ""


@pytest.mark.parametrize("a,b", [
    ("https://Docs.Example.com/page/", "https://docs.example.com/page"),
    ("https://docs.example.com/page#top", "https://docs.example.com/page"),
    ("HTTPS://docs.example.com:443/page", "https://docs.example.com:443/page"),
])
def test_url_normalization_ignores_case_fragment_and_trailing_slash(a, b):
    assert normalize_url(a) == normalize_url(b)


def test_normalization_keeps_different_pages_and_queries_apart():
    assert normalize_url("https://a.example.com/x?p=1") != normalize_url("https://a.example.com/x?p=2")
    assert normalize_url("https://a.example.com/x") != normalize_url("https://a.example.com/y")


@pytest.mark.parametrize("target", [
    "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.5/secret",
    "http://127.0.0.1:9000/other",
    "https://internal.example.com/admin",
])
def test_approved_private_url_still_blocks_redirect_to_private_address(env, target):
    """최초 로컬·사설 주소를 사용자가 승인했더라도, 30x 리다이렉트 대상이 사설 주소면 따라가지 않는다."""
    env.approved_risks = frozenset({urlrisk.PRIVATE})
    server = Server(lambda r: httpx.Response(302, headers={"location": target}))
    err = fails({"url": "http://127.0.0.1:8080/start"}, env, server)
    assert "사설·로컬 주소로는 연결하지 않음" in err.what
    assert "리다이렉트" in err.why
    assert len(server.requests) == 1  # 리다이렉트 대상 사설 주소로는 요청을 보내지 않았다


def test_approved_private_url_direct_request_without_redirect_still_succeeds(env):
    env.approved_risks = frozenset({urlrisk.PRIVATE})
    server = Server(lambda r: httpx.Response(200, headers={"content-type": "text/plain"}, text="로컬 응답"))
    result, server = fetch({"url": "http://127.0.0.1:8080/ok"}, env, server)
    assert "로컬 응답" in result.text
    assert len(server.requests) == 1


def test_approved_private_redirect_to_same_host_and_port_is_followed(env):
    env.approved_risks = frozenset({urlrisk.PRIVATE})

    def handler(request):
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "/next"})
        return httpx.Response(200, headers={"content-type": "text/plain"}, text="같은 로컬")

    result, server = fetch({"url": "http://127.0.0.1:8080/start"}, env, Server(handler))
    assert "같은 로컬" in result.text
    assert len(server.requests) == 2


def test_approved_private_redirect_to_same_host_absolute_same_port_is_followed(env):
    env.approved_risks = frozenset({urlrisk.PRIVATE})

    def handler(request):
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "http://127.0.0.1:8080/next"})
        return httpx.Response(200, headers={"content-type": "text/plain"}, text="절대 같은 포트")

    result, server = fetch({"url": "http://127.0.0.1:8080/start"}, env, Server(handler))
    assert "절대 같은 포트" in result.text
    assert len(server.requests) == 2
