"""글자 추출. 파일을 실행하지 않고 읽기만 한다(zip 폭탄 방지 한도, XML은 DOCTYPE 거절)."""

from __future__ import annotations

import io
import re
import time
import zipfile
import zlib
from xml.etree import ElementTree as ET
from xml.parsers import expat

from ohbuba.attachments.errors import AttachmentError

MAX_UNZIPPED = 50 * 1024 * 1024  # 압축을 풀었을 때 합계 한도
MAX_ENTRIES = 2000
PDF_SECONDS = 120  # PDF 글자 추출 시간 상한(쪽 사이에서 본다). 한 메시지 5개면 최대 10분
_CHUNK = 64 * 1024
_UNSAFE_XML = "안전하지 않은 XML이 들어 있어 받지 않습니다."
_NS_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_NS_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _zip(data: bytes) -> zipfile.ZipFile:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise AttachmentError("파일이 손상되었거나 형식이 맞지 않습니다.") from exc
    infos = z.infolist()
    if len(infos) > MAX_ENTRIES or sum(i.file_size for i in infos) > MAX_UNZIPPED:
        raise AttachmentError("압축을 풀면 너무 큰 파일이라 받지 않습니다.")
    # bzip2·lzma는 zipfile이 한 번에 푸는 양을 제한하지 않는다. 오피스 파일은 저장·deflate만 쓴다
    if any(i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) for i in infos):
        raise AttachmentError("지원하지 않는 방식으로 압축한 파일이라 받지 않습니다.")
    return z


def _read(z: zipfile.ZipFile, name: str, used: list[int]) -> bytes:
    """조금씩 풀어 읽는다. used[0]은 이 파일에서 지금까지 푼 바이트(같은 항목을 다시 읽어도 더한다)."""
    chunks = []
    try:
        with z.open(name) as f:
            while chunk := f.read(_CHUNK):
                used[0] += len(chunk)
                if used[0] > MAX_UNZIPPED:
                    raise AttachmentError("압축을 풀면 너무 큰 파일이라 받지 않습니다.")
                chunks.append(chunk)
    except (zipfile.BadZipFile, zlib.error) as exc:  # 적힌 크기·검사값이 실제와 다르다
        raise AttachmentError("파일이 손상되었거나 형식이 맞지 않습니다.") from exc
    return b"".join(chunks)


def _refuse_dtd(*_: object) -> None:
    raise AttachmentError(_UNSAFE_XML)


def _xml(z: zipfile.ZipFile, name: str, used: list[int]) -> ET.Element | None:
    try:
        raw = _read(z, name, used)
    except KeyError:
        return None
    checker = expat.ParserCreate()
    checker.StartDoctypeDeclHandler = _refuse_dtd  # 파서가 보므로 위치·인코딩과 관계없다. ENTITY 선언은 DOCTYPE 안에만 있다
    try:
        checker.Parse(raw, True)
        return ET.fromstring(raw)
    except (ET.ParseError, expat.ExpatError, ValueError, LookupError) as exc:  # 뒤의 둘: 모르는 인코딩
        raise AttachmentError("파일 내용을 읽지 못했습니다.") from exc


def text_file(data: bytes) -> tuple[str, str]:
    if b"\x00" in data[:8192]:
        raise AttachmentError("글 파일이 아닙니다(이진 데이터가 들어 있음).")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = data.decode("cp949")  # 윈도 메모장 등이 저장한 한글 파일
        except UnicodeDecodeError:
            text = data.decode("utf-8", errors="replace")
    text = text.replace("\r\n", "\n")
    return text, f"{text.count(chr(10)) + 1}줄"


def docx(data: bytes) -> tuple[str, str]:
    """본문, 표, 머리글·바닥글의 글자만. 삽입된 개체와 외부 링크는 따라가지 않는다."""
    z, used = _zip(data), [0]
    root = _xml(z, "word/document.xml", used)
    if root is None:
        raise AttachmentError("docx 형식이 아닙니다.")
    paragraphs = []
    for part in [root] + [r for n in sorted(z.namelist()) if re.fullmatch(r"word/(header|footer)\d+\.xml", n)
                          if (r := _xml(z, n, used)) is not None]:
        for p in part.iter(f"{_NS_W}p"):
            paragraphs.append("".join(t.text or "" for t in p.iter(f"{_NS_W}t")))
    tables = len(list(root.iter(f"{_NS_W}tbl")))
    return "\n".join(paragraphs), f"문단 {len(paragraphs)}개, 표 {tables}개"


def xlsx(data: bytes) -> tuple[str, str]:
    z, used = _zip(data), [0]
    shared: list[str] = []
    sroot = _xml(z, "xl/sharedStrings.xml", used)
    if sroot is not None:
        for si in sroot.iter(f"{_NS_S}si"):
            shared.append("".join(t.text or "" for t in si.iter(f"{_NS_S}t")))
    sheets = sorted(n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
    if not sheets:
        raise AttachmentError("xlsx 형식이 아닙니다.")
    out: list[str] = []
    for idx, name in enumerate(sheets, 1):
        root = _xml(z, name, used)
        out.append(f"## 시트 {idx}")
        if root is None:
            continue
        for row in root.iter(f"{_NS_S}row"):
            cells = []
            for c in row.iter(f"{_NS_S}c"):
                v = c.find(f"{_NS_S}v")
                is_ = c.find(f"{_NS_S}is")
                if c.get("t") == "s" and v is not None and (v.text or "").isdigit() and int(v.text) < len(shared):
                    cells.append(shared[int(v.text)])
                elif is_ is not None:
                    cells.append("".join(t.text or "" for t in is_.iter(f"{_NS_S}t")))
                else:
                    cells.append(v.text or "" if v is not None else "")
            out.append("\t".join(cells))
    return "\n".join(out), f"시트 {len(sheets)}개"


def pdf(data: bytes) -> tuple[str, str]:
    try:
        from pypdf import PdfReader  # 선택 의존성(attachments 묶음)
    except ImportError as exc:
        raise AttachmentError("PDF 글자 추출 도구(pypdf)가 설치되어 있지 않습니다. `pip install ohbuba[attachments]`") from exc
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise AttachmentError("암호가 걸린 PDF는 읽지 않습니다.")
        total, pages = len(reader.pages), []
        deadline = time.monotonic() + PDF_SECONDS
        for page in reader.pages:
            if time.monotonic() > deadline:
                break
            pages.append(page.extract_text() or "")
        text = "\n\n".join(pages)
        summary = f"{total}쪽" if len(pages) == total else f"{total}쪽 중 앞 {len(pages)}쪽만 읽음(시간 상한)"
        if not text.strip():
            return "", f"{summary}, 글자 없음(스캔본일 수 있음. 글자 인식은 하지 않음)"
        return text, summary
    except AttachmentError:
        raise
    except Exception as exc:  # 손상된 PDF
        raise AttachmentError("PDF를 읽지 못했습니다.") from exc
