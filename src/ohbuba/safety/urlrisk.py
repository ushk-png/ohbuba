"""웹 주소 판정: 로컬·사설 주소, 내 컴퓨터 내용이 주소에 실려 나가는지, 비밀 값 모양.

이름이 아니라 연결 직전에 확인한 IP로 판단한다(이름이 사설 주소로 풀리는 경우도 잡기 위해).
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import math
import re
import socket
from collections.abc import Callable
from urllib.parse import unquote, unquote_plus, urlsplit

Resolver = Callable[[str], list[str]]  # 호스트 이름 → IP 문자열 목록

PRIVATE = "private_address"


def system_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """IPv6 주소 안에 실린 IPv4(매핑 ::ffff:a.b.c.d, NAT64 64:ff9b::/96, 6to4 2002::/16, 옛 호환 ::a.b.c.d)."""
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip in _NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    if ip.sixtofour is not None:
        return ip.sixtofour
    if 1 < int(ip) < 2 ** 32:  # ::127.0.0.1 같은 옛 IPv4 호환 주소(::와 ::1은 아래에서 따로 잡힌다)
        return ipaddress.IPv4Address(int(ip))
    return None


def is_private_ip(text: str) -> bool:
    """공용 인터넷 주소가 아니면 참. 루프백·사설·링크 로컬(클라우드 메타데이터 169.254.0.0/16)·미지정에 더해
    CGNAT(100.64.0.0/10, Tailscale 망)·문서용·멀티캐스트도 안쪽으로 보고, IPv6에 실린 IPv4는 풀어서 다시 본다(점검 A S8)."""
    try:
        ip = ipaddress.ip_address(text.split("%", 1)[0])  # 범위 지정자(fe80::1%en0) 제거
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        inner = _embedded_ipv4(ip)
        if inner is not None:
            ip = inner
    return bool(not ip.is_global or ip.is_multicast or ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_unspecified)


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


# ------------------------------------------------------------------ 인코딩한 값(점검 A S3)
OPAQUE_MIN_CHARS = 40  # 이보다 긴 무작위 모양의 값은 인코딩한 내용일 수 있어 확인한다
OPAQUE_MIN_BITS = 4.2  # 글자당 정보량(섀넌 엔트로피). hex(최대 4)와 보통 낱말은 이보다 낮다
_B64 = re.compile(r"[A-Za-z0-9+/_-]{8,}={0,2}")
_HEX = re.compile(r"(?:[0-9a-fA-F]{2}){4,}")


def _values(url: str) -> list[str]:
    """주소에서 서버로 가는 값: 호스트 이름의 앞 조각(낱개와 앞에서부터 이어 붙인 것), 경로 조각, 쿼리의 이름과 값."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return []
    labels = host.split(".")[:-2]
    values = [*labels, *("".join(labels[:k]) for k in range(2, len(labels) + 1))]  # 여러 조각에 나눠 실은 값
    values += [unquote(seg) for seg in parts.path.split("/")]
    for pair in parts.query.split("&"):
        name, _, value = pair.partition("=")
        values += [unquote_plus(name), unquote_plus(value)]
    return [v for v in dict.fromkeys(values) if v]


def _text(data: bytes) -> str | None:
    """사람이 읽는 글자로 풀리면 그 글자(끝에서 잘린 여러 바이트 글자는 허용), 아니면 None."""
    text = data.decode("utf-8", errors="replace")
    good = sum(ch != "\ufffd" and (ch.isprintable() or ch in "\n\r\t") for ch in text)
    return text if text and good / len(text) >= 0.9 else None


def decoded_values(url: str) -> list[str]:
    """주소의 값을 base64·base64url·hex·퍼센트 인코딩으로 풀어 본 글자들(풀리지 않거나 글자가 아니면 뺀다)."""
    out: list[str] = []
    for value in _values(url):
        for v in dict.fromkeys((value, unquote_plus(value))):
            texts = [v] if v != value else []  # 퍼센트 인코딩을 한 번 더 푼 글자
            if _HEX.fullmatch(v):
                texts.append(_text(bytes.fromhex(v)))
            if _B64.fullmatch(v):
                std = v.rstrip("=").replace("-", "+").replace("_", "/")
                try:
                    texts.append(_text(base64.b64decode(std + "=" * (-len(std) % 4), validate=True)))
                except (binascii.Error, ValueError):
                    pass
            out += [t for t in texts if t and t not in out]
    return out


def _bits(text: str) -> float:
    counts = {ch: text.count(ch) for ch in set(text)}
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())


def opaque_values(url: str) -> list[str]:
    """길고(40자 이상) 무작위해 보이는 값: 대문자·소문자·숫자가 섞이고 글자당 정보량이 높다. 보통 낱말·hex 해시는 빠진다."""
    out = []
    for v in _values(url):
        if len(v) >= OPAQUE_MIN_CHARS and not any(ch.isspace() for ch in v) and any(ch.isupper() for ch in v) \
                and any(ch.islower() for ch in v) and any(ch.isdigit() for ch in v) and _bits(v) >= OPAQUE_MIN_BITS:
            out.append(v)
    return out
