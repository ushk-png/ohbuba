"""이미지 검사: 크기 읽기와 메타데이터(위치 등) 제거. 모델에는 메타데이터를 뺀 바이트만 보낸다."""

from __future__ import annotations

import struct

PNG_KEEP = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS", b"gAMA", b"cHRM", b"sRGB", b"iCCP", b"sBIT"}
JPEG_KEEP_APP = {0xE0, 0xEE}  # JFIF, Adobe(색 변환)만 남기고 EXIF(E1), XMP, IPTC(ED), 설명(FE)은 뺀다


def dimensions(data: bytes, ext: str) -> tuple[int, int] | None:
    try:
        if ext == "png" and data[:8] == b"\x89PNG\r\n\x1a\n":
            return struct.unpack(">II", data[16:24])
        if ext == "gif":
            return struct.unpack("<HH", data[6:10])
        if ext in ("jpg", "jpeg"):
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                length = struct.unpack(">H", data[i + 2:i + 4])[0]
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    h, w = struct.unpack(">HH", data[i + 5:i + 9])
                    return w, h
                i += 2 + length
        if ext == "webp" and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            tag = data[12:16]
            if tag == b"VP8X":
                return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
            if tag == b"VP8L":
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if tag == b"VP8 ":
                return struct.unpack("<HH", data[26:30])[0] & 0x3FFF, struct.unpack("<HH", data[26:30])[1] & 0x3FFF
    except (struct.error, IndexError):
        return None
    return None


def strip_metadata(data: bytes, ext: str) -> bytes:
    """EXIF, XMP, 설명, 시각 같은 메타데이터를 뺀 이미지. 모르는 구조면 ValueError(보내지 않는다)."""
    if ext in ("jpg", "jpeg"):
        return _strip_jpeg(data)
    if ext == "png":
        return _strip_png(data)
    if ext == "webp":
        return _strip_webp(data)
    raise ValueError(f"메타데이터를 뺄 수 없는 형식: {ext}")


def _strip_jpeg(data: bytes) -> bytes:
    if data[:2] != b"\xff\xd8":
        raise ValueError("JPEG가 아님")
    out = bytearray(b"\xff\xd8")
    i = 2
    while i < len(data):
        if data[i] != 0xFF:
            raise ValueError("JPEG 구조 오류")
        marker = data[i + 1]
        if marker == 0xDA:  # 스캔 시작: 이후는 압축 데이터라 그대로 복사
            out += data[i:]
            return bytes(out)
        if marker == 0xD9:
            out += data[i:i + 2]
            return bytes(out)
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        segment = data[i:i + 2 + length]
        is_app = 0xE0 <= marker <= 0xEF
        if marker == 0xFE or (is_app and marker not in JPEG_KEEP_APP):
            pass  # 버림
        else:
            out += segment
        i += 2 + length
    raise ValueError("JPEG 끝이 없음")


def _strip_png(data: bytes) -> bytes:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("PNG가 아님")
    out = bytearray(data[:8])
    i = 8
    while i + 8 <= len(data):
        length = struct.unpack(">I", data[i:i + 4])[0]
        kind = data[i + 4:i + 8]
        chunk = data[i:i + 12 + length]
        if kind in PNG_KEEP:
            out += chunk
        i += 12 + length
        if kind == b"IEND":
            return bytes(out)
    raise ValueError("PNG 끝이 없음")


def _strip_webp(data: bytes) -> bytes:
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("WebP가 아님")
    body = bytearray()
    i = 12
    while i + 8 <= len(data):
        tag = data[i:i + 4]
        size = struct.unpack("<I", data[i + 4:i + 8])[0]
        padded = size + (size & 1)
        chunk = bytearray(data[i:i + 8 + padded])
        if tag in (b"EXIF", b"XMP "):
            pass
        else:
            if tag == b"VP8X":
                chunk[8] &= ~(0x08 | 0x04) & 0xFF  # EXIF, XMP 표시 끄기
            body += chunk
        i += 8 + padded
    return b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WEBP" + bytes(body)
