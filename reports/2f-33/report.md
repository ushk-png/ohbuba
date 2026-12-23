# 2F-33 문서 읽기 전 형식 자식 프로세스 전환 (Rev 2.55) 보고서

## 한 줄 결론

PDF·Word(.docx)·Excel(.xlsx) 읽기를 한글과 같은 격리 자식 프로세스(`-I`, `stdin=DEVNULL`, 프로세스 묶음)로 옮겼고, 같은 샘플 42건의 결과가 전환 전(`origin/main` `44ffd9e`)과 바이트 단위로 같으며, `ruff check .`와 전체 `pytest -q`(3,487 passed, 4 skipped)가 통과했다. `main`에는 병합하지 않았다.

## 통과 기준 표

| # | 기준 | 결과 |
| --- | --- | --- |
| 1 | PDF·Word·Excel·한글 모두 자식 프로세스에서 읽고, 본체에 `pypdf`·`docx`·`openpyxl`·`rhwp`가 올라오지 않음 | 통과. 깨끗한 하위 프로세스에서 형식별 `doc_read`를 실행한 뒤 `sys.modules`에 네 모듈이 없음을 확인(`test_parent_process_never_loads_parser_libraries`). 자식 실행 인자(`-I`, `stdin=DEVNULL`, 프로세스 묶음, 비밀 환경변수 제외) 확인 |
| 2 | 같은 샘플 결과 글자 단위 동일 | 통과. 42건 결과 JSON이 바이트 단위로 같음(아래 비교 방법) |
| 3 | 형식별 가짜 자식: 멈춤·죽음·깨진 JSON·아주 긴 출력 | 통과. PDF·Word·Excel 각각 멈춤→시간 초과 알림+종료 확인, 종료 코드 3→파서 오류, 깨진 출력 5종→파서 오류, 긴 출력→상한에서 중단+종료 확인 |
| 4 | 기존 거부 동작 같은 이유 문장 | 통과. 매크로·구형·암호·위장·압축 폭탄·20MB 초과 사례가 기준 결과에 포함되어 동일. 사전 검사 거부 5종은 자식을 띄우기 전에 끝남(`Popen` 호출 0회) |
| 5 | 읽기 판정과 외부 데이터 표시 동일 | 통과. 기존 시험 유지, 형식별 작업 공간 밖·심볼릭 링크 탈출·승인 카드·외부 데이터 머리말 시험 추가 |
| 6 | `DEFINITIONS_MAX_CHARS`와 `descriptions/doc_read.md` 불변 | 통과. 상수 `29_070` 그대로, 도구 정의 크기 `29,058`자 그대로, 설명 문서 변경 없음 |
| 7 | 기존 시험을 약하게 만들지 않음 | 통과. `tests/test_doc_readers.py`는 사용자 결정대로 Excel 시험 1건의 대상만 옮기고 검증은 그대로 둠. 다른 기존 시험 파일은 바꾸지 않음 |
| 8 | `ruff check .`, `pytest -q` 통과 | 통과 |
| 9 | 세 OS CI | 첫 CI(`89ee0bf`): ubuntu·macOS 통과, Windows 3개 작업 실패(시험 도우미 문제, 아래 "검토 뒤 수정"). 수정 뒤 CI 결과는 아래 "검토 뒤 수정"에 적음 |

## 0단계 표 (코드 변경 전, `origin/main` `44ffd9e`)

| # | 항목 | 확인 결과 |
| --- | --- | --- |
| 1 | `doc_read.py` 구조 | PDF `_read_pdf`(322-411행), Word `_read_docx`(432-522행, 각주 414-429행), Excel `_read_xlsx`(560-690행), Office ZIP 사전 검사 `_validate_office_zip`(191-320행), 스레드 시간 제한 `_run_with_timeout`(1070-1082행), `.txt` `_read_txt`(693-750행), 한글 자식 호출 `_run_hwp_worker`(905-1022행) |
| 2 | 공통 vs 한글 전용 | 공통: `[sys.executable, "-I", 진입점, ...]`, `stdin=DEVNULL`, `group_kwargs()`, 허용 목록 환경변수, `os.pipe()`/`os.read` 상한 읽기, 표준 오류 버림, 시간 감시와 `kill_tree`, JSON 검증. 한글 전용: `rhwp`, `libfreetype` 우회, OLE 머리글 속성, 한글 오류 코드 |
| 3 | 영향 받는 기존 시험 | `tests/test_doc_readers.py` 488-504행(본체 `openpyxl` monkeypatch) 1건. `.txt` 시간 제한 시험(439-478행)은 스레드 제한을 그대로 써서 영향 없음. `test_doc_readers_hwp.py`는 한글 경로 유지로 영향 없음 |
| 4 | `-I`에서 라이브러리 불러오기 | `pypdf 7.4.0`, `python-docx 1.2.0`, `openpyxl 3.1.5` 정상 |
| 5 | 자식 시작 시간 | 아래 측정 참조 |

0단계에서 지시서 가정과 다른 점 3가지는 이전 보고에서 알렸고, 사용자가 제안대로 진행하라고 결정했다(아래 "결정한 것").

## 비교 방법 (통과 기준 2)

1. 코드를 바꾸기 전 `origin/main` `44ffd9e` 상태에서 `tests/test_doc_readers.py`의 샘플 생성 함수로 작은 PDF·DOCX·XLSX·TXT를 임시 폴더(임시 HOME)에 만들었다. 여러 쪽 PDF(글자 없는 쪽 포함), 표·머리말·꼬리말·각주가 있는 Word, 외부 링크 Word, 병합 셀·수식·캐시 값이 있는 Excel, 긴 문서로 자르기, 쪽·시트·행 지정, 범위 오류, 상한 초과, 암호 PDF, 위장·매크로·OLE·압축 폭탄, 구형·매크로 확장자, 없는 파일을 포함한다.
2. 42개 호출마다 `DocRead.run`의 성공 결과(`ok`, `text`, `truncated`, `meta`) 또는 `ToolError`의 세 문장(`what`, `why`, `next_step`)을 JSON으로 저장했다(`baseline.json`, SHA-256 `d818fa31…fe9b`).
3. 전환 뒤 같은 스크립트를 다시 돌려 `after.json`을 만들고 `cmp`로 비교했다. 두 파일은 바이트 단위로 같고 SHA-256도 같다.
4. 비교 스크립트와 결과 JSON은 저장소 밖 임시 폴더에만 두었고 커밋하지 않았다.

## 시험 결과

- `ruff check .`: 통과.
- 관련 시험(`tests/test_doc_readers.py`, `tests/test_doc_readers_hwp.py`, `tests/test_doc_readers_child.py`, `tests/test_exit_static.py`, `tests/test_descriptions.py`): `222 passed, 2 skipped`(15.82초, `rhwp-python` 미설치로 실제 한글 시험 2건 건너뜀).
- 전체 `PYTHONPATH=src /workspace/ohbuba-2b-venv/bin/pytest -q -p no:cacheprovider` 1회: `3,487 passed, 4 skipped in 175.09s`, 실패 0.
- 새 시험 `tests/test_doc_readers_child.py`: 66건.
- GitHub Actions CI(`89ee0bf`, PR 실행): ubuntu·macOS 4개 작업 통과. Windows 3개 작업(py3.11, py3.13, py3.13 locale)은 각각 `6 failed`(가짜 자식 멈춤·긴 출력 시험의 종료 확인 단계에서 `OSError: [WinError 87]`). 원인과 수정은 아래 "검토 뒤 수정".

## 결정한 것

1. **Excel 시험(사용자 결정 1)**: `keep_links=False`·`keep_vba=False` 검증은 그대로 두고, 본체 `tool.run`으로 실제 xlsx를 자식 프로세스로 읽어 캐시 값 `42`가 나오는지 확인한 뒤, 같은 프로세스 안에서 `_doc_worker._read_xlsx`를 직접 불러 spy가 기록한 `load_workbook` 인자를 검사하도록 대상만 옮겼다. 실제 xlsx를 자식으로 읽는 시험(`test_real_xlsx_is_read_through_child_process`: `Popen`으로 본체와 다른 PID의 자식이 1개 뜨고 시트 목록·병합 셀·수식 표시 확인)을 추가했다. 전후 줄은 아래에 적었다.
2. **`_run_with_timeout`(사용자 결정 2)**: `.txt`용으로 유지했다.
3. **상한과 암호 PDF(사용자 결정 3)**: `max_pdf_pages`, `max_excel_cells`, `max_zip_uncompressed_bytes`, `timeout_sec`를 옵션 JSON으로 자식 인자에 넘기고, `_doc_worker.py`가 형식·범위(정수 상한 1 이상 1,000,000,000 이하, `timeout_sec` 0 초과 86,400 이하, 알 수 없는 키·형식에 맞지 않는 인자 거부)를 확인한다. 맞는 값과 틀린 값 시험을 모두 붙였다. 암호 PDF는 자식 안에서 `reader.is_encrypted`로 판정하고 거부 문구 세 문장은 이전과 같으며, `decrypt`는 본체·자식 어디에도 없다(시험으로 확인).
4. **공통 실행기**: 한글 `_run_hwp_worker`의 프로세스 띄우기·출력 상한 읽기·시간 감시·정리 부분을 `_run_isolated_worker`로 뽑아 한글과 PDF·Word·Excel이 함께 쓴다. 한글 쪽 오류 문구와 인자(`_hwp_worker.py`, 인자 4개)는 그대로다. 새 추상화나 설정 항목은 만들지 않았다.
5. **오류 전달**: 자식은 거부·실패를 `{"ok": false, "what", "why", "next"}`로 내고 본체가 같은 세 문장의 `ToolError`로 되살린다. 그래서 쪽 범위 오류, 시트 없음, 상한 초과, 라이브러리 없음 안내가 이전과 같다. 자식 안의 `ToolError`는 본체와 같은 모양의 작은 예외 클래스로 두어 `ohbuba`를 import하지 않는다.
6. **본체 사전 검사**: PDF 서명 확인은 본체로 옮겨 자식을 띄우기 전에 하고(같은 문구), Office ZIP 사전 검사(`_validate_office_zip`)도 본체에서 먼저 한다. 자식은 필요한 메타 XML(각주, 병합 셀)을 얻으려고 같은 ZIP 검사를 한 번 더 한다.
7. **자식이 읽는 파일**: 지시서대로 읽기 판정을 통과한 경로를 자식에 넘기고 자식이 그 파일을 다시 읽는다. 본체가 사전 검사에 쓴 바이트와 자식이 읽는 바이트 사이에 파일이 바뀌면 다를 수 있다(한글과 같은 방식).
8. **자식 실패 문구**: 죽음·깨진 JSON·형식 오류는 `문서 파서 오류: <경로>`, 출력 상한 초과는 `<형식> 추출 결과가 너무 큼: <경로>`로 알린다. 시간 초과 문구는 이전 스레드 시간 제한 문구(`문서 읽기 시간 초과(N초)`, `문서를 읽는 데 허용된 시간을 넘었습니다.`)와 같게 했다.
9. **출력 상한**: 한글과 같이 `max(output_max_chars * 8, 256KiB)` 바이트.

## 측정 (Linux x86_64, Python 3.13.5)

형식별 자식 시작 시간(각 5회, 첫 회 / 중앙값):

| 항목 | 첫 회 | 중앙값 |
| --- | --- | --- |
| `python -I -c pass` | 11.2 ms | 10.8 ms |
| `python -I` + `import pypdf` | 91.8 ms | 91.8 ms |
| `python -I` + `import docx` | 94.2 ms | 83.8 ms |
| `python -I` + `import openpyxl` | 107.4 ms | 111.4 ms |
| `_doc_worker.py` PDF 읽기 전체 | 132.1 ms | 117.3 ms |
| `_doc_worker.py` Word 읽기 전체 | 126.2 ms | 107.3 ms |
| `_doc_worker.py` Excel 읽기 전체 | 123.0 ms | 123.4 ms |

`doc_read` 한 번 호출 전체 시간(작은 샘플, 각 5회, 첫 회 / 중앙값):

| 형식 | 전환 전(`origin/main`) | 전환 뒤 |
| --- | --- | --- |
| PDF | 3.3 / 1.2 ms | 121.9 / 121.7 ms |
| Word | 16.6 / 10.6 ms | 102.7 / 122.7 ms |
| Excel | 19.3 / 6.0 ms | 121.9 / 142.1 ms |
| TXT(본체 유지) | 0.5 / 0.4 ms | 0.7 / 0.4 ms |

가짜 자식 시간 초과·종료 확인(Linux):

| 형식 | 멈춤 자식(제한 1초): 알림까지 | 알림 뒤 종료 확인 | 긴 출력 자식: 중단까지 | 중단 뒤 종료 확인 |
| --- | --- | --- | --- | --- |
| PDF | 1.01초 | 0 ms(이미 종료) | 0.02초 | 0 ms(이미 종료) |
| Word | 1.01초 | 0 ms(이미 종료) | 0.02초 | 0 ms(이미 종료) |
| Excel | 1.01초 | 0 ms(이미 종료) | 0.02초 | 0 ms(이미 종료) |

전체 시험 1회: `3,487 passed, 4 skipped`, 175.09초.

## 변경 파일 목록

(`git diff --name-only origin/main` 기준, 보고서 포함)

- `src/ohbuba/tools/doc_read.py`
- `src/ohbuba/tools/_doc_worker.py` (새 파일)
- `tests/test_doc_readers.py`
- `tests/test_doc_readers_child.py` (새 파일)
- `reports/2f-33/report.md` (새 파일)

## `tests/test_doc_readers.py` 변경 전후 줄

변경 전(496-505행):

```python
    real_load = openpyxl.load_workbook
    def spy_load(*args, **kwargs):
        calls.append(kwargs)
        return real_load(*args, **kwargs)
    monkeypatch.setattr(openpyxl, "load_workbook", spy_load)
    res = tool.run({"path": "cached.xlsx"}, env)
    assert res.ok and "\t42" in res.text
    assert calls and all(c.get("keep_links") is False and c.get("keep_vba") is False for c in calls)
```

변경 뒤(496-517행):

```python
    real_load = openpyxl.load_workbook
    def spy_load(*args, **kwargs):
        calls.append(kwargs)
        return real_load(*args, **kwargs)
    monkeypatch.setattr(openpyxl, "load_workbook", spy_load)
    # 2F-33: Excel은 자식 프로세스(_doc_worker)에서 읽으므로 본체의 monkeypatch가 닿지 않는다.
    # 검증 내용은 그대로 두고 대상만 자식 쪽 읽기 함수로 옮긴다.
    res = tool.run({"path": "cached.xlsx"}, env)
    assert res.ok and "\t42" in res.text
    from ohbuba.tools import _doc_worker
    body, _meta = _doc_worker._read_xlsx(
        (tmp_path / "cached.xlsx").read_bytes(),
        shown="cached.xlsx",
        sheet_arg=None,
        rows_arg=None,
        limits=DocLimits(),
        deadline=time.monotonic() + 30,
    )
    assert "\t42" in body
    assert calls and all(c.get("keep_links") is False and c.get("keep_vba") is False for c in calls)
```

이 파일의 다른 줄은 바꾸지 않았다.

## OS별 차이

- 프로세스 묶음: Linux·macOS는 `start_new_session=True`로 띄우고 `os.killpg(..., SIGKILL)`로 묶음째 끝낸다. Windows는 `CREATE_NEW_PROCESS_GROUP`으로 띄우고 `taskkill /F /T /PID`로 끝낸다(`proctree.py`, 한글과 같은 코드).
- 가짜 자식 시험은 결과를 UTF-8 바이트로 `os.write(1, ...)`에 직접 써서 Windows 기본 출력 인코딩(cp949)의 영향을 받지 않게 했다. 자식 종료 확인은 Linux·macOS에서 `os.kill(pid, 0)`을 쓰고 Linux에서는 `/proc/<pid>/stat`의 좀비 상태도 종료로 본다. Windows에서는 `os.kill(pid, 0)`이 프로세스를 끝내 버리므로 `OpenProcess`·`GetExitCodeProcess`(ctypes)로 종료 코드만 본다(시험 코드에만 있음).
- 시작 시간은 Linux에서만 측정했다. macOS·Windows 시작 시간과 종료 시간은 못 돌림.
- `-I`는 스크립트 폴더를 `sys.path`에 넣지 않으므로, 라이브러리 없음 시험은 자식 안에서 import를 가로채는 실행 스크립트로 해당 라이브러리만 `ImportError`가 나게 했다.

## 충돌과 한계

- `_run_with_timeout`(`ThreadPoolExecutor`)은 본체에 남는 `.txt` 읽기에만 쓰이도록 유지했다.
- 읽기 한 번에 자식 프로세스 시작과 라이브러리 불러오기 비용(약 0.1초)이 더해진다. 위 측정처럼 작은 파일은 호출 한 번이 약 0.1초 늘어난다.
- 자식은 경로로 파일을 다시 읽으므로 본체의 사전 검사 이후 파일이 바뀌면 검사한 내용과 다를 수 있다(한글과 같음).
- Office ZIP 사전 검사는 본체에서 한 뒤 자식이 메타 XML을 얻으려고 한 번 더 한다.
- 자식이 제한 시간 안에 스스로 마감 시간을 넘기면 이전과 같은 시간 초과 문구를 JSON으로 돌려주고, 자식이 멈추면 본체가 남은 시간 뒤 묶음째 끝내고 같은 문구로 알린다.
- macOS·Windows는 로컬에서 못 돌림.

## 검토 뒤 수정

PR 검토에서 찾은 것과 고친 것이다.

1. **Windows CI 실패(시험 도우미)**: `tests/test_doc_readers_child.py`의 `_alive()`가 Windows에서도 `os.kill(pid, 0)`을 불렀다. Windows의 `os.kill`은 신호 0이어도 `TerminateProcess`를 부르므로, 자식이 이미 끝났으면 `WinError 87`로 시험이 실패하고, 자식이 살아 있었다면 시험 도우미가 자식을 끝내서 종료 확인이 저절로 통과한다. Windows에서는 `OpenProcess`·`GetExitCodeProcess`로 종료 코드만 보도록 바꿨다. 제품 코드는 바꾸지 않았다.
2. **도우미 시험 추가**: `test_alive_helper_tells_live_from_dead_without_killing`. 현재 프로세스와 살아 있는 자식은 살아 있다고 보고, 도우미가 자식을 끝내지 않으며, 끝난 자식은 끝났다고 보는지 확인한다.
3. **안 쓰게 된 상수 정리**: 이번 전환으로 `doc_read.py`에서 쓰이지 않게 된 `_SCANNED_MIN_CHARS`, `_W_NS`, `_SS_NS`, `_REL_NS`, `_PKG_REL_NS`를 지웠다(`_doc_worker.py`에 같은 값이 있다). 이번 변경 전부터 쓰이지 않던 `_HWP3_MAGIC`은 그대로 두었다.
4. **보고서 서식**: 역따옴표 앞의 `\`를 지워 코드 표시와 코드 블록이 제대로 보이게 했고, CI 결과를 적었다.

수정 뒤 로컬(Linux, Python 3.13): `ruff check .` 통과, 전체 `pytest -q` 1회 `3,488 passed, 4 skipped`(334.06초), 문서 관련 시험 `223 passed, 2 skipped`. Windows는 로컬에서 못 돌렸고 CI로 확인한다.

## 다음 단계

- 사용자가 PR과 CI(세 OS)를 확인하고 `main` 병합 여부를 정한다.
- 실제 설치 환경에서 `rhwp-python`이 있을 때 한글 시험까지 포함한 확인은 이 환경에서 건너뛰었다(2건).
