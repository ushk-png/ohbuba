# OhBuba 문서 읽기 도구 구현 보고서 (2F-12)

## 한 줄 결론

PDF·Word(`.docx`)·Excel(`.xlsx`)·텍스트(`.txt`)를 읽기 전용으로 안전하게 꺼내는 단일 도구 `doc_read`를 `origin/main`(`8e0ff8a`) 기준 `feat/doc-readers` 가지에 구현했고, `ruff check .`와 전체 `pytest -q`(3,359 passed / 2 skipped, 1회 실행, 160.55초)가 통과했습니다. 한글(`.hwp`, `.hwpx`)은 `rhwp-python` 버전 승인 대기 상태로 건너뛰었습니다.

## 통과 기준 표

| # | 기준 | 상태 | 비고 |
| --- | --- | --- | --- |
| 1 | PDF, `.docx`, `.xlsx` 본문을 쪽·시트·행 범위로 지정해 읽음 | 통과 | `tests/test_doc_readers.py` (`test_pdf_reads_with_page_ranges`, `test_docx_reads_order_tables_header_footer_and_footnote`, `test_xlsx_reads_sheets_rows_merged_and_formulas`) |
| 2 | 작업 공간 밖·비밀 경로·보호 항목이 `files_read`와 동일하게 막히거나 카드 처리됨 | 통과 | `test_safety_workspace_outside_secret_and_named_folder` (작업 공간 안 허용, 밖 차단/카드, 심볼릭 링크 탈출 차단, `.env` 카드, `~/.ohbuba/config.yaml` 차단, 지목 폴더 `files_read`와 동일 판정) |
| 3 | 문서 안의 지시문을 따르지 않음(주입 문장 방어) | 통과 | `test_prompt_injection_marked_as_external_and_blocks_delete` (`external_source=True`, 외부 데이터 머리말 표시, `turn_external_seen=True`, 후속 미지정 삭제 카드 및 거절 시 파일 유지) |
| 4 | 매크로·구형·위장·암호 파일 거부 및 이유 안내 | 통과 | `test_unsupported_formats_refused_with_reason`, `test_spoofed_macro_and_encrypted_files_refused` (`.docm`/`.xlsm`/`.doc`/`.xls`/`.hwp`/`.hwpx`, 확장자 위장, 내부 `vbaProject.bin`, `macroEnabled`, OLE 머리글, 암호 PDF, 암호 플래그 ZIP) |
| 5 | 크기·쪽 수·셀 수·압축 해제 크기·시간 상한 및 압축 폭탄 차단 | 통과 | `test_limits_size_pages_cells_zip_bomb_timeout_and_truncation` (기본 100MB 압축 폭탄 `.docx`/`.xlsx` 차단 포함) |
| 6 | 외부 링크·이미지 미로드, Excel 수식 미계산 | 통과 | `test_no_external_fetch_no_dtd_and_no_formula_eval` (`keep_links=False`, `keep_vba=False`, 저장값 없으면 `[수식: =...]` 표시, XML DTD/ENTITY 거부) |
| 7 | 글자 없는 스캔 PDF는 내용을 지어내지 않고 안내 | 통과 | `test_scanned_empty_pdf_reports_unreadable_without_fabricating` |
| 7-2 | `.txt` 인코딩(UTF-8, UTF-8 BOM, CP949, UTF-16 BOM) 표시 및 이진 거부 | 통과 | `test_txt_encodings_and_label`, `test_txt_rejects_binary_and_undecodable_bytes` |
| 7-3 | 한글(`.hwp`, `.hwpx`) 자식 프로세스 격리 읽기 | 승인 대기 | `rhwp-python` 정확한 버전 승인 전이므로 구현하지 않고 미지원(승인 대기) 거부만 연결 |
| 8 | 도구 설명 형식 및 크기 예산 준수 | 통과 | `tests/test_descriptions.py` 통과 (`DEFINITIONS_MAX_CHARS` `26_150` → `26_870`, 실제 `26,148` → `26,866`자) |
| 9 | 세 OS에서 같은 코드 동작 | CI 대기 | 순수 Python + `pathlib`만 사용. 로컬은 Linux만 실행(macOS·Windows는 GitHub Actions CI에서 확인 예정) |
| 10 | `ruff check .` 및 전체 `pytest -q` 통과 | 통과 | `ruff check .` 통과, 전체 `pytest -q` 3,359 passed / 2 skipped / 0 failed |

## 0단계: 읽기 전용 확인 표 (1~7)

| # | 항목 | 확인 결과 |
| --- | --- | --- |
| 1 | `files_read` 위치·판정·잘림·`keep_full` | `src/ohbuba/tools/files_read.py`. `ActionClass.READ`, `Scope.READ`, `path_params=("path",)`, `external_source=True` 선언으로 `safety/gate.py`의 작업 공간 밖·지목 폴더·비밀 경로(`.env` 등)·보호 항목(`~/.ohbuba/`) 판정을 거침. 실행 시 `env.workspace.resolve(..., allow_outside=env.outside_ok, allow_uploads=True)`와 첨부 장부 기록(`is_upload_path`)을 사용. 긴 출력은 `truncate_text(max_chars=env.limits.output_max_chars, max_lines=env.limits.output_max_lines)`로 자르고 `truncated=True` 반환(`keep_full=False`, 오류만 `tools/base.py`에서 `keep_full=True`). |
| 2 | 도구 추가 방법·정의 크기 예산 | `src/ohbuba/tools/registry.py`의 `default_registry()`에 인스턴스 추가, `src/ohbuba/tools/descriptions/<name>.md`에 6줄 설명(`언제 쓰는가`/`언제 쓰지 않는가`/`파라미터`/`반환`/`주의`) 작성, `tests/test_descriptions.py` 등록 목록 및 예산 상수 갱신. `origin/main`(`8e0ff8a`) 기준 26개 도구 / 실제 `26,148`자, `DEFINITIONS_MAX_CHARS = 26_150` (**여유 2자**). |
| 3 | `external_source` 및 경로 기록 | `kernel/loop.py`(2016~2041줄)에서 `getattr(tool, "external_source", False)`가 참이면 `self._provenance.note(f"{name}({self._source_label(args)})", text)`로 경로 라벨(앞 40자)과 내용을 기록하고, `self._gate.turn_external_seen = True` 및 `self._session.read_texts.append(text)`를 자동 수행함. 따라서 `kernel/loop.py` 수정 없이 `external_source = True`만으로 연동됨(새 약한 꼬리표 구현은 미포함). |
| 4 | 승인 라이브러리 선언·3 OS·Py3.11/3.13 wheel | `origin/main`의 `pyproject.toml`에는 `pypdf>=5`가 `[project.optional-dependencies]`의 `attachments`와 `dev`에만 선언되어 있고 `python-docx`·`openpyxl`은 없었음. CI(`.github/workflows/ci.yml`)는 세 OS × Python 3.11/3.13에서 `python -m pip install -e ".[dev]"` 후 `ruff`·`pytest` 실행. PyPI 확인: `pypdf 7.4.2`(BSD-3-Clause, `py3-none-any`), `python-docx 1.2.0`(MIT, `py3-none-any`, 직접 의존 `lxml 6.2.1` BSD-3-Clause는 Linux x86_64/aarch64·macOS universal2·Windows amd64용 cp311/cp313 wheel 모두 제공), `openpyxl 3.1.5`(MIT, `py2.py3-none-any`, 직접 의존 `et-xmlfile 2.0.0` MIT `py3-none-any`). 로컬 venv에는 `pypdf 7.4.0`이 이미 설치되어 있었고 `python-docx 1.2.0`, `openpyxl 3.1.5`(`lxml 6.2.1`, `et-xmlfile 2.0.0`)를 설치함. |
| 5 | 기존 시간 상한·대용량 처리 | `tools/base.py` `ToolLimits`: `output_max_chars=8000`, `output_max_lines=200`, `shell_timeout_sec=120`. `files_search.py`: `MAX_FILE_BYTES=2_000_000`. `screen_capture.py`: `MAX_SEND_BYTES=8*1024*1024`, `proc.communicate(timeout=TIMEOUT_SEC)`. `attachments/extract.py`: `pypdf` 기반 PDF/Office 텍스트 추출(단, 읽기 도구용 `doc_read` 상한은 지시서 기준 별도 `DocLimits`로 분리). |
| 6 | `files_read` `.txt` 인코딩 | `files_read.py`의 `decode_text()`는 `("utf-8", "cp949")` 순서로 시도하고, 둘 다 실패하면 `errors="replace"`(`"broken"`)로 치환해 읽음. `utf-8-sig` 분리 표시나 BOM 있는 `utf-16` 지원은 없으며 실패 시 치환 문자로 통과시킴. `files_read.py`는 수정하지 않고 `doc_read`에서 `utf-8-sig` → `utf-8` → `cp949` → BOM 있는 `utf-16` 엄격 폴백 및 완전 실패 거부를 구현함. |
| 7 | `rhwp-python` 사전 점검(설치 안 함) | 아래 별도 표 참조. |

### `rhwp-python` 읽기 전용 조사 결과 (PyPI JSON API 기준, 2026-12-23 KST 확인)

| 항목 | 조사 결과 |
| --- | --- |
| 패키지 성격 | 비공식 커뮤니티 패키지(`DanMeon/rhwp-python`), `edwardkim/rhwp`(Rust)의 PyO3 바인딩 |
| 최신 버전 / 릴리스 날짜 | `0.8.1` / `2026-07-07` (`2026-07-07T16:49:11Z`, 총 12개 릴리스: `0.1.0` `2026-04-23` ~ `0.8.1` `2026-07-07`) |
| 라이선스 | `MIT` |
| 지원 Python 버전 | `>=3.10` (`abi3` wheel로 3.10~3.13+ 분류 표기) |
| 3 OS 설치 파일(wheel) | 제공됨: `macosx_10_12_x86_64`, `macosx_11_0_arm64`, `manylinux_2_17_aarch64`, `manylinux_2_17_x86_64`, `win_amd64` (`cp310-abi3` wheel 5종 + sdist) |
| 런타임 의존성 참고 | README는 "코어 API는 런타임 Python 의존성 없음"이라 적었으나, PyPI `requires_dist` 메타데이터에는 `pydantic<3,>=2.5`가 선택 조건 없이 선언되어 있음(불일치 주의) |
| 유지 관리자 수 및 활동 | PyPI 표기: `author: "Edward Kim"`, `maintainer: null`. GitHub API 조회는 403 응답으로 **확인 못 함**(스타 수·이슈 수·기여자 수·최근 커밋 활동 **확인 못 함**). |
| 텍스트 추출 방법 | `doc = rhwp.parse(path)` 후 `doc.extract_text()`(빈 문단 제외, `\n` 결합) 및 IR 블록 스트리밍(`ParagraphBlock`, `TableBlock`). SVG·PDF·PNG 렌더링과 HWPX 쓰기 API도 함께 노출되므로 구현 시 호출 차단 필요. |
| 자식 프로세스 격리 적합성 | 파일 경로 입력 기반의 동기 호출 API를 제공하며 파싱 시 GIL을 해제한다고 명시되어 있어 별도 자식 프로세스(`subprocess`)에서 시간·출력 상한을 걸어 호출하는 구조에 개념상 적합. 다만 암호/배포용 문서·HWP 3.0 처리 동작과 패닉/메모리 거동은 미설치 상태로 **확인 못 함**. |

## 초기 상한값 표 (`DocLimits`)

| 상한 항목 | 초기값 | 초과 시 동작 |
| --- | --- | --- |
| `max_file_bytes` | `20 * 1024 * 1024` (20 MB) | 메모리에 올리기 전(`RealFileSystem` `stat`)과 읽은 뒤 모두 검사해 거부 |
| `max_pdf_pages` | `200`쪽 | 전체 쪽 수(또는 `pages` 선택 수) 초과 시 거부, `pages="1-20"` 안내 |
| `max_excel_cells` | `50_000`셀 (시트당) | `read_only=True` 순회 중 초과 즉시 거부, `sheet`/`rows` 범위 안내 |
| `max_zip_uncompressed_bytes` | `100 * 1024 * 1024` (100 MB) | `python-docx`/`openpyxl`로 열기 전 헤더 선언 크기와 실제 스트리밍 해제 크기 모두 검사해 차단 |
| `timeout_sec` | `30.0`초 | `ThreadPoolExecutor(max_workers=1)` `result(timeout=...)` + 루프 내 `deadline` 협조 검사(종료 시 `shutdown(wait=False, cancel_futures=True)`) |

## 시험 결과

- 로컬 환경: Linux, Python `3.13.5`, venv(외부 시험 도구 `pytest`, `ruff`, `uv`).
- `ruff check .`: 통과 (`All checks passed!`).
- 관련 집중 시험(`tests/test_doc_readers.py`, `tests/test_descriptions.py`, `tests/test_safety_core.py`, `tests/test_safety_flow.py`): `228 passed in 4.42s`.
- 전체 시험(`pytest -q -p no:cacheprovider`): **1회 실행**, **`3359 passed, 2 skipped in 160.55s (0:02:40)`** (스크립트 경과 `164s`).
  - 건너뛴 시험 2건: macOS 전용 키체인 경로(`tests/test_card_reduction_a1.py:419`), Windows 전용 PowerShell 인코딩(`tests/test_review_a_windows.py:20`).
- macOS / Windows 로컬 실행: **못 돌림**(현재 환경이 Linux이므로 GitHub Actions CI 결과로 확인 예정).
- 한글(`.hwp`, `.hwpx`) 파서 시험: **못 돌림**(`rhwp-python` 버전 승인 대기).

## 결정한 것

1. **도구 이름과 형태**: 단일 읽기 전용 도구 `doc_read`(`src/ohbuba/tools/doc_read.py`, `src/ohbuba/tools/descriptions/doc_read.md`). 도구 수와 도구 정의 크기 예산 증가를 최소화하기 위해 PDF·Word·Excel·텍스트를 하나로 묶음.
2. **인자**: `path`(필수), `pages`(선택, PDF 쪽 `"1-5"`/`"1,3"`), `sheet`(선택, Excel 시트명 또는 1부터 번호 문자열), `rows`(선택, Excel 행 `"1-50"`/`"10"`).
3. **의존성 선언**: `pyproject.toml`의 기존 패턴(`attachments`, `channels`)을 따라 `[project.optional-dependencies]`에 `documents = ["pypdf>=5", "python-docx>=1.1", "openpyxl>=3.1"]`를 추가하고, 3 OS × Python 3.11/3.13 CI(`pip install -e ".[dev]"`)에서 검증되도록 `dev`에 `python-docx>=1.1`, `openpyxl>=3.1`을 추가함(`pypdf>=5`는 이미 `attachments`·`dev`에 존재). `doc_read.py`는 각 라이브러리를 지연 import해 미설치 시 안내 오류를 냄.
4. **PR #125(`feat/workbench-2`, 현재 `OPEN`)와의 겹침 및 격리**:
   - `workbench*`, `kernel/loop.py`, `files_read.py`, `safety/scope.py`, `safety/gate.py`는 수정하지 않음.
   - 겹치는 파일은 아래 2개뿐이며 정확한 줄 번호는 다음과 같음:
     - `src/ohbuba/tools/registry.py`: import 추가(이 가지 7줄 `doc_read`, PR #125 23줄 `workbench_tools`) 및 `default_registry()` 반환 목록(`origin/main` 29줄 / 이 가지 30줄: `DocRead()` 추가, PR #125 같은 줄에 `WorkbenchFind()`, `WorkbenchPropose()`, `WorkbenchNote()` 추가).
     - `tests/test_descriptions.py`: 63줄 등록 도구 목록(`"screen_capture",` 뒤), 87줄 `DEFINITIONS_MAX_CHARS`(이 가지 `26_870`, PR #125 `28_350`). 나중에 병합되는 쪽에서 합쳐진 실제 크기를 다시 재서 상수를 조정해야 함.

## 측정

- 도구 수: `26`개 → `27`개 (`+1`).
- 도구 정의 JSON 크기(`json.dumps(default_registry().definitions(), ensure_ascii=False)`):
  - `origin/main`(`8e0ff8a`): `26,148`자 (`DEFINITIONS_MAX_CHARS = 26_150`, 여유 2자)
  - `feat/doc-readers`: `26,866`자 (`doc_read` 정의 `716`자 + 구분자 `2`자 = **`+718`자**)
  - 상향한 상한값: `DEFINITIONS_MAX_CHARS = 26_870` (최소 필요치, 여유 4자)

## 충돌과 한계

- **스캔 PDF**: OCR을 지원하지 않으므로 글자가 거의 없는(공백 제외 10자 미만) PDF는 `"스캔 이미지로 보이며 이 도구로는 읽을 수 없음"`으로 안내하고 내용을 추측하지 않음.
- **구형·매크로 형식**: `.doc`, `.xls`, `.docm`, `.xlsm`은 외부 변환 도구를 쓰지 않고 거부하며 `.docx`/`.xlsx`/PDF 저장을 안내함.
- **복잡한 표·각주·수식**: Word 가로 병합 셀 중복은 제거했지만 복잡한 중첩 표·세로 병합 구조는 평문 표로 단순화될 수 있음. Excel 수식은 저장된 값만 읽고 값이 없으면 `[수식: =...]`으로 표시함(계산 안 함).
- **한글 문서(`.hwp`, `.hwpx`)**: `rhwp-python` 정확한 버전 승인 대기 중이므로 미지원으로 거부함.
- **기존 `safety/gate.py`의 지목 폴더 읽기 동작 관측**: 시험 중 `~/docs에서 ... 읽어줘` 형태에서 `files_read`와 `doc_read` 모두 `approver.cards == []`이지만 `Workspace.resolve()`가 `"작업 공간 밖의 경로는 읽을 수 없음"` 오류를 반환함(두 도구의 판정이 동일함을 시험으로 확인했으며, 지시서 규칙대로 `safety/gate.py`나 `files_read.py`는 건드리지 않음).
- **강제 중단 한계**: `ThreadPoolExecutor`는 Python 특성상 C 확장 내부에서 영구 블로킹된 스레드를 강제 kill하지 못하므로, 추후 `rhwp-python`(네이티브 확장) 도입 시에는 지시서대로 반드시 별도 자식 프로세스(`subprocess`) 격리를 적용해야 함.

## 변경 파일 목록 (`git diff --name-only origin/main..HEAD`)

- `pyproject.toml`
- `reports/doc-readers/report.md`
- `src/ohbuba/tools/descriptions/doc_read.md`
- `src/ohbuba/tools/doc_read.py`
- `src/ohbuba/tools/registry.py`
- `tests/test_descriptions.py`
- `tests/test_doc_readers.py`

## 다음 단계

- GitHub Actions CI(Ubuntu / macOS / Windows × Python 3.11 / 3.13) 결과 확인.
- 한글(`.hwp`, `.hwpx`) 문서 지원이 필요하면 위 조사 표를 검토한 뒤 **`rhwp-python`의 정확한 버전(예: `0.8.1`) 사용 여부**를 승인해 주세요. 승인 후 별도 자식 프로세스 격리 + 텍스트 추출 전용 + 시험을 같은 PR에 이어서 추가합니다.
- PR #125(`feat/workbench-2`)와 병합 순서에 따라 `src/ohbuba/tools/registry.py`와 `tests/test_descriptions.py`(등록 목록 및 합산 도구 정의 실제 크기 기준 `DEFINITIONS_MAX_CHARS`) 충돌을 정리합니다.
- 다음 단계는 사용자가 "다음"(또는 한글은 "한글 이어서")이라고 말씀하신 뒤에만 시작합니다.
