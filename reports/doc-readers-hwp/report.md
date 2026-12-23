# OhBuba 문서 읽기 후속: 한글 지원과 기본 설치 보고서 (Rev 2.54, 2F-12 후속)

## 한 줄 결론

`pypdf`·`python-docx`·`openpyxl`을 기본 설치로 옮기고 선택 설치 묶음 `documents`를 없앴으며, 한글(`.hwp`, `.hwpx`)은 선택 설치 묶음 `hwp`(`rhwp-python==0.8.1`)가 있을 때 **격리 자식 프로세스(`-I`)**에서 **텍스트만** 읽도록 `doc_read`에 붙였습니다. 도구 정의 크기 상한(`29,070`자)은 올리지 않았고(현재 `29,058`자), 로컬(Linux) `ruff check .`와 전체 `pytest -q`가 통과했습니다. 새 Draft PR로 올렸고 `main`에는 병합하지 않았습니다.

## 통과 기준 표

| # | 기준 | 결과 | 근거 |
| --- | --- | --- | --- |
| 1 | `pypdf`, `python-docx`, `openpyxl`이 기본 설치에 있고 `documents`는 없음 | 통과(로컬), CI 대기 | `pyproject.toml`, `test_pyproject_default_install_and_hwp_extra` |
| 2 | `rhwp-python`은 `==0.8.1` 고정, 선택 묶음 `hwp`에만 있음 | 통과 | 같은 설정 검사 시험(기본 의존성·`dev`에 `rhwp` 없음 확인) |
| 3 | 본체는 `rhwp`를 import하지 않고, 자식(`-I`)에서만 읽음 | 통과 | `test_parent_never_imports_rhwp_and_child_is_isolated`(`"rhwp" not in sys.modules`, argv `[python, "-I", "_hwp_worker.py", 경로]`, `stdin=DEVNULL`, 비밀 환경변수 제외) |
| 4 | 자식이 멈추거나 죽거나 깨진 출력을 내도 본체는 정상이고 시간 안에 알림 | 통과 | 가짜 자식 시험 5종(멈춤→시간 초과·종료 확인, 죽음→파서 오류, 깨진 JSON→파서 오류, 형식 오류→파서 오류, 아주 긴 출력→상한에서 중단·종료 확인) |
| 5 | 그림 변환·쓰기 기능이 호출되지 않음 | 통과 | `test_render_and_write_functions_never_referenced`(`src/ohbuba/` 전체 소스 검사) |
| 6 | 암호·배포용·깨진 한글 문서는 읽지 않고 이유를 알림 | 통과 | 암호 `.hwpx`(ZIP 플래그), 암호 `.hwp`(`0x02`, `0x100`, `0x102`), 배포용(가짜 자식 코드 + 실제 `rhwp` 자식 직접 실행), 깨진·위장 파일, `.hwpx` 압축 폭탄 시험 |
| 7 | 읽기 판정과 문서 안 지시문 불신이 한글에도 똑같이 적용 | 통과 | 작업 공간 밖·심볼릭 링크 탈출·게이트 카드·비밀 경로(`.env`)·외부 데이터 표시와 삭제 카드 유지 시험 |
| 8 | 도구 정의 크기 예산 상수를 올리지 않음 | 통과 | `DEFINITIONS_MAX_CHARS = 29_070` 그대로, 실제 `29,031` → `29,058`자 |
| 9 | 기존 시험이 약해지지 않았고 `ruff check .`, `pytest -q` 통과 | 통과(아래 예외 1건 명시) | `ruff` 통과, 전체 `3413 passed, 4 skipped` |
| 10 | 세 OS CI 통과 | 첫 커밋에서 Windows 실패 → 시험 수정 커밋 뒤 재확인 필요 | 첫 커밋 `a6b3845`의 CI: ubuntu·macOS 통과, Windows 3종(py3.11, py3.13, py3.13 locale)은 모두 `test_fake_child_broken_json_reports_parser_error` 1건 실패. 가짜 자식이 `sys.stdout.write`로 한글을 쓰다가 Windows 기본 출력 인코딩 때문에 종료 코드 1이 된 것으로 보입니다(실제 자식은 UTF-8 바이트로 쓰므로 본체 동작 문제는 아님). 가짜 자식이 UTF-8 바이트로 직접 쓰도록 시험만 고쳤고, 수정 커밋의 CI 결과는 PR 화면에서 확인해야 합니다 |

**기준 9 예외(명시):** `tests/test_doc_readers.py`의 `test_unsupported_formats_refused_with_reason`에서 `.hwp`·`.hwpx`가 `"승인 대기"`로 거부된다고 확인하던 두 경우만 뺐습니다. Rev 2.52 당시 승인 전 동작을 고정한 것이라, 이번에 사용자가 한글 지원을 승인하면서 기대값이 바뀌었기 때문입니다. 나머지 네 형식(`.docm`, `.xlsm`, `.doc`, `.xls`) 확인은 그대로이고, 한글의 새 동작은 `tests/test_doc_readers_hwp.py`에서 확인합니다.

## 0단계 표 (읽기 전용 확인, 구현 전 보고한 내용)

| # | 항목 | 확인 결과 (`origin/main` `8c9fc6e`) |
| --- | --- | --- |
| 1 | `pyproject.toml`·`documents` 참조 | 기본 의존성은 `httpx>=0.27`, `pyyaml>=6.0`, Windows용 `tzdata`. `documents` 묶음은 `pyproject.toml:26`, `src/ohbuba/tools/doc_read.py:342, 448, 576`, `reports/doc-readers/report.md:74`에만 있었음. CI는 3 OS × Python 3.11·3.13에서 `pip install -e ".[dev]"`. 도구 정의 크기 `29,031`자(상한 `29,070`자, 여유 39자). |
| 2 | 3 OS wheel·기본 설치 용량 | `pypdf 7.4.2`, `python-docx 1.2.0`, `openpyxl 3.1.5`, `et-xmlfile 2.0.0`은 pure-Python wheel, `lxml 6.2.1`은 Linux/macOS/Windows × 3.11·3.13 wheel 제공. 임시 가상환경 실측 기본 설치 용량 `8,468 KiB` → `25,980 KiB`, **+17.1 MiB(+16.3 MB)**. |
| 3 | 임시 가상환경 `rhwp-python==0.8.1` 점검 | 하위 의존성: `pydantic 2.14.4`, `pydantic-core 2.50.5`, `annotated-types 0.8.0`, `typing-extensions 4.16.0`, `typing-inspection 0.4.5`. 이 Linux(x86_64)에서 `import rhwp`가 `undefined symbol: FT_Palette_Data_Get`로 실패(wheel 안 `libfreetype`에 심볼 없음). 시스템 `libfreetype.so.6`을 먼저 올리면 동작. `.hwpx`·`.hwp`·HWP 3.0 읽기, 깨진 파일 `ValueError`, 암호 플래그(`0x02`) 거부, 공개키 암호 플래그(`0x100`)는 `rhwp`가 거부하지 않음, 배포용 플래그 파일은 `DISTRIBUTE_DOC_DATA 레코드 없음`으로 실패함을 확인. macOS·Windows에서의 영향과 암호화된 `.hwpx` 실물은 **확인 못 함**. |
| 4 | 기존 자식 프로세스 방식 | `proctree.group_kwargs()`/`kill_tree()`(POSIX 새 세션 + `killpg`, Windows 새 프로세스 그룹 + `taskkill /T`), `stdin=DEVNULL`, 비밀 환경변수 제외 패턴을 재사용. `-I`는 `PYTHONPATH`를 무시하므로 `-m` 대신 스크립트 경로로 실행. 출력 파이프는 기존 `shell_run.py`처럼 `os.pipe()`로 직접 만듦. |

사용자가 확인한 결정: 가지 `feat/doc-readers-hwp`(최신 `origin/main`에서 생성), 새 Draft PR, 자식 진입점 `src/ohbuba/tools/_hwp_worker.py`, Linux `FT_Palette_Data_Get` 문제는 자식 안에서만 시스템 `libfreetype`을 먼저 올려 한 번 다시 시도.

## 시험 결과

- 로컬 환경: Linux, Python `3.13.5`.
- `ruff check .`: 통과 (`All checks passed!`).
- 관련 시험(본체 가상환경, `rhwp` 없음, `PYTHONPATH=src`): `tests/test_doc_readers_hwp.py` + `tests/test_doc_readers.py` + `tests/test_exit_static.py` → `49 passed, 2 skipped`(건너뛴 2건은 실제 `rhwp` 시험).
- 실제 `rhwp-python==0.8.1` 임시 가상환경(`/tmp/hwp-test-venv`, 이 가지를 editable로 설치): `tests/test_doc_readers_hwp.py` → `25 passed, 3 skipped`. 건너뛴 3건은 "`rhwp` 미설치 안내" 시험(설치돼 있으니 해당 없음). 코드로 만든 `.hwpx`를 실제로 읽는 시험 `test_real_rhwp_reads_generated_hwpx`와 본문 구역이 빠진 `.hwpx` 거부 시험이 통과. 이 환경에서도 Linux `import rhwp`는 그냥은 실패했고, 자식의 `libfreetype` 우회가 동작해 읽기에 성공함.
- 실제 `rhwp` 자식 직접 실행(0단계에서 받아 둔 저장소 밖 임시 샘플, 커밋하지 않음): 정상 `.hwp` 읽기, HWP 3.0 읽기(결과에 "구형 HWP 3.0" 표시), 암호 플래그 `0x02` 거부, 공개키 암호 플래그 `0x100` 거부, 배포용 플래그 파일은 `"배포용으로 잠긴 한글 문서라 읽을 수 없습니다"`, 배포용 표시(`0x04`)가 있지만 읽히는 파일은 텍스트와 함께 표시를 붙임. 본체 프로세스에는 `rhwp`가 올라오지 않음(`"rhwp" in sys.modules` → `False`).
- 바이너리 `.hwp` 정상 파일을 저장소 안 시험으로: **못 돌림**. 정상 `.hwp`(OLE 복합 문서)를 시험 코드로 안전하게 만들 방법이 없고, 외부 샘플을 저장소에 넣거나 내려받지 않는다는 규칙 때문입니다. 대신 시험용 OLE 파일(FileHeader 스트림만 담음)을 코드로 만들어 머리글 속성 읽기와 암호 플래그 거부를 시험했고, 격리 시험은 가짜 자식으로 모두 했습니다.
- 전체 시험(`PYTHONPATH=src /workspace/ohbuba-2b-venv/bin/pytest -q -p no:cacheprovider`):
  - 1차: `1 failed, 3412 passed, 4 skipped in 169.47s`. 실패는 `tests/test_exit_static.py::test_only_cli_touches_the_output_stream`로, 새 코드가 `proc.stdout`·`sys.stdout` 속성을 써서 걸렸습니다. 기존 시험을 고치지 않고, 출력 파이프를 `os.pipe()`로 만들어 `os.read`로 읽고 자식은 `os.write(1, ...)`로 JSON을 내도록 바꿨습니다.
  - 2차(수정 후): **`3413 passed, 4 skipped in 164.74s (0:02:44)`**, 종료 코드 0.
  - 건너뛴 4건: macOS 전용 키체인, Windows 전용 PowerShell 인코딩, 실제 `rhwp` 시험 2건(본체 가상환경에 `rhwp` 없음).
- macOS / Windows 로컬 실행: **못 돌림**(Linux 환경). CI 결과로 확인해야 합니다.

## 결정한 것

1. **기본 설치 전환**: `pypdf>=5`, `python-docx>=1.1`, `openpyxl>=3.1`을 `[project] dependencies`로 옮기고 `documents` 묶음을 지웠습니다. `attachments`, `channels`, `dev`는 그대로입니다. `hwp = ["rhwp-python==0.8.1"]`만 새로 넣었습니다.
2. **미설치 안내 문구**: `pypdf`/`python-docx`/`openpyxl` 미설치 안내는 남기되 `ohbuba[documents]` 대신 "ohbuba 재설치 또는 해당 라이브러리 설치"를 안내하게 바꿨습니다.
3. **자식 프로세스**: `[sys.executable, "-I", <_hwp_worker.py 경로>, <읽기 판정을 통과한 경로>]`, `stdin=DEVNULL`, `proctree.group_kwargs()`. 환경변수는 `PATH`, `HOME`, `TMPDIR`, `TEMP`, `TMP`, `LANG`, `LC_ALL`, `LC_CTYPE`(Windows는 `SYSTEMROOT`, `WINDIR`, `COMSPEC`, `USERPROFILE`, `LOCALAPPDATA`, `APPDATA` 추가)만 넘기고 `PYTHONUTF8=1`, `PYTHONDONTWRITEBYTECODE=1`을 더하며, 비밀처럼 보이는 이름은 `shell_run.is_secret_name`으로 한 번 더 뺍니다. 자식은 표준 라이브러리와 `rhwp`만 쓰고 `ohbuba`는 import하지 않습니다.
4. **상한**: 시간은 기존 `DocLimits.timeout_sec`(30초)에서 본체 사전 검사에 쓴 시간을 뺀 나머지. 넘으면 `kill_tree`로 자식 묶음을 끝내고 시간 초과를 알립니다. 표준 출력 상한은 `max(output_max_chars × 8, 256 KiB)` 바이트이고, 넘으면 즉시 읽기를 멈추고 자식을 끝낸 뒤 알립니다. 자식의 표준 오류는 읽어서 버리기만 합니다(파이프가 차서 멈추지 않게).
5. **정적 시험과의 관계**: `tests/test_exit_static.py`가 `cli.py` 밖에서 `stdout`/`stderr` 속성 사용을 금지하므로, 기존 셸 도구처럼 `os.pipe()`와 `os.read`/`os.write`를 썼습니다. 기존 시험은 바꾸지 않았습니다.
6. **본체 사전 검사(자식을 띄우기 전)**: 파일 크기 20MB, `.hwpx`는 ZIP 서명·암호화 항목 플래그(`0x1`)·압축 해제 크기(선언값과 실제값 모두 100MB 상한), `.hwp`는 OLE 또는 `HWP Document File` 머리글.
7. **자식의 머리글 속성 검사**: `.hwp`(OLE)는 `rhwp`를 부르기 전에 `FileHeader` 속성을 읽어 `0x02`(암호) 또는 `0x100`(공개키 암호)이면 암호화 문서로 거부하고, `0x10`(DRM)이면 DRM 문서로 거부합니다. `rhwp`가 `0x100`을 스스로 거부하지 않아 넣은 검사입니다. OLE 구조를 못 읽으면 파일 안의 `HWP Document File` 서명 위치로 속성을 찾습니다.
8. **HWP 3.0**: `rhwp 0.8.1`이 일부 HWP 3.0을 읽으므로, 읽히면 텍스트와 함께 "구형 HWP 3.0 형식(일부만 지원되어 빠진 부분이 있을 수 있음)"을 표시합니다. 읽지 못하면 파서 오류 이유를 그대로 알립니다.
9. **결과 표시**: 기존 `doc_read`의 외부 데이터 머리말과 출력 자르기를 그대로 쓰고, 머리말에 "구역 N개, 문단 N개"와 "텍스트만 추출: 그림과 일부 배치 정보는 빠지고, 표·각주·머리말 등은 일부만 나올 수 있음"을 붙입니다. 추출된 글자가 없으면 그렇다고 알리고 내용을 추측하지 않습니다.
10. **`rhwp` 미설치**: 자식이 `{"ok": false, "code": "not_installed"}`를 내고, 본체는 `pip install "ohbuba[hwp]"` 안내를 줍니다. 불러오기 자체가 실패하면 "한글 파서 환경 오류"로 알립니다.
11. **도구 설명**: `doc_read.md` 3번째 줄에서 `.hwp`·`.hwpx`를 "지원하지 않는다" 목록에서 빼고 ".hwp·.hwpx는 선택 설치 hwp가 있을 때 텍스트만 읽는다."를 붙였습니다. 첫 줄에도 한글을 넣어 봤지만 `29,074`자로 상한을 넘어 되돌렸습니다.
12. **CI**: `.github/workflows/ci.yml`은 바꾸지 않았습니다. 본체 설치 경로(`pip install -e ".[dev]"`)는 그대로이고, `dev`에 문서 라이브러리가 이미 있어 기본 설치 전환 뒤에도 같습니다. CI에는 `rhwp`가 없으므로 실제 한글 읽기 시험은 건너뛰고, 미설치 안내·가짜 자식 격리·거부 시험이 돕니다.

## 측정

- `rhwp-python==0.8.1` 하위 의존성: `pydantic 2.14.4`, `pydantic-core 2.50.5`, `annotated-types 0.8.0`, `typing-extensions 4.16.0`, `typing-inspection 0.4.5` (예상 밖 의존성 없음).
- 기본 설치 용량 변화(0단계 임시 가상환경 실측): `8,468 KiB` → `25,980 KiB`, **+17.1 MiB(+16.3 MB)**.
- 도구 정의 JSON 크기: `origin/main` `29,031`자 → 이 가지 `29,058`자 (**+27자**), 상한 `29,070`자 그대로(여유 12자).
- 전체 시험 실행: 로컬 3회.
  - 1차: `1 failed, 3412 passed, 4 skipped in 169.47s`. `tests/test_exit_static.py::test_only_cli_touches_the_output_stream` 실패(새 코드의 `stdout` 속성 사용). 기존 시험을 고치지 않고 `os.pipe()`/`os.read`/`os.write`로 바꿈.
  - 2차: `3413 passed, 4 skipped in 164.74s`.
  - 3차: Windows CI 실패를 고친 뒤(가짜 자식이 글자를 UTF-8 바이트로 직접 쓰도록 시험만 수정) `3413 passed, 4 skipped in 162.13s (0:02:42)`.

## 변경 파일 목록

`git diff --name-only origin/main..HEAD` 기준(커밋 뒤 확인):

- `pyproject.toml`
- `src/ohbuba/tools/_hwp_worker.py` (새 파일)
- `src/ohbuba/tools/descriptions/doc_read.md`
- `src/ohbuba/tools/doc_read.py`
- `tests/test_doc_readers.py` (`.hwp`·`.hwpx` "승인 대기" 경우 2개만 제거)
- `tests/test_doc_readers_hwp.py` (새 파일)
- `reports/doc-readers-hwp/report.md` (새 파일)

기존 `reports/doc-readers/report.md`는 고치지 않았습니다.

## 충돌과 한계

- PR #125(작업대 2단계), #126, #127은 이미 `origin/main` `8c9fc6e`에 병합되어 있어 `registry.py`·`test_descriptions.py` 충돌은 없습니다. `test_descriptions.py`는 수정하지 않았습니다.
- Linux에서 `rhwp-python==0.8.1` wheel은 시스템 `libfreetype.so.6`이 있어야 자식의 우회로 불러올 수 있습니다. 시스템 라이브러리가 없으면 "한글 파서 환경 오류"로 알립니다. macOS·Windows에서의 불러오기 여부는 확인하지 못했습니다.
- 암호화된 `.hwpx`는 ZIP 암호화 플래그로 거부합니다. 다른 방식(예: ODF식 암호화 목록)으로 암호화된 `.hwpx` 실물은 확인하지 못했고, 그런 파일은 `rhwp` 오류 메시지를 보고 분류합니다.
- 표·각주·머리말 등이 텍스트 추출에 얼마나 포함되는지는 형식별 포함 여부를 따로 재지 않았고, 머리말에 일부만 나올 수 있다고 표시합니다.
- 자식에게 넘기는 경로는 작업 공간 파일 시스템의 실제 경로입니다. 가상 파일 시스템은 쓰지 않는 구성입니다.

## 다음 단계

보고서 끝에서 멈춥니다. 사용자가 "다음"이라고 하면 시작합니다. 사용자가 Draft PR을 검토하고 `main` 병합 여부를 정합니다.
