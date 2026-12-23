"""PDF, Word(.docx), Excel(.xlsx) 문서 읽기 자식 프로세스(2F-33).

본체(doc_read)가 격리 모드(-I)로 이 파일을 형식, 경로, 옵션 JSON 인자와 함께 띄운다. 표준 라이브러리와
해당 형식의 라이브러리(pypdf, python-docx, openpyxl)만 쓰고 ohbuba는 import하지 않는다.
본체는 읽기 판정과 사전 검사(크기, 확장자·내용 위장, 매크로·구형·암호 Office, 압축 폭탄)를 먼저 끝낸다.
주어진 파일 하나를 읽기만 하고, 표준 출력에 JSON 객체 하나를 UTF-8로 낸다.
성공: {"ok": true, "body": 본문, "meta": 머리말 부가 정보}
거부·실패: {"ok": false, "what": ..., "why": ..., "next": ...} (본체가 같은 문구의 ToolError로 되살린다)
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import sys
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

_FORMATS = ("pdf", "docx", "xlsx")
# 상한 인자의 허용 범위(본체 DocLimits 기본값보다 넉넉하게 잡되 터무니없는 값은 거부한다)
_MAX_LIMIT_INT = 1_000_000_000
_MAX_TIMEOUT_SEC = 86_400.0


class ToolError(Exception):
    """본체의 ToolError와 같은 세 부분(무엇이, 왜, 다음에)을 담는다. 본체로 JSON으로 전달한다."""

    def __init__(self, what: str, why: str, next_step: str) -> None:
        super().__init__(what)
        self.what = what
        self.why = why
        self.next_step = next_step


# ---- 초기 상한값(설정으로 재정의 가능) ----
DEFAULT_MAX_FILE_BYTES = 20 * 1024 * 1024  # 20 MB
DEFAULT_MAX_PDF_PAGES = 200
DEFAULT_MAX_EXCEL_CELLS = 50_000  # 시트당
DEFAULT_MAX_ZIP_UNCOMPRESSED_BYTES = 100 * 1024 * 1024  # 100 MB (압축 폭탄 대비)
DEFAULT_TIMEOUT_SEC = 30.0
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_MAGIC = b"PK\x03\x04"
_CHUNK_SIZE = 65_536
_SCANNED_MIN_CHARS = 10
_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_SS_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"






@dataclass(frozen=True)
class DocLimits:
    """문서 읽기 도구 초기 상한값."""

    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES
    max_pdf_pages: int = DEFAULT_MAX_PDF_PAGES
    max_excel_cells: int = DEFAULT_MAX_EXCEL_CELLS
    max_zip_uncompressed_bytes: int = DEFAULT_MAX_ZIP_UNCOMPRESSED_BYTES
    timeout_sec: float = DEFAULT_TIMEOUT_SEC


def _check_deadline(deadline: float, shown: str, timeout_sec: float) -> None:
    if time.monotonic() > deadline:
        raise ToolError(
            f"문서 읽기 시간 초과({timeout_sec:g}초): {shown}",
            "문서를 읽는 데 허용된 시간을 넘었습니다.",
            "재시도하지 말고, 쪽 범위(pages)나 시트·행 범위(sheet, rows)를 줄여 다시 요청하세요.",
        )



def _format_mb(n_bytes: int) -> str:
    mb = n_bytes / (1024 * 1024)
    return f"{mb:.1f}MB" if mb >= 0.1 else f"{n_bytes:,}바이트"



def _parse_range_list(spec: str, *, total: int, label: str, param: str) -> list[int]:
    """'1-5', '3', '1,3-5' 형태를 1-based 정렬 중복 제거 목록으로 바꾼다."""
    raw = spec.strip()
    if not raw:
        raise ToolError(f"{param} 값이 비어 있음", f"{label} 범위가 비어 있습니다.", f'예: {param}="1-5"')
    result: list[int] = []
    seen: set[int] = set()
    for part in raw.split(","):
        item = part.strip()
        m = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?", item)
        if not m:
            raise ToolError(
                f"{param} 형식이 올바르지 않음: {item}",
                f"{label} 범위는 숫자 또는 '시작-끝' 형식(쉼표 구분 가능)이어야 합니다.",
                f'예: {param}="1-5" 또는 {param}="1,3"',
            )
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) is not None else start
        if start < 1 or end < start:
            raise ToolError(
                f"{param} 범위가 잘못됨: {item}",
                f"시작({start})은 1 이상이고 끝({end})은 시작 이상이어야 합니다.",
                f'1~{total} 사이에서 {param}="1-{min(5, total)}"처럼 지정하세요.',
            )
        if end > total:
            raise ToolError(
                f"{param}이 전체 {label} 수를 넘음: {item}",
                f"이 문서는 전체 {total}{label}인데 {end}{label}을 요청했습니다.",
                f"1~{total} 범위로 다시 지정하세요.",
            )
        for num in range(start, end + 1):
            if num not in seen:
                seen.add(num)
                result.append(num)
    return result


def _parse_single_row_range(spec: str) -> tuple[int, int]:
    """Excel rows 인자('1-50' 또는 '10')를 (min_row, max_row)로 바꾼다."""
    raw = spec.strip()
    m = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?", raw)
    if not m:
        raise ToolError(
            f"rows 형식이 올바르지 않음: {spec}",
            "rows는 '시작-끝' 또는 단일 행 번호여야 합니다.",
            '예: rows="1-50" 또는 rows="10"',
        )
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) is not None else start
    if start < 1 or end < start:
        raise ToolError(
            f"rows 범위가 잘못됨: {spec}",
            f"시작 행({start})은 1 이상이고 끝 행({end})은 시작 이상이어야 합니다.",
            '예: rows="1-50"',
        )
    return start, end


def _safe_xml_root(xml_bytes: bytes, shown: str) -> ET.Element:
    """외부 엔티티/DTD 선언이 섞인 XML을 거부하고 표준 라이브러리로 파싱한다."""
    head = xml_bytes[:4096].upper()
    if b"<!ENTITY" in head or b"<!DOCTYPE" in head:
        raise ToolError(
            f"안전하지 않은 XML 선언 감지: {shown}",
            "문서 내부 XML에 DTD/엔티티 선언이 포함되어 있어 읽지 않습니다.",
            "재시도하지 말고, 신뢰할 수 있는 원본 문서인지 사용자에게 확인하세요.",
        )
    try:
        return ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise ToolError(
            f"문서 내부 XML 파싱 실패: {shown}",
            f"문서가 손상되었거나 형식이 올바르지 않습니다: {exc}",
            "파일이 정상 문서인지 사용자에게 확인하세요.",
        ) from exc


def _validate_office_zip(
    data: bytes,
    *,
    ext: str,
    shown: str,
    limits: DocLimits,
    deadline: float,
) -> dict[str, bytes]:
    """ZIP 서명, 암호화, 압축 폭탄, 매크로 위장, 필수 내부 구조를 검사한다.

    반환: 필요한 메타 XML 바이트(작은 제어 파일만 담아 메모리를 절약한다).
    """
    if data.startswith(_OLE_MAGIC):
        raise ToolError(
            f"암호가 걸렸거나 구형 형식인 파일: {shown}",
            f"{ext} 확장자지만 OLE 복합 문서 머리글(암호화된 Office 문서 또는 구형 .doc/.xls)입니다.",
            "암호를 추측하거나 입력하지 않습니다. 암호를 해제하거나 최신 .docx/.xlsx로 저장해 달라고 알리세요.",
        )
    if not data.startswith(_ZIP_MAGIC):
        raise ToolError(
            f"확장자와 실제 파일 형식이 다름: {shown}",
            f"{ext} 확장자이지만 ZIP 서명(PK\\x03\\x04)이 없습니다.",
            "이름만 바꾼 파일일 수 있습니다. 실제 형식을 확인하라고 사용자에게 알리세요.",
        )

    required_entry = "word/document.xml" if ext == ".docx" else "xl/workbook.xml"
    meta_files: dict[str, bytes] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            declared_total = 0
            names_lower: set[str] = set()
            for info in infos:
                _check_deadline(deadline, shown, limits.timeout_sec)
                if info.flag_bits & 0x1:
                    raise ToolError(
                        f"암호가 걸린 문서: {shown}",
                        "ZIP 내부 항목이 암호화되어 있습니다.",
                        "암호를 추측하거나 입력하지 않습니다. 사용자에게 암호가 걸려 있다고 알리세요.",
                    )
                low = info.filename.lower().replace("\\", "/")
                names_lower.add(low)
                if low.endswith("vbaproject.bin"):
                    raise ToolError(
                        f"매크로 포함 파일 거부: {shown}",
                        f"{ext} 확장자이지만 내부에 매크로({info.filename})가 들어 있습니다.",
                        "매크로가 없는 .docx/.xlsx 또는 PDF로 저장해 달라고 알리세요.",
                    )
                if low in ("encryptedpackage", "encryptioninfo"):
                    raise ToolError(
                        f"암호가 걸린 문서: {shown}",
                        "암호화된 Office 패키지 구조가 감지되었습니다.",
                        "암호를 추측하거나 입력하지 않습니다. 사용자에게 암호가 걸려 있다고 알리세요.",
                    )
                if info.file_size < 0:
                    raise ToolError(
                        f"손상된 압축 구조: {shown}",
                        "ZIP 항목 크기가 유효하지 않습니다.",
                        "파일이 정상인지 사용자에게 확인하세요.",
                    )
                declared_total += info.file_size
                if declared_total > limits.max_zip_uncompressed_bytes:
                    raise ToolError(
                        f"압축 해제 크기 상한 초과: {shown}",
                        f"문서 내부 압축 해제 예상 크기가 상한({_format_mb(limits.max_zip_uncompressed_bytes)})을 넘습니다.",
                        "압축 폭탄 가능성이 있어 읽지 않습니다. 문서를 분할하거나 시트·쪽을 줄여 다시 요청하세요.",
                    )

            if "[content_types].xml" not in names_lower or required_entry not in names_lower:
                raise ToolError(
                    f"확장자와 실제 파일 형식이 다름: {shown}",
                    f"{ext} 파일에 필요한 내부 구조({required_entry}, [Content_Types].xml)가 없습니다.",
                    "이름만 바꾼 파일이거나 손상된 문서입니다. 사용자에게 확인하세요.",
                )

            # 헤더 크기를 속이는 압축 폭탄도 막기 위해 실제 압축 해제 바이트를 직접 센다.
            actual_total = 0
            for info in infos:
                _check_deadline(deadline, shown, limits.timeout_sec)
                low = info.filename.lower().replace("\\", "/")
                want_bytes = low in (
                    "[content_types].xml",
                    "word/footnotes.xml",
                    "xl/workbook.xml",
                    "xl/_rels/workbook.xml.rels",
                ) or (ext == ".xlsx" and low.startswith("xl/worksheets/") and low.endswith(".xml"))
                chunks: list[bytes] = []
                with zf.open(info, "r") as member:
                    while True:
                        _check_deadline(deadline, shown, limits.timeout_sec)
                        chunk = member.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        actual_total += len(chunk)
                        if actual_total > limits.max_zip_uncompressed_bytes:
                            raise ToolError(
                                f"압축 해제 크기 상한 초과: {shown}",
                                f"실제 압축 해제 크기가 상한({_format_mb(limits.max_zip_uncompressed_bytes)})을 넘습니다.",
                                "압축 폭탄 가능성이 있어 읽지 않습니다. 문서를 분할해 다시 요청하세요.",
                            )
                        if want_bytes:
                            chunks.append(chunk)
                if want_bytes:
                    meta_files[low] = b"".join(chunks)
    except ToolError:
        raise
    except RuntimeError as exc:
        if "encrypted" in str(exc).lower() or "password" in str(exc).lower():
            raise ToolError(
                f"암호가 걸린 문서: {shown}",
                "문서를 여는 데 암호가 필요합니다.",
                "암호를 추측하거나 입력하지 않습니다. 사용자에게 암호가 걸려 있다고 알리세요.",
            ) from exc
        raise ToolError(f"문서 압축 해제 실패: {shown}", str(exc)[:160], "파일 상태를 확인하세요.") from exc
    except zipfile.BadZipFile as exc:
        raise ToolError(
            f"확장자와 실제 파일 형식이 다름: {shown}",
            f"유효한 {ext}(ZIP) 파일이 아닙니다: {exc}",
            "파일이 손상되었거나 이름만 바꾼 파일일 수 있습니다. 사용자에게 확인하세요.",
        ) from exc

    ct_raw = meta_files.get("[content_types].xml", b"")
    if b"macroenabled" in ct_raw.lower():
        raise ToolError(
            f"매크로 포함 파일 거부: {shown}",
            f"{ext} 확장자이지만 [Content_Types].xml에 매크로 활성화 형식이 표시되어 있습니다.",
            "매크로가 없는 .docx/.xlsx 또는 PDF로 저장해 달라고 알리세요.",
        )
    return meta_files


def _read_pdf(
    data: bytes,
    *,
    shown: str,
    pages_arg: str | None,
    limits: DocLimits,
    deadline: float,
) -> tuple[str, str]:
    if not data.lstrip(b"\r\n\t ").startswith(b"%PDF-"):
        raise ToolError(
            f"확장자와 실제 파일 형식이 다름: {shown}",
            ".pdf 확장자이지만 파일 머리에 PDF 서명(%PDF-)이 없습니다.",
            "이름만 바꾼 파일일 수 있습니다. 실제 형식을 확인하라고 사용자에게 알리세요.",
        )
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ToolError(
            "PDF 읽기 라이브러리(pypdf)가 설치되어 있지 않음",
            "doc_read의 PDF 기능에 pypdf가 필요합니다.",
            "사용자에게 ohbuba 재설치(pip install --force-reinstall ohbuba) 또는 pip install 'pypdf>=5' 설치를 안내하세요.",
        ) from exc

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ToolError(
                f"암호가 걸린 PDF: {shown}",
                "이 PDF는 암호로 보호되어 있어 열지 않습니다.",
                "암호를 추측하거나 입력하지 않습니다. 사용자에게 암호가 걸려 있다고 알리세요.",
            )
        total_pages = len(reader.pages)
        if pages_arg is not None:
            selected = _parse_range_list(pages_arg, total=total_pages, label="쪽", param="pages")
            if len(selected) > limits.max_pdf_pages:
                raise ToolError(
                    f"PDF 쪽 수 상한 초과: {shown}",
                    f"요청한 쪽 수({len(selected)}쪽)가 상한({limits.max_pdf_pages}쪽)을 넘습니다.",
                    f'pages="1-{min(20, limits.max_pdf_pages)}"처럼 범위를 좁혀 다시 요청하세요.',
                )
        else:
            if total_pages > limits.max_pdf_pages:
                raise ToolError(
                    f"PDF 쪽 수 상한 초과: {shown}",
                    f"이 PDF는 전체 {total_pages}쪽이라 상한({limits.max_pdf_pages}쪽)을 넘습니다.",
                    f'pages="1-{min(20, total_pages)}"처럼 쪽 범위를 지정해 다시 요청하세요.',
                )
            selected = list(range(1, total_pages + 1))

        parts: list[str] = []
        empty_pages: list[int] = []
        total_non_ws = 0
        for page_num in selected:
            _check_deadline(deadline, shown, limits.timeout_sec)
            page_text = (reader.pages[page_num - 1].extract_text() or "").strip()
            non_ws = len(re.sub(r"\s+", "", page_text))
            total_non_ws += non_ws
            if non_ws == 0:
                empty_pages.append(page_num)
                parts.append(f"[쪽 {page_num}] (추출된 글자 없음)")
            else:
                parts.append(f"[쪽 {page_num}]\n{page_text}")
    except ToolError:
        raise
    except Exception as exc:
        msg = str(exc).lower()
        if "encrypt" in msg or "password" in msg:
            raise ToolError(
                f"암호가 걸린 PDF: {shown}",
                "이 PDF는 암호로 보호되어 있어 열지 않습니다.",
                "암호를 추측하거나 입력하지 않습니다. 사용자에게 암호가 걸려 있다고 알리세요.",
            ) from exc
        raise ToolError(
            f"PDF를 읽지 못함: {shown}",
            f"손상되었거나 지원하지 않는 PDF 구조일 수 있습니다: {exc}",
            "파일 상태를 사용자에게 알리세요.",
        ) from exc

    meta = f"전체 {total_pages}쪽 중 {len(selected)}쪽 읽음"
    if total_non_ws < _SCANNED_MIN_CHARS:
        return (
            "스캔 이미지로 보이며 이 도구로는 읽을 수 없음 "
            "(글자가 거의 추출되지 않았습니다. OCR은 지원하지 않으며 내용을 추측하지 않습니다.)",
            f"{meta}, 글자 없음(스캔 의심)",
        )
    if empty_pages:
        shown_empty = ", ".join(str(p) for p in empty_pages[:10])
        suffix = f" 외 {len(empty_pages) - 10}쪽" if len(empty_pages) > 10 else ""
        meta += f", 글자 없는 쪽: {shown_empty}{suffix}"
    return "\n\n".join(parts), meta


def _extract_docx_footnotes(xml_bytes: bytes | None, shown: str) -> tuple[list[str], str]:
    if not xml_bytes:
        return [], "각주: 없음"
    root = _safe_xml_root(xml_bytes, shown)
    notes: list[str] = []
    for fn in root.findall(f"{_W_NS}footnote"):
        fn_type = fn.attrib.get(f"{_W_NS}type", "")
        if fn_type in ("separator", "continuationSeparator"):
            continue
        fn_id = fn.attrib.get(f"{_W_NS}id", "?")
        text = "".join(t.text or "" for t in fn.iter(f"{_W_NS}t")).strip()
        if text:
            notes.append(f"[{fn_id}] {text}")
    if notes:
        return notes, f"각주 {len(notes)}개"
    return [], "각주: 없음"


def _read_docx(
    data: bytes,
    *,
    shown: str,
    limits: DocLimits,
    deadline: float,
) -> tuple[str, str]:
    meta_files = _validate_office_zip(data, ext=".docx", shown=shown, limits=limits, deadline=deadline)
    try:
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError as exc:
        raise ToolError(
            "Word 읽기 라이브러리(python-docx)가 설치되어 있지 않음",
            "doc_read의 .docx 기능에 python-docx가 필요합니다.",
            "사용자에게 ohbuba 재설치(pip install --force-reinstall ohbuba) 또는 해당 라이브러리 설치를 안내하세요.",
        ) from exc

    try:
        doc = Document(io.BytesIO(data))
        sections_out: list[str] = []

        headers: list[str] = []
        footers: list[str] = []
        seen_headers: set[str] = set()
        seen_footers: set[str] = set()
        for sec in doc.sections:
            _check_deadline(deadline, shown, limits.timeout_sec)
            for p in sec.header.paragraphs:
                txt = p.text.strip()
                if txt and txt not in seen_headers:
                    seen_headers.add(txt)
                    headers.append(txt)
            for p in sec.footer.paragraphs:
                txt = p.text.strip()
                if txt and txt not in seen_footers:
                    seen_footers.add(txt)
                    footers.append(txt)

        if headers:
            sections_out.append("[머리말]\n" + "\n".join(headers))

        body_lines: list[str] = []
        table_count = 0
        for child in doc.element.body.iterchildren():
            _check_deadline(deadline, shown, limits.timeout_sec)
            if child.tag == f"{_W_NS}p":
                txt = Paragraph(child, doc).text.strip()
                if txt:
                    body_lines.append(txt)
            elif child.tag == f"{_W_NS}tbl":
                table_count += 1
                tbl = Table(child, doc)
                body_lines.append(f"[표 {table_count}]")
                for row in tbl.rows:
                    _check_deadline(deadline, shown, limits.timeout_sec)
                    cells: list[str] = []
                    prev_tc = None
                    for cell in row.cells:
                        if cell._tc is prev_tc:
                            continue  # 가로 병합 셀 중복 출력 방지
                        prev_tc = cell._tc
                        cells.append(" ".join(cell.text.splitlines()).strip())
                    body_lines.append(" | ".join(cells))

        if body_lines:
            sections_out.append("\n".join(body_lines))

        if footers:
            sections_out.append("[꼬리말]\n" + "\n".join(footers))

        footnotes, fn_status = _extract_docx_footnotes(meta_files.get("word/footnotes.xml"), shown)
        if footnotes:
            sections_out.append("[각주]\n" + "\n".join(footnotes))
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError(
            f"Word(.docx) 파일을 읽지 못함: {shown}",
            f"문서가 손상되었거나 지원하지 않는 구조입니다: {exc}",
            "파일 상태를 사용자에게 알리세요.",
        ) from exc

    meta_parts = [f"표 {table_count}개"]
    if headers:
        meta_parts.append(f"머리말 {len(headers)}줄")
    if footers:
        meta_parts.append(f"꼬리말 {len(footers)}줄")
    meta_parts.append(fn_status)
    return "\n\n".join(sections_out), ", ".join(meta_parts)


def _xlsx_sheet_xml_path(meta_files: dict[str, bytes], sheet_name: str, shown: str) -> str | None:
    wb_raw = meta_files.get("xl/workbook.xml")
    rels_raw = meta_files.get("xl/_rels/workbook.xml.rels")
    if not wb_raw or not rels_raw:
        return None
    wb_root = _safe_xml_root(wb_raw, shown)
    rid = None
    for el in wb_root.iter(f"{_SS_NS}sheet"):
        if el.attrib.get("name") == sheet_name:
            rid = el.attrib.get(f"{_REL_NS}id")
            break
    if not rid:
        return None
    rels_root = _safe_xml_root(rels_raw, shown)
    for rel in rels_root.iter(f"{_PKG_REL_NS}Relationship"):
        if rel.attrib.get("Id") == rid:
            target = rel.attrib.get("Target", "").replace("\\", "/").lstrip("/")
            if not target.startswith("xl/"):
                target = f"xl/{target}"
            return target.lower()
    return None


def _xlsx_merged_ranges(meta_files: dict[str, bytes], sheet_name: str, shown: str) -> list[str]:
    xml_path = _xlsx_sheet_xml_path(meta_files, sheet_name, shown)
    if not xml_path or xml_path not in meta_files:
        return []
    root = _safe_xml_root(meta_files[xml_path], shown)
    return [
        el.attrib["ref"]
        for el in root.iter(f"{_SS_NS}mergeCell")
        if "ref" in el.attrib
    ]


def _read_xlsx(
    data: bytes,
    *,
    shown: str,
    sheet_arg: str | None,
    rows_arg: str | None,
    limits: DocLimits,
    deadline: float,
) -> tuple[str, str]:
    meta_files = _validate_office_zip(data, ext=".xlsx", shown=shown, limits=limits, deadline=deadline)
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ToolError(
            "Excel 읽기 라이브러리(openpyxl)가 설치되어 있지 않음",
            "doc_read의 .xlsx 기능에 openpyxl이 필요합니다.",
            "사용자에게 ohbuba 재설치(pip install --force-reinstall ohbuba) 또는 해당 라이브러리 설치를 안내하세요.",
        ) from exc

    min_row = 1
    max_row: int | None = None
    if rows_arg is not None:
        min_row, max_row = _parse_single_row_range(rows_arg)

    wb_val = None
    wb_fml = None
    try:
        wb_val = load_workbook(
            io.BytesIO(data), read_only=True, data_only=True, keep_vba=False, keep_links=False
        )
        sheet_names = list(wb_val.sheetnames)
        if not sheet_names:
            return "", "시트 없음"

        if sheet_arg is None or not sheet_arg.strip():
            target_name = sheet_names[0]
        elif sheet_arg in sheet_names:
            target_name = sheet_arg
        elif sheet_arg.strip().isdigit() and 1 <= int(sheet_arg.strip()) <= len(sheet_names):
            target_name = sheet_names[int(sheet_arg.strip()) - 1]
        else:
            raise ToolError(
                f"시트를 찾을 수 없음: {sheet_arg}",
                f"사용 가능한 시트: {', '.join(sheet_names)}",
                "sheet 인자에 위 시트 이름 또는 1부터 시작하는 번호를 지정하세요.",
            )

        ws_val = wb_val[target_name]
        raw_rows: list[tuple[int, list[Any]]] = []
        scanned_cells = 0
        has_none = False
        for row_idx, row in enumerate(
            ws_val.iter_rows(min_row=min_row, max_row=max_row, values_only=True),
            start=min_row,
        ):
            _check_deadline(deadline, shown, limits.timeout_sec)
            scanned_cells += len(row)
            if scanned_cells > limits.max_excel_cells:
                raise ToolError(
                    f"Excel 셀 수 상한 초과: {shown}",
                    f"시트 '{target_name}'에서 읽은 셀 수가 상한({limits.max_excel_cells:,}개)을 넘습니다.",
                    'sheet와 rows="1-100"처럼 범위를 좁혀 다시 요청하세요.',
                )
            vals = list(row)
            if any(v is None for v in vals):
                has_none = True
            raw_rows.append((row_idx, vals))

        formula_rows: dict[int, tuple[Any, ...]] = {}
        formula_fallback_count = 0
        if has_none and raw_rows:
            wb_fml = load_workbook(
                io.BytesIO(data), read_only=True, data_only=False, keep_vba=False, keep_links=False
            )
            ws_fml = wb_fml[target_name]
            last_row = raw_rows[-1][0]
            for row_idx, row in enumerate(
                ws_fml.iter_rows(min_row=min_row, max_row=last_row, values_only=True),
                start=min_row,
            ):
                _check_deadline(deadline, shown, limits.timeout_sec)
                formula_rows[row_idx] = row

        lines: list[str] = [f"시트 목록: {', '.join(sheet_names)}", f"선택 시트: {target_name}"]
        merged = _xlsx_merged_ranges(meta_files, target_name, shown)
        if merged:
            shown_merged = ", ".join(merged[:30])
            more = f" 외 {len(merged) - 30}개" if len(merged) > 30 else ""
            lines.append(f"[병합 셀: {shown_merged}{more}]")

        data_lines: list[str] = []
        for row_idx, vals in raw_rows:
            fml_row = formula_rows.get(row_idx, ())
            rendered: list[str] = []
            for col_idx, val in enumerate(vals):
                if val is None:
                    fv = fml_row[col_idx] if col_idx < len(fml_row) else None
                    if isinstance(fv, str) and fv.startswith("="):
                        rendered.append(f"[수식: {fv}]")
                        formula_fallback_count += 1
                    else:
                        rendered.append("")
                else:
                    rendered.append(str(val).replace("\n", " "))
            while rendered and rendered[-1] == "":
                rendered.pop()
            if rendered:
                data_lines.append(f"R{row_idx}\t" + "\t".join(rendered))

        lines.extend(data_lines)
        meta_parts = [f"시트 {len(sheet_names)}개 중 '{target_name}'", f"스캔 셀 {scanned_cells:,}개"]
        if rows_arg is not None:
            meta_parts.append(f"행 범위 {min_row}-{max_row}")
        if merged:
            meta_parts.append(f"병합 셀 {len(merged)}개")
        if formula_fallback_count:
            meta_parts.append(f"미계산 수식 {formula_fallback_count}개 표시")
        return "\n".join(lines), ", ".join(meta_parts)
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError(
            f"Excel(.xlsx) 파일을 읽지 못함: {shown}",
            f"문서가 손상되었거나 지원하지 않는 구조입니다: {exc}",
            "파일 상태를 사용자에게 알리세요.",
        ) from exc
    finally:
        if wb_val is not None:
            wb_val.close()
        if wb_fml is not None:
            wb_fml.close()


def _emit(obj: dict) -> None:
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    view = memoryview(data)
    while view:
        written = os.write(1, view)  # 자식의 표준 출력(부모가 파이프로 받는다)
        view = view[written:]


def _bad_args(reason: str) -> int:
    _emit({
        "ok": False,
        "what": "문서 읽기 자식 프로세스 인자가 올바르지 않음",
        "why": reason,
        "next": "내용을 추측하지 않습니다. 사용자에게 알리세요.",
    })
    return 0


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= _MAX_LIMIT_INT


def _check_options(fmt: str, opts: Any) -> str | None:
    """옵션 JSON의 형식과 범위를 확인한다. 맞으면 None, 틀리면 이유 문자열."""
    if not isinstance(opts, dict):
        return "옵션이 JSON 객체가 아닙니다."
    allowed = {"shown", "pages", "sheet", "rows", "max_pdf_pages", "max_excel_cells",
               "max_zip_uncompressed_bytes", "timeout_sec"}
    unknown = sorted(set(opts) - allowed)
    if unknown:
        return f"알 수 없는 옵션: {', '.join(unknown)}"
    if not isinstance(opts.get("shown"), str):
        return "shown은 문자열이어야 합니다."
    for key in ("pages", "sheet", "rows"):
        if opts.get(key) is not None and not isinstance(opts.get(key), str):
            return f"{key}는 문자열이거나 없어야 합니다."
    if fmt != "pdf" and opts.get("pages") is not None:
        return "pages는 PDF에서만 씁니다."
    if fmt != "xlsx" and (opts.get("sheet") is not None or opts.get("rows") is not None):
        return "sheet와 rows는 Excel에서만 씁니다."
    for key in ("max_pdf_pages", "max_excel_cells", "max_zip_uncompressed_bytes"):
        if not _positive_int(opts.get(key)):
            return f"{key}는 1 이상 {_MAX_LIMIT_INT:,} 이하의 정수여야 합니다."
    t = opts.get("timeout_sec")
    if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) \
            or not 0 < t <= _MAX_TIMEOUT_SEC:
        return f"timeout_sec는 0보다 크고 {_MAX_TIMEOUT_SEC:g} 이하인 수여야 합니다."
    return None


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        return _bad_args("인자 수는 형식, 경로, 옵션 JSON 세 개여야 합니다.")
    fmt, raw_path, raw_opts = argv[1], argv[2], argv[3]
    if fmt not in _FORMATS:
        return _bad_args("형식은 pdf, docx, xlsx 중 하나여야 합니다.")
    try:
        opts = json.loads(raw_opts)
    except ValueError:
        return _bad_args("옵션이 올바른 JSON이 아닙니다.")
    reason = _check_options(fmt, opts)
    if reason is not None:
        return _bad_args(reason)
    path = Path(raw_path)
    if not path.is_file():
        return _bad_args("읽을 파일이 없습니다.")
    shown = opts["shown"]
    limits = DocLimits(
        max_pdf_pages=opts["max_pdf_pages"],
        max_excel_cells=opts["max_excel_cells"],
        max_zip_uncompressed_bytes=opts["max_zip_uncompressed_bytes"],
        timeout_sec=float(opts["timeout_sec"]),
    )
    deadline = time.monotonic() + limits.timeout_sec
    try:
        data = path.read_bytes()
        if fmt == "pdf":
            body, meta = _read_pdf(data, shown=shown, pages_arg=opts.get("pages"), limits=limits, deadline=deadline)
        elif fmt == "docx":
            body, meta = _read_docx(data, shown=shown, limits=limits, deadline=deadline)
        else:
            body, meta = _read_xlsx(data, shown=shown, sheet_arg=opts.get("sheet"), rows_arg=opts.get("rows"),
                                    limits=limits, deadline=deadline)
    except ToolError as exc:
        _emit({"ok": False, "what": exc.what, "why": exc.why, "next": exc.next_step})
        return 0
    except OSError as exc:
        _emit({"ok": False, "what": f"파일을 읽지 못함: {shown}", "why": f"파일을 열 수 없습니다: {exc.__class__.__name__}",
               "next": "파일이 있는지 사용자에게 확인하세요."})
        return 0
    _emit({"ok": True, "body": body, "meta": meta})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
