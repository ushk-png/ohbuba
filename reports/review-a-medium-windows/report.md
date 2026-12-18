# 점검 A 중간(4) Windows·시험 빈틈 수정 보고서

**한 줄 결론:** CI에 기본 로캘 Windows 작업을 더해 실제로 드러난 인코딩 문제(검사 실행기가 자식 파이썬의 한글 출력을 깨뜨림)를 고쳤고, 하위 프로세스 출력 인코딩과 `D:\` 같은 드라이브 루트 판정도 고쳤다. 시험이 한 번도 부르지 않던 흐름에 시험을 붙이다가 문맥 초과 때 사용자 질문이 빠지던 실제 버그를 찾아 고쳤다. PowerShell 한글 출력은 GitHub의 Windows에서는 고치기 전에도 깨지지 않아 재현하지 못했다. main(#72 포함)을 합친 뒤 전체 시험은 2949 통과·1 건너뜀(Linux, Python 3.13, 345초)이다.

## 통과 기준

| # | 점검 항목 | 고친 것 | 시험 |
| --- | --- | --- | --- |
| 1 | 7절 #11 CI가 UTF-8 모드만 돌림 | CI에 Windows·Python 3.13 작업 하나를 더해 `PYTHONUTF8=0`(기본 로캘)으로 돌린다(작업 이름 끝 ` / locale`). 이 작업이 처음 돈 결과(고치기 전 커밋 2399fc8)로 아래 두 가지를 더 고쳤다. `portinfo._run`, `service._run`은 `encoding="utf-8", errors="replace"`로 푼다. `update.py`는 이미 바이트를 받아 같은 방식으로 풀고 있어 두었다 | `test_port_and_service_helpers_survive_undecodable_output`. 고치기 전: `UnicodeDecodeError` |
| 1a | (기본 로캘 작업이 찾음) 검사 실행기의 자식 출력 | `checks/runner.py`의 `run_command`, `run_module_full`은 자식 출력을 UTF-8로 푸는데, 자식 파이썬은 기본 로캘(한국어 Windows는 cp949)로 출력해 시험·린트 결과의 한글이 깨졌다. 자식에게 `PYTHONIOENCODING=utf-8`을 준다(표준 출력만 바뀌고 사용자 시험의 파일 읽기는 그대로) | `test_check_runner_reads_korean_output_whatever_the_child_encoding`(자식 인코딩을 cp949로 두고 어느 OS에서나 돈다). 고치기 전: 출력이 `�˻� ��`로 깨짐. CI에서는 `test_proctree.py`의 기존 시험이 같은 이유로 실패했다 |
| 1b | (기본 로캘 작업이 찾음) 시험 쪽 인코딩 | 한글이 든 `config.yaml`을 인코딩 없이 읽던 시험 7곳(`test_rev22_approval_scope.py` 5, `test_rev25_safety_followup.py` 1, `test_usability.py` 1)에 `encoding="utf-8"`을 적었다. 시험이 돌리는 스크립트 안의 읽기·쓰기도 같다 | 제품 코드 문제가 아니라 시험 코드 문제 |
| 2 | 7절 #12 PowerShell 출력 인코딩 | PowerShell 명령 앞에 `[Console]::OutputEncoding`을 UTF-8로 맞추는 줄을 붙인다(실패해도 명령은 계속) | `test_powershell_output_keeps_korean`(Windows에서만). 고치기 전 커밋(2399fc8)을 먼저 올렸는데 **Windows CI 세 작업 모두에서 고치기 전에도 통과**했다. GitHub의 Windows가 이미 UTF-8 코드 페이지로 출력하는 것으로 보인다. 한국어 Windows(cp949)에서 깨지는지는 여전히 추정이고, 고친 줄은 그 경우를 위한 것이다 |
| 3 | 7절 #13 드라이브 루트 판정 | `D:`, `D:/`와 그 바로 아래 한 단계(`D:/data`)는 "사용자가 말한 경로"로 보기에 너무 넓다고 판정한다. 더 깊은 경로(`D:\data\proj`)는 전처럼 근거가 된다 | 어느 OS에서나 도는 문자열 시험 6개. 고치기 전: 5개 실패 |
| 4 | 7절 #19 시험이 부르지 않던 흐름 | 문맥 줄이기(`_compact_request`), Telegram 오류 설명과 연결 점검(`explain`, `_probe`), 도구 가져오기(`import_path`), 웹 도구 목록(`tools_api`)에 시험을 붙였다. `pip_install`은 그 사이 `test_2f6a_update.py`에 시험이 생겼다 | `tests/test_review_a_windows.py` |
| 5 | (새로 찾음) 문맥 줄이기가 질문을 버림 | `_compact_request`가 "이번 턴의 시작"을 마지막 사용자 역할 메시지로 잡는데, 그것은 늘 코드가 끝에 붙이는 꼬리 상태였다. 그래서 줄인 요청에는 시스템 지시와 꼬리 상태만 남았다. 꼬리 상태·재촉·검사 재시도 쪽지(코드가 쓴 사용자 역할 메시지)는 건너뛰고 사용자가 쓴 메시지를 찾는다 | 문맥 초과 시험 3개. 고치기 전: 2개 실패 |
| 6 | 7절 #20 건너뛰는 시험 | 아무것도 하지 않던 `skipif(... and False)`를 지우고, 건너뛰던 "자동 모드에서도 상한은 그대로" 시험을 하루 상한·시간 상한 두 시험으로 실제로 만들었다. 링크를 거친 PowerShell 명령(`Get-Content` 등)도 실행 전에 거부되는지 시험한다 | `tests/approval_2c/test_auto_remote_misc.py`, `tests/test_2f7_protected_links.py` |
| 7 | (main 시험이 찾음) Windows의 "직접 실행" 판정 | `safety/cardfacts.runs_program`이 `C:\...\python.exe 파일.py`, `python.exe`, `py`, `.\a.exe`를 프로그램 실행으로 알아보지 못해, Windows에서는 만든 프로그램을 돌려 봐도 답에 "실행해 확인하지 않음"이 붙었다. Windows 모양을 더했다. `py -m pytest`처럼 시험·모듈 실행은 전처럼 빼다 | `test_windows_program_runs_are_recognised` 12개(어느 OS에서나). 고치기 전: 6개 실패. Windows CI에서는 `test_ran_program_directly_is_not_reported_as_unrun`이 같은 이유로 실패했다 |

## 시험 결과

- `ruff check src tests/test_review_a_windows.py tests/test_2f7_protected_links.py tests/approval_2c/test_auto_remote_misc.py` 통과.
- 고치기 전(`src`만 되돌림) 새 시험 중 8개가 실패하는 것을 확인했다: 문맥 줄이기 2, 드라이브 루트 5, 인코딩 1.
- `pytest -q tests/test_review_a_windows.py`: 24 통과, 1 건너뜀(Windows 전용 시험).
- `pytest -q` 전체: main을 합치기 전 2910 통과·1 실패(main에서도 나던 실패), 합치고 Windows 시험을 고친 뒤 2949 통과·1 건너뜀, 345초.
- 고치기 전 커밋 2399fc8의 CI: Windows py3.13 / locale(기본 로캘)에서 10건 실패. 묶음 A 실패 2건(아래), 검사 실행기 출력 1건, 시험의 인코딩 없는 읽기 7건. Windows py3.11·py3.13(UTF-8)은 묶음 A 실패 2건뿐이다. 실패는 `test_beginner_checks.py::test_a6_binary_result_is_listed_and_not_offered_for_git_apply`이며 이번 변경을 되돌려도 똑같이 실패한다.
- macOS, Windows, Python 3.11, 기본 로캘 작업은 CI로 확인한다.

## 결정한 것

1. **기본 로캘 작업은 하나만:** Windows·Python 3.13 하나만 `PYTHONUTF8=0`으로 더 돌린다. 나머지는 전처럼 UTF-8 모드다.
2. **PowerShell 머리 줄은 실패해도 넘어간다:** `try { … } catch { }`로 감싸 콘솔이 없는 환경에서도 명령이 그대로 돈다.
3. **드라이브 판정은 모양으로:** 어느 OS에서 돌든 `X:` 모양 경로는 Windows 드라이브로 본다. POSIX에서 `D:`라는 폴더 이름을 쓰는 경우는 드물어 받아들였다.
4. **코드가 쓴 사용자 역할 메시지는 머리말로 구별:** 꼬리 상태의 머리말을 `context.TAIL_HEADER` 상수로 빼고, 검사 재시도 쪽지에 `[완료 검사 실패]` 머리말을 붙였다(모델에게 보이는 글은 머리말 한 줄만 달라짐).
5. **`run_dev`는 시험을 더하지 않았다:** 하는 일이 감독자(`Supervisor`)를 띄우는 연결뿐이고, 감독자는 `test_m1.py`가 시험한다.

## 기존 시험에서 바꾼 것

- `tests/approval_2c/test_auto_remote_misc.py`: 늘 건너뛰던 `test_c17_hard_limits_stay_in_auto_mode`를 실제로 도는 두 시험으로 바꿨다.
- `test_rev22_approval_scope.py`, `test_rev25_safety_followup.py`, `test_usability.py`: 파일 읽기·쓰기에 `encoding="utf-8"`만 적었다. 검사하는 내용은 같다.
- `tests/test_beginner_checks.py`(#73·#72에서 온 시험, 사용자 요청으로 이 PR에서 고침): Windows에서 늘 실패하던 두 시험을 세 OS에서 돌게 했다. `test_a6_compiled_executable_is_marked_as_byproduct`는 Windows의 gcc가 만드는 `scores.exe`를 보고, gcc가 없는 컴퓨터에서는 건너뛴다. `test_ran_program_directly_is_not_reported_as_unrun`은 PowerShell에 없는 `| cat`(PowerShell의 `cat`은 파일 읽기) 대신 어디서나 도는 `| sort`로 파이프를 건다. 검사하는 내용은 같다. 이 시험이 Windows에서 실패하던 나머지 이유는 제품 쪽 판정(통과 기준 7)이었다.

약하게 만든 시험은 없다.

## 충돌과 한계

- **main의 실패:** #73이 병합된 뒤로 한글 파일 이름 시험(`test_a6_binary_result…`)이 모든 OS에서 실패했다. #72가 `core.quotepath=false`로 고쳐 병합됐고(2026-12-18 20:13 UTC), 이 PR에 main을 합쳤다. 합친 뒤 이 컴퓨터에서 실패가 없다.
- PowerShell 한글 시험은 Windows CI에서만 돈다. 한국어 Windows(cp949) 실제 컴퓨터에서는 돌려 보지 못했다.

## 다음 단계

중간 5 화면·기타, 그 뒤 낮음 51건.
