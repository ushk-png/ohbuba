# 2F-54 PR 3 전 권한 분리 보고서: 비git 편집 허용, 폴더 읽기 세션 허용, 안내를 대화별로

## 한 줄 결론
PR 1c에서 "상한 2 전에 정해야 할 위험"으로 보고한 세 가지(`_nongit_ok`, `AllowLedger`의 세션 허용 항목, `_notes`)를 대화별로 나눴다. 사용자 지시("PR 3 전에 나눠줘")에 따른 것이다. 한 대화에서 한 허용이 다른 대화로 새지 않는다. 기존 시험 수정 0개, 전체 통과.

**이 PR은 PR 1c(#174) 위에 쌓았다.** #174가 병합되기 전에는 이 PR의 diff에 #174의 커밋이 함께 보인다. 기준 브랜치는 `feat/conv-ctx-gate`로 열었으니, #174를 먼저 병합하면 된다(병합 후 기준을 `main`으로 바꾸면 이 PR만 남는다).

## 바꾼 것
| 대상 | 이전 | 이후 |
|---|---|---|
| `_nongit_ok` (비git 편집 경고를 허용했는가) | 프로세스 전체에서 한 번 허용하면 모든 대화에 적용 | 허용한 대화에서만 적용(`RunState.nongit_ok`). 실행이 바뀌어도 그 대화 동안 유지 |
| `AllowLedger`의 세션 항목(`grant_folder_read`를 실행 번호 없이 부른 것) | 프로세스 전체 | 만든 대화에서만 맞음(`AllowEntry.conv`, 저장하지 않음). 실행 한정 항목(`scope="run"`, 실행 번호가 키)은 그대로 |
| `_notes` (답 본문에 붙일 안내) | 프로세스 전체 한 목록 | 대화별 목록(`RunState.notes`). 한 대화의 실행 끝이 다른 대화의 안내를 가져가지 않음 |
| 대화를 떠날 때 | 위 허용들이 남음 | 떠나는 대화의 실행 상태와 세션 허용 항목을 함께 버림(`forget_conversation`이 `AllowLedger.clear_session(대화)`도 부름). 이전에는 `AllowLedger.clear_session()`을 부르는 곳이 없었다 |

대화를 모르는 쪽(대화 번호 함수가 없는 `AllowLedger`)은 이전처럼 모든 세션 항목이 어디서나 맞고 `clear_session()`은 모두 지운다. 그래서 기존 시험이 그대로 통과한다.

## 통과 기준
| 기준 | 결과 | 확인 |
|---|---|---|
| 기존 시험 불변 | 통과 | `pytest -q -n auto` 4149 통과·3 건너뜀, 기존 시험 수정 0개 |
| A의 세션 폴더 읽기 허용이 B에 안 맞음 | 통과 | `test_session_folder_read_allowed_in_a_does_not_apply_in_b` |
| 실행 한정 항목은 그대로, 다른 대화 세션 항목은 남음 | 통과 | `test_run_scoped_entries_are_unchanged_and_clear_session_keeps_other_conversations` |
| 대화 번호 함수가 없으면 이전과 같음 | 통과 | `test_ledger_without_conversation_function_behaves_as_before` |
| `_nongit_ok`와 안내가 대화별 | 통과 | `test_nongit_edit_warning_allowance_and_notes_are_per_conversation` |
| 새 대화에서 이전 대화의 세션 허용이 사라짐 | 통과 | `test_new_conversation_drops_the_old_conversations_session_allowances` |

## 시험 결과
`ruff check .` 통과, `pytest -q -n auto` 전체 통과(새 시험 5개). 실제 동시 실행은 PR 3 이후라 못 돌렸고, 두 대화는 `conversation_id`를 바꿔 번갈아 쓰는 방식으로 확인했다.

## 결정한 것·사용자 영향
- **사용자에게 보이는 변화(허용이 줄어드는 쪽)**: 새 대화를 시작하면 이전 대화에서 눌렀던 "비git 폴더 편집 경고 허용"과 "이 폴더 읽기 이번 세션 허용"이 사라져, 같은 상황에서 카드가 한 번 더 뜰 수 있다. 2F-51의 "이번 대화 허용 규칙은 새 대화에서 사라진다"와 같은 방향이다. 사용자가 할 일은 새 대화마다 한 번 더 누르는 정도로 늘 수 있고, 기본값·자동 처리로 줄일 방법은 새 대화에서 허용을 이어 가는 것뿐이라 안전 원칙과 맞지 않아 택하지 않았다.
- 코드 변경: `safety/allow_ledger.py`, `safety/run_state.py`, `safety/gate.py`. 새 설정·저장 형식(대화 번호는 파일에 쓰지 않음)·의존성 없음.

## 옮기지 않은 것 (PR 1c 표에서)
`_learn_offered`, `_approved_kinds`, `_mode_hint_shown`, `_nongit_new_noted`, `_shell_note_shown`은 안내·제안 횟수라 허용이 새는 문제가 아니어서 옮기지 않았다. 안전에는 영향이 없다.

## 측정
없음.

## 충돌과 한계
- 위 변화는 새 대화에서 카드가 더 뜰 수 있다는 점을 사용자가 알고 있어야 한다.
- 죽은 코드 보고: 없음(이전에 부르는 곳이 없던 `AllowLedger.clear_session`을 이번에 쓰기 시작했다).

## 다음 단계
PR 3(대화별 실행 잠금과 설정 `limits.max_concurrent_conversations`). **시작 전에 설정 키 이름을 확인받는다.** 사용자가 "다음"이라고 해도 이름 확인이 먼저다.
