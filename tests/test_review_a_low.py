"""점검 A 낮음(보안·판정 묶음). 가짜 모델·임시 HOME만 쓴다."""

from __future__ import annotations

import pytest


# ------------------------------------------------------------------ S8 안쪽 주소 판정
@pytest.mark.parametrize("address", [
    "100.100.100.100",  # CGNAT·Tailscale
    "224.0.0.1", "ff02::1",  # 멀티캐스트
    "192.0.2.1", "2001:db8::1",  # 문서용
    "64:ff9b::7f00:1",  # NAT64에 실린 127.0.0.1
    "::127.0.0.1",  # 옛 IPv4 호환
    "2002:7f00:1::1",  # 6to4에 실린 127.0.0.1
    "::ffff:10.0.0.1", "127.0.0.1", "::1", "169.254.169.254", "fe80::1%en0",
])
def test_inner_addresses_are_private(address):
    from ohbuba.safety.urlrisk import is_private_ip

    assert is_private_ip(address) is True


@pytest.mark.parametrize("address", ["8.8.8.8", "1.1.1.1", "2001:4860:4860::8888", "64:ff9b::808:808"])
def test_public_addresses_are_not_private(address):
    from ohbuba.safety.urlrisk import is_private_ip

    assert is_private_ip(address) is False


# ------------------------------------------------------------------ S11 링크 라벨 뒤의 주소
def test_links_show_their_host_and_flag_long_queries():
    from ohbuba.gateway.web.markdown import to_html

    out = to_html("[자세히 보기](https://docs.example.com/a?b=1)")
    assert '>자세히 보기</a><span class="link-host"> (docs.example.com)</span>' in out
    long = to_html("[자세히](https://evil.example/x?d=" + "A" * 100 + ")")
    assert "(evil.example · 긴 주소)" in long


# ------------------------------------------------------------------ 낮음 21 상대 경로는 작업 폴더 기준
def test_relative_read_is_judged_against_the_workspace_not_the_process_folder(tmp_path, monkeypatch, ohbuba_home):
    """프로그램을 ~/.ohbuba에서 실행했어도, 작업 폴더의 app/config.yaml 읽기는 OhBuba 설정 읽기가 아니다."""
    from fakes import ScriptedApprover, make_rig
    from ohbuba.models.fake import text_response, tool_response

    ohbuba_home.mkdir(parents=True, exist_ok=True)
    (tmp_path / "ws" / "app").mkdir(parents=True)
    (tmp_path / "ws" / "app" / "config.yaml").write_text("app: 1\n", encoding="utf-8")
    monkeypatch.chdir(ohbuba_home)
    approver = ScriptedApprover(False)
    rig = make_rig(tmp_path, [tool_response(("files_read", {"path": "app/config.yaml"})), text_response("읽었습니다")],
                   approver=approver)
    rig.kernel.handle("app/config.yaml 읽어 줘")
    assert approver.cards == []
    protected = [r["detail"] for r in rig.audit.rows("warning") if str(r["detail"]).startswith("protected:")]
    assert protected == []  # 보호 항목(OhBuba 설정 파일)으로 보지 않았다


# ------------------------------------------------------------------ 낮음 24 찾을 낱말은 경로가 아니다
@pytest.mark.parametrize("command,flagged", [
    ("grep -r credentials .", False),  # 낱말을 찾을 뿐
    ("rg -n credentials src", False),
    ("grep -rn password credentials.json", True),  # 파일로 읽는다
    ("cat credentials", True),
    ("rg credentials ~/.aws", True),
    ("grep -e x credentials", True),  # -e로 낱말을 따로 주면 나머지는 경로
    ("grep -A 3 credentials .", True),  # 값 있는 옵션은 알 수 없어 안전한 쪽(카드)
])
def test_search_pattern_word_is_not_a_sensitive_path(command, flagged):
    from ohbuba.safety.shellrisk import assess

    risks = assess(command, shell="posix", workspace="/tmp/ws", home="/home/u")
    assert any(r.category == "sensitive_read" for r in risks) is flagged
