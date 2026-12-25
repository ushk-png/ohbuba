# main 윈도우 CI 실패 3건

## 한 줄 결론
세 건을 모두 고쳤고, 수동 전체 실행에서 윈도우 3개 작업(locale 포함)을 비롯한 7개 작업이 모두 통과했습니다. 제품 코드(`src/`)는 바꾸지 않았습니다.

## 통과 기준 표
| 실패 | 원인 | 고친 곳 | 결과 |
|---|---|---|---|
| `test_step_label.py` 5개(locale 작업) | `text=True`에 `encoding`이 없어 지역 인코딩으로 읽음 | 두 `subprocess.run`에 `encoding="utf-8"` | 통과 |
| `test_opencode_check.py` 1개 | 시험의 `write_text`가 윈도우에서 CRLF를 써서 첫 줄까지 바뀐 것으로 셈(`+2 −1`) | LF 바이트로 씀. 단언을 `+1`에서 `+1 −0줄`로 좁힘 | 통과 |
| `test_relay_coding_mode.py` 1개 | 시험 프로세스가 `state.db`를 닫지 않음(WinError 32) | `evals/phase1/harness.py`가 연결을 닫음 | 통과 |

## 시험 결과
- 재현(macOS): `LANG`/`LC_ALL`을 `C`, `en_US.ISO8859-1`, `ko_KR.eucKR`로 하고 `PYTHONUTF8=0`이면 같은 5개가 실패했고, 고친 뒤 통과했습니다.
- 재현: 같은 내용을 CRLF로 쓰면 `+2 −1`, LF로 쓰면 `+1 −0`이었습니다.
- 재현: 임시 폴더를 지우기 직전 `lsof`로 `state.db`가 열려 있었고, 고친 뒤에는 열린 파일이 없었습니다.
- `ruff check .` 통과, 전체 `pytest -q -n auto` 1번(macOS): 5141 passed, 3 skipped, 1 xfailed.
- 수동 전체 실행 1번: windows py3.11·py3.13·py3.13 locale 각 5033 passed, 109 skipped, 1 xfailed. macOS 2개, ubuntu 2개도 성공.
- 실제 모델 호출 0번.

## 언제부터 실패였나
이번 main(3b673a1)에서 처음 생긴 것이 아니라, 각 시험을 넣은 PR부터 실패였습니다(main 실행의 locale 작업 로그).
- relay: #225부터(883fef2 실행에서 확인)
- step_label: #235부터(9a2cbed 실행에서 확인)
- opencode_check: #237에서 들어옴. #237의 main 실행은 취소되어 3b673a1에서 처음 확인

PR 검사는 ubuntu만 돌아서 병합 전에는 드러나지 않았습니다.

## 결정한 것
- 2번은 지시의 두 갈래(저장소 설정, 제품 코드) 어느 쪽도 아니었습니다. 시험용 저장소는 이미 `core.autocrlf=false`이고, 파일 바이트가 실제로 바뀌었으므로 git과 제품의 계산이 맞습니다. 그래서 `tests/gitrepo.py`가 아니라 시험의 파일 쓰기를 고쳤습니다.
- 3번은 자식 프로세스 문제가 아니었습니다(스크립트는 `proc.wait`로 끝까지 기다립니다). 열어 둔 것은 시험 쪽의 세션 기록 연결과 읽기용 연결이었습니다. `harness.py`는 `evals/`의 평가 도구이고 제품 코드가 아닙니다.
- 편의 영향: 사용자가 할 일은 늘지 않습니다.

## 한계
- 윈도우는 로컬에서 못 돌렸습니다(이 컴퓨터는 macOS). 윈도우 결과는 CI 실행에서 확인한 것입니다. 지시에 적힌 로컬 ubuntu 확인도 같은 이유로 macOS에서 했습니다.
- 속도 시험(`test_conv_safety_memory.py`)은 지시대로 건드리지 않았습니다. 이번 실행에서는 통과했지만 불안정은 남아 있습니다.
