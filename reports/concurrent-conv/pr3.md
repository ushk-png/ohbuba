# 2F-54 PR 3 보고서: 동시 대화 수 설정, 대화별 실행 잠금, 대화별 대기열

## 한 줄 결론
설정 `limits.max_concurrent_conversations`(기본 1, 허용 1~2)를 추가하고, 커널의 실행 잠금을 대화별로 나누고 대화 목록을 바꾸는 구역만 전역 잠금으로 분리했다. 작업 대기열도 대화별 객체가 됐고, 대화들이 같이 쓰는 "동시 실행 자리"가 비었을 때 새 작업은 거절하지 않고 "다른 대화가 실행 중이라 순서를 기다려요"를 보이며 그 대화의 대기열에서 기다린다. **상한 2는 켜지 않았다**(값만 허용, 실제 자리는 1). 상한 1에서 동작은 그대로이며, 기존 시험 중 바꾼 것은 설정 개수를 세는 숫자 두 곳뿐이다.

## 설정 키
- 이름: `limits.max_concurrent_conversations`(사용자 확정). 기본 1, 범위 1~2(범위 밖은 설정 오류).
- 분류: 2F-50 PR-3이 이미 병합돼 있어 "한도류(바로 바뀌고 [원래대로]가 있다)"로 **고급**에 둔다. 쉬운 이름 "동시에 일하는 대화 수"와 한 줄 설명을 넣었다(`app.js`의 설명표). 첫 화면 8개에는 넣지 않았다.
- 멈춤 제안 카드(2F-50 PR-2)의 자동 제안 대상 표(`kernel/stopcard.py`의 `RULES`)에는 **넣지 않았다**(시험으로 확인).
- 설정 전수 조사 표(`reports/settings-inventory/settings-table.md`)에 182번 줄을 더했다. 이것을 세는 시험의 개수가 늘어난다.

## 바꾼 것
| 위치 | 이전 | 이후 |
|---|---|---|
| `kernel/context.py` | — | `ConversationContext.run_lock`(대화마다 자기 RLock) |
| `kernel/loop.py` | `Kernel._run_lock` 하나 | `_run_lock`은 활성 대화의 `run_lock`을 돌려주는 속성. 전역 `_list_lock`(대화 목록·활성 대화를 바꾸는 `_switch_conversation`만)을 새로 둠. 잠그는 순서는 항상 목록 → 대화. 작업 시작(`handle`)은 대화 잠금만 잡는다 |
| `gateway/queue.py` | 작업 큐 하나, 한 번에 한 작업 | `RunSlots`(동시 실행 자리, 대화들이 공유)와 대화별 `TaskQueue`. `start_next()`, `waiting_for_other` 추가. 자리가 없으면 거절하지 않고 큐에 넣음. 자리 없이 쓰면 이전과 같다 |
| `gateway/conv_state.py`, `hub.py` | `Gateway.queue` 하나 | 대화별 작업 상태(`TaskState`)가 자기 큐를 가진다. `Gateway.queue`는 활성 대화의 큐(이전 이름 그대로). 생성자에 `max_concurrent` 추가, `cli.py`가 설정 값을 넘긴다 |
| `ENABLED_MAX_CONCURRENT = 1` | — | `gateway/queue.py`의 상수. 설정이 2여도 실제 자리는 1(PR 8에서 2로 바꾼다) |

대기열 길이(`queue.max_waiting`)는 대화마다 따로 센다(시험으로 확인). 상한 1에서 대화 전환·새 대화가 실행 중에 막히는 동작(`ConversationBusy`)은 그대로다.

## 통과 기준
| 기준 | 결과 | 확인 |
|---|---|---|
| 상한 1에서 기존 시험 불변 | 통과 | `pytest -q -n auto` 4207 통과·3 건너뜀. 바꾼 기존 시험 아래 참고 |
| 설정 기본 1, 1과 2 허용, 0·3·-1 거절 | 통과 | `test_setting_defaults_to_1_accepts_1_and_2_and_rejects_the_rest` |
| 고급·한도류이고 자동 제안 대상 아님 | 통과 | `test_setting_is_a_limit_kind_advanced_item_and_not_an_auto_suggestion_target` |
| 상한 2는 값만 허용, 실제로 켜지지 않음 | 통과 | `test_cap_2_is_accepted_as_a_value_but_not_turned_on_yet` |
| 상한 1에서 두 대화가 겹치지 않음 | 통과 | `test_with_cap_1_two_conversations_never_run_at_once_and_the_second_waits_in_its_own_queue` |
| 대기열 길이가 대화별 | 통과 | `test_waiting_limit_is_per_conversation` |
| 상한 초과 때 거절하지 않고 안내 | 통과 | `test_over_limit_message_is_shown_instead_of_refusing` |
| 한 대화의 실행 잠금이 다른 대화를 막지 않음 | 통과 | `test_run_lock_is_per_conversation_and_list_lock_is_separate` |
| 상한 1에서 전환이 실행 중에 막히고 시작 순간에는 기다림 | 통과 | `test_switching_still_refuses_while_running_and_waits_for_the_run_lock_with_cap_1` |

## 바꾼 기존 시험(이유)
`tests/test_settings_basic_screen.py` 두 줄: 설정이 181개에서 182개로 늘어서 개수를 세는 숫자 `181 → 182`, `170 → 171`(기본 8 + 화면에서 뺀 3 + 고급)이다. 판정 기준을 약하게 한 것이 아니다. 새 설정이 표와 분류에 정확히 들어갔는지는 같은 시험이 그대로 확인한다.

## 시험 결과
`ruff check .` 통과, `pytest -q -n auto` 전체 통과(새 시험 10개). **못 돌린 것**: 대화가 둘 실제로 동시에 일하는 경로(PR 8 전이라 컨텍스트와 커널이 하나뿐), 설정 화면을 실제 브라우저로 열어 보는 확인(설정 화면 시험은 통과, 화면은 직접 못 봄), 대기 중이던 대화를 자리가 나면 자동으로 깨우는 허브의 반복 처리(자리 계산과 `start_next`만 시험, 허브 연결은 PR 8).

## 결정한 것·사용자 영향
- 상한 1에서 사용자가 보는 것은 같다. 설정 화면의 고급에 항목이 하나 늘었을 뿐 사용자가 할 일은 늘지 않는다. 상한을 2로 올려도 이 PR에서는 효과가 없다고 설명에 적었다.
- 자리 계산은 큐 안에서 하고, 허브는 안내만 보낸다. 대화를 깨우는 반복 처리는 새로 만들지 않았다(PR 8 몫, 상한 2가 켜질 때 필요).
- 새 의존성·저장 형식 변경 없음. 설정 파일에 새 키가 생기는 것은 사용자가 바꿀 때뿐이다.

## 충돌과 한계
- `RunSlots`는 지금 허브 안에 하나다. 커널의 `ConversationBusy`(실행 중 전환 막기)와 자리 계산은 서로 독립이라 상한 2에서 두 규칙이 어긋나지 않는지 PR 8에서 다시 본다.
- 죽은 코드 보고: 없음.

## 나중 PR에 넣어 둘 점검(사용자 지시, 이번 PR에서는 하지 않음)
- **PR 6·PR 8 시험 목록**: worktree 생성(`ohbuba/<앞 8자>`)과 정지 스냅샷에서 이어 가기를 컨텍스트가 둘일 때 확인한다(PR 2 보고에서 못 돌린 것).
- **PR 7 결정 항목**: 장부(ledger)를 대화별로 나눌지. 선택지는 (가) 지금처럼 프로세스 session_id 유지, (나) 대화별로 나눔(새 대화는 이전 지시·결정을 못 봄), (다) 나누되 "이어가기"로 불러올 때만 가져옴. 상한 2를 허용하기 전에 정한다.
- **PR 7 점검 목록**: 대화별로 옮기지 않은 `_approved_kinds`, `_learn_offered`, `_mode_hint_shown`, `_nongit_new_noted`, `_shell_note_shown` 등이 **허용 판정에 쓰이지 않는지** 코드로 확인한다(PR 3 전 권한 분리 보고에서 "안내·제안 횟수라 안전에 영향 없음"으로 보았으나 PR 7에서 다시 증명한다).

## 다음 단계
PR 4(`feat/conv-labels-stop`: 카드·진행·알림에 대화 표시, 대화별 중지, 정적 미리보기). 사용자가 "다음"이라고 하면 시작한다.
