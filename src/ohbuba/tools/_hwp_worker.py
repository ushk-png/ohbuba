"""한글(.hwp, .hwpx) 문서 텍스트 추출 자식 프로세스(2F-12 후속).

본체(doc_read)가 `sys.executable -I <이 파일> <경로>`로 띄운다. 표준 라이브러리와 rhwp만 쓰고
ohbuba는 import하지 않는다. 주어진 파일 하나를 읽기만 하고, 표준 출력에 JSON 객체 하나를 UTF-8로 낸다.
rhwp에서는 문서 열기(rhwp.parse)와 텍스트 추출(extract_text)만 쓴다.
"""

from __future__ import annotations

import json
import os
import struct
import sys

_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_HWP3_MAGIC = b"HWP Document File V3"
_HWP_SIGNATURE = b"HWP Document File"
_FREESECT = 0xFFFFFFFF
_ENDOFCHAIN = 0xFFFFFFFE
_MAX_CHAIN = 1 << 20

# FileHeader 속성 비트(HWP 5.0 파일 형식)
_FLAG_PASSWORD = 0x02
_FLAG_DISTRIBUTION = 0x04
_FLAG_DRM = 0x10
_FLAG_PUBLIC_KEY = 0x100


def _emit(obj: dict) -> None:
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    view = memoryview(data)
    while view:
        written = os.write(1, view)  # 자식의 표준 출력(부모가 파이프로 받는다)
        view = view[written:]


def _fail(code: str, error: str) -> int:
    _emit({"ok": False, "code": code, "error": error})
    return 0


# ------------------------------------------------------------------ OLE(CFB) 안의 FileHeader 속성
def _cfb_stream(data: bytes, want: str) -> bytes | None:
    """OLE 복합 문서에서 이름이 want인 스트림을 꺼낸다. 구조가 이상하면 None."""
    if len(data) < 512 or not data.startswith(_OLE_MAGIC):
        return None
    try:
        ssz = 1 << struct.unpack_from("<H", data, 30)[0]
        mssz = 1 << struct.unpack_from("<H", data, 32)[0]
        n_fat = struct.unpack_from("<I", data, 44)[0]
        dir_start = struct.unpack_from("<I", data, 48)[0]
        mini_cutoff = struct.unpack_from("<I", data, 56)[0]
        minifat_start = struct.unpack_from("<I", data, 60)[0]
        difat_start = struct.unpack_from("<I", data, 68)[0]
        n_difat = struct.unpack_from("<I", data, 72)[0]
        if ssz not in (512, 4096) or mssz > ssz or len(data) < 512 + ssz:
            return None

        def sec(i: int) -> bytes:
            off = 512 + i * ssz
            return data[off:off + ssz]

        difat = [x for x in struct.unpack_from("<109I", data, 76)]
        nxt = difat_start
        seen_difat: set[int] = set()
        for _ in range(min(n_difat, _MAX_CHAIN)):
            if nxt >= _ENDOFCHAIN or nxt in seen_difat:
                break
            seen_difat.add(nxt)
            ents = struct.unpack_from(f"<{ssz // 4}I", sec(nxt))
            difat += list(ents[:-1])
            nxt = ents[-1]
        fat: list[int] = []
        for f in difat[:n_fat]:
            if f >= _ENDOFCHAIN:
                continue
            fat += list(struct.unpack_from(f"<{ssz // 4}I", sec(f)))

        def chain(start: int, table: list[int]) -> list[int]:
            out: list[int] = []
            i = start
            seen: set[int] = set()
            while i < _ENDOFCHAIN and i not in seen and i < len(table) and len(out) < _MAX_CHAIN:
                seen.add(i)
                out.append(i)
                i = table[i]
            return out

        dirdata = b"".join(sec(i) for i in chain(dir_start, fat))
        entries = []
        for off in range(0, len(dirdata) - 127, 128):
            e = dirdata[off:off + 128]
            nlen = struct.unpack_from("<H", e, 64)[0]
            name = e[:max(0, min(nlen, 64) - 2)].decode("utf-16-le", "replace")
            entries.append((name, e[66], struct.unpack_from("<I", e, 116)[0], struct.unpack_from("<Q", e, 120)[0]))
        if not entries:
            return None
        root = entries[0]
        ministream = b"".join(sec(i) for i in chain(root[2], fat))
        minifat: list[int] = []
        if minifat_start < _ENDOFCHAIN:
            md = b"".join(sec(i) for i in chain(minifat_start, fat))
            minifat = list(struct.unpack_from(f"<{len(md) // 4}I", md))
        for name, typ, start, size in entries:
            if typ != 2 or name != want:
                continue
            if size < mini_cutoff:
                body = b"".join(ministream[i * mssz:(i + 1) * mssz] for i in chain(start, minifat))
            else:
                body = b"".join(sec(i) for i in chain(start, fat))
            return body[:size]
    except (struct.error, IndexError, ValueError, OverflowError):
        return None
    return None


def _hwp5_flags(data: bytes) -> int | None:
    header = _cfb_stream(data, "FileHeader")
    if header is None:
        # 구조를 못 읽으면 파일 안에서 FileHeader 서명을 찾아 본다(속성 위치는 서명 뒤 36바이트).
        idx = data.find(_HWP_SIGNATURE + b"\x00")
        if idx < 0 or len(data) < idx + 40:
            return None
        header = data[idx:idx + 40]
    if len(header) < 40 or not header.startswith(_HWP_SIGNATURE):
        return None
    return struct.unpack_from("<I", header, 36)[0]


# ------------------------------------------------------------------ rhwp 불러오기
def _import_rhwp():
    try:
        import rhwp  # noqa: PLC0415
        return rhwp
    except ImportError as exc:
        if isinstance(exc, ModuleNotFoundError) and (exc.name or "").split(".")[0] == "rhwp":
            raise
        msg = str(exc)
        if sys.platform.startswith("linux") and ("FT_Palette_Data_Get" in msg or "libfreetype" in msg or "freetype" in msg):
            import ctypes
            import ctypes.util

            names = ["libfreetype.so.6"]
            found = ctypes.util.find_library("freetype")
            if found and found not in names:
                names.append(found)
            for name in names:
                try:
                    ctypes.CDLL(name, mode=ctypes.RTLD_GLOBAL)
                    break
                except OSError:
                    continue
            import rhwp  # noqa: PLC0415
            return rhwp
        raise


def _classify(message: str, *, distribution: bool) -> tuple[str, str]:
    low = message.lower()
    if distribution or "distribute_doc_data" in low or "배포" in message:
        return "distribution", message
    if "암호" in message or "encrypt" in low or "password" in low or "decrypt" in low:
        return "encrypted", message
    if "drm" in low:
        return "drm", message
    if "unsupported_file_format" in low or "지원하지 않는 포맷" in message:
        return "unsupported", message
    return "parse_error", message


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        return _fail("usage", "파일 경로 하나가 필요합니다")
    path = argv[1]
    try:
        with open(path, "rb") as fh:
            head = fh.read(32)
            fh.seek(0)
            data = fh.read() if head.startswith(_OLE_MAGIC) else b""
    except OSError as exc:
        return _fail("io_error", f"파일을 열 수 없습니다: {exc.__class__.__name__}")

    distribution = False
    if head.startswith(_OLE_MAGIC):
        flags = _hwp5_flags(data)
        if flags is not None:
            if flags & (_FLAG_PASSWORD | _FLAG_PUBLIC_KEY):
                return _fail("encrypted", "암호화된 한글 문서입니다")
            if flags & _FLAG_DRM:
                return _fail("drm", "DRM으로 보호된 한글 문서입니다")
            distribution = bool(flags & _FLAG_DISTRIBUTION)

    try:
        rhwp = _import_rhwp()
    except ModuleNotFoundError:
        return _fail("not_installed", "rhwp-python이 설치되어 있지 않습니다")
    except Exception as exc:  # 불러오기 실패(환경 문제)는 파서 환경 오류로 알린다
        return _fail("import_error", f"{exc.__class__.__name__}: {str(exc)[:200]}")

    try:
        doc = rhwp.parse(path)
        text = doc.extract_text()
        paragraphs = int(getattr(doc, "paragraph_count", 0) or 0)
        sections = int(getattr(doc, "section_count", 0) or 0)
    except BaseException as exc:  # 파서 패닉 등도 본체로 넘기지 않고 오류로 알린다
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        code, msg = _classify(str(exc), distribution=distribution)
        return _fail(code, f"{exc.__class__.__name__}: {msg[:300]}")

    if not isinstance(text, str):
        return _fail("parse_error", "텍스트 추출 결과가 문자열이 아닙니다")
    _emit({
        "ok": True,
        "text": text,
        "paragraph_count": paragraphs,
        "section_count": sections,
        "distribution": distribution,
        "hwp3": head.startswith(_HWP3_MAGIC),
    })
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
