"""웹 주소 판정: 로컬·사설 주소, 내 컴퓨터 내용이 주소에 실려 나가는지, 비밀 값 모양.

이름이 아니라 연결 직전에 확인한 IP로 판단한다(이름이 사설 주소로 풀리는 경우도 잡기 위해).
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from urllib.parse import unquote_plus, urlsplit

Resolver = Callable[[str], list[str]]  # 호스트 이름 → IP 문자열 목록

PRIVATE = "private_address"


def system_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def is_private_ip(text: str) -> bool:
    """루프백, 사설, 링크 로컬(클라우드 메타데이터 169.254.0.0/16 포함), 미지정, IPv6 사설 대역."""
    try:
        ip = ipaddress.ip_address(text.split("%", 1)[0])  # 범위 지정자(fe80::1%en0) 제거
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified)


def split_host(url: str) -> tuple[str, int | None] | None:
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None
    if not host:
        return None
    return host.rstrip(".").lower(), port


def private_reason(url: str, resolver: Resolver) -> str | None:
    """사설·로컬 주소면 이유 문장, 아니면 None. 이름이 풀리지 않으면 None(연결 단계에서 오류가 난다)."""
    parsed = split_host(url)
    if parsed is None:
        return None
    host, _port = parsed
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return f"로컬 이름입니다: {host}"
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        try:
            addresses = resolver(host)
        except OSError:
            return None
    bad = [a for a in addresses if is_private_ip(a)]
    if not bad:
        return None
    if bad == [host]:
        return f"사설·로컬 주소입니다: {host}"
    return f"이름 {host}이(가) 사설·로컬 주소 {', '.join(bad)}(으)로 풀립니다"


def decoded(text: str) -> str:
    """주소나 검색어를 사람이 읽는 글자로(퍼센트 인코딩, + 풀기). 파일 내용과 비교하기 위해 쓴다."""
    return unquote_plus(text)
