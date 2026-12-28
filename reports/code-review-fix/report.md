# 코드 검토 수정 PR 1(High 3건) 1단계 보완 보고서

**한 줄 결론:** PR #326(`fix/code-review-high-3`)의 1단계 작업 트리 수정(sed/awk 허용 목록, 재실행 복사본의 벗어나는 심볼릭 링크 제거, web_fetch 같은 출처 리다이렉트 허용)에 맞춰, `fb0143f`에서 이 PR이 직접 추가한 시험 2건을 새 규칙에 맞게 갱신했다. `origin/main`의 기존 시험은 한 줄도 지우거나 약화하지 않았다. `ruff check .`, 타깃 시험 363 통과, 전체 `pytest -q` 7,839 통과.

## 통과 기준

| # | 항목 | 결과 | 확인 방법 |
| --- | --- | --- | --- |
| 1 | 실패한 2개 시험이 `fb0143f`(PR #326)에서 추가된 자체 시험인지 확인 | 확인 | `git log -S` 결과 두 시험 모두 `fb0143f`에서 처음 등장, `git grep origin/main`에는 없음 |
| 2 | `sed 'y/abc/wxe/' f.txt`는 `is_read_only=False` | 통과 | `test_readonly_shell_transliterate_y_is_outside_allowlist` |
| 3 | 흔한 읽기 명령(`sed -n '1,10p'`, `sed 's/foo/bar/g'`, `sed -n '1,20p'`, `awk '{print $1}'` 등)은 `is_read_only=True` | 통과 | `test_readonly_shell_keeps_normal_sed_and_awk_read_only`, `test_readonly_shell_allowlist_keeps_common_sed_awk_reads` |
| 4 | 깨진 링크·외부/원본을 가리키는 링크가 있어도 재실행이 예외 없이 끝나고, 복사본에서 위험한 링크가 지워져 원본·외부 쓰기가 막힘 | 통과 | `test_rerun_pre_edit_tests_handles_broken_and_external_symlinks` 갱신 |
| 5 | `origin/main` 대비 시험 삭제·약화 0건 | 확인 | `git diff origin/main -- tests/` 삭제 줄 0 (`numstat`: +120, +145, +50 / -0, -0, -0) |
| 6 | `safety/gate.py`, `card_cuts.py`, `shellrisk.py` 미수정 | 확인 | `git diff origin/main --name-only`에 없음 |
| 7 | `ruff check .`, 타깃 시험, 전체 `pytest -q` | 통과 | 아래 시험 결과 |

## 시험 결과

- `ruff check .`: All checks passed
- 타깃 `pytest tests/test_card_reduction_a1.py tests/test_verify_status.py tests/test_web_fetch.py tests/test_shell_read_only_groups.py tests/test_fewer_cards.py`: 363 통과, 1 건너뜀(macOS 전용 키체인 확인, 원래부터 건너뜀), 11.46초
- 전체 `pytest -q` (로컬 1회): 7,839 통과, 5 건너뜀, 5 xfailed, 726.46초 (12분 06초)
- 실행 환경: `PYTHONPATH=<작업 폴더>/src`, `SHELL=/bin/bash`, 전용 venv, Linux
- 수동 전체 CI 실행 0회, 실제 모델 호출 0회

## 결정한 것

- `test_readonly_shell_keeps_normal_sed_and_awk_read_only`의 매개변수 목록에서 `sed 'y/abc/wxe/'` 한 항목만 빼고, 같은 명령을 `is_read_only=False`로 검증하는 새 시험을 따로 두었다. `y`는 허용 목록(`p`, `d`, `=`, `q`, `w`·`e` 없는 `s`) 밖이다. 이 시험은 PR #326 자체 시험이라 `origin/main` 시험은 건드리지 않았다.
- `test_rerun_pre_edit_tests_handles_broken_and_external_symlinks`는 예전에는 복사본에 깨진 링크와 외부 링크가 "남아 있음"을 확인했다. 새 규칙은 복사본 밖을 가리키는 링크를 지우므로, 복사본 안에서 깨진 링크·외부 링크·원본 파일을 가리키는 절대 링크가 없음을 확인하고, 그 이름으로 써도 외부 파일과 원본 파일이 그대로인지 확인하도록 바꿨다. 복사본 안의 상대 링크는 남아 읽을 수 있는지도 확인한다. 원본 저장소의 링크 자체는 그대로 남는지도 확인한다.
- 사용자가 해야 할 일은 늘지 않았다(시험과 보고서만 바뀜).

## 측정

- 전체 시험 1회, 타깃 시험 2회(수정 전 실패 확인 1회, 수정 후 1회), `ruff` 1회.

## 충돌과 한계

- 첨부 지시서 `OhBuba-B-code-review-instruction.md` 원문은 이 작업 환경에서 직접 열 수 없었다. 위임받은 작업 설명에 적힌 1단계 절차와 규칙대로 진행했다.
- `readonly_shell.py`의 `_SED_WRITE_RE`는 허용 목록 전환 뒤 쓰이지 않게 되었다. 동작에는 영향이 없고 `ruff`도 문제 삼지 않아 이번 커밋에서는 지우지 않았다.
- macOS·Windows에서는 돌리지 않았다.

## 다음 단계

- 2단계는 시작하지 않았다. 사용자가 다음 단계를 지시하면 진행한다. main 병합은 하지 않았다.
