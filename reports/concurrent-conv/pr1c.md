# 2F-54 PR 1c 보고서: 안전 게이트의 실행 상태와 이번 대화 허용 규칙을 대화별로

## 한 줄 결론
게이트가 실행 안에서 쌓는 값 11개를 `RunState` 한 객체로 묶어 **대화 번호별로** 보관하고, "이번 대화 허용" 규칙에 만든 대화 번호를 붙여 같은 대화에서만 맞게 했다. 대화가 하나뿐이면(상한 1) 이전과 똑같이 동작한다: 기존 시험 수정 0개, 전체 통과. 단, 같은 "이번 세션" 성격의 값 중 **일곱 가지는 일부러 옮기지 않았고**(아래 표), 그중 둘은 상한 2 전에 정해야 할 위험이다.

## 조사 기준 코드와 지금 main의 차이
`safety/`, `kernel/`, `gateway/hub.py`는 2F-52 조사 기준(`376b4a3`) 이후 바뀐 파일이 없다. (`safety/gate.py`, `safety/rules.py`, `kernel/loop.py`는 이번 PR이 처음 바꾼다.)

## 게이트의 실행당·세션당 필드 전체 표 (`safety/gate.py`, 처음에 한 조사)
"새 실행" = `Kernel`이 매 사용자 요청 시작에 `turn_external_seen = False`와 `new_run()`을 부르는 곳(`kernel/loop.py` 1649~1650줄 부근). "옮김" = 이 PR에서 `RunState`로 옮겨 대화별이 됨.

| 필드 | 의미 | 언제 지워지나(이전) | 이 PR |
|---|---|---|---|
| `run_tag` (+ `turn_external_seen` 속성) | 이번 실행의 출처 꼬리표(강·약) | 새 실행 시작 | **옮김** (대화별) |
| `canary_rung` | 미끼 파일 읽기 시도 | `new_run()` | **옮김** |
| `_run_outside`, `_run_outside_bytes` | 밖 읽기 파일 수·바이트(자동 통과 상한) | `new_run()` | **옮김** (상한 `_caps`는 설정 상수라 그대로) |
| `_run_deletes` | 카드 없는 삭제 수 | `new_run()` | **옮김** |
| `_learn_run` | 이번 실행에 카드로 허용한 종류 | `new_run()` | **옮김** |
| `auto_pushes`, `auto_deletes` | 자동 통과한 푸시·삭제 | `new_run()` | **옮김** |
| `_plan_grant` | 계획 단위 허용 | 실행 끝(`clear_plan_grant`) | **옮김** (한 대화의 허용이 다른 대화에 적용되면 느슨해지므로) |
| `_high_run`, `_high_run_msg` | 자동 모드 고위험 수(사용자 메시지가 바뀌면 다시 셈) | 메시지가 바뀔 때 | **옮김** |
| `_push_granted` | (실행 번호, 저장소) 푸시 카드 승인 | 안 지움(키에 실행 번호) | 안 옮김: 실행 번호가 키라 이미 구분됨 |
| `_learn_offered`, `_approved_kinds` | 규칙 제안을 보인 종류, 종류별 허용 횟수 | 안 지움(프로세스 동안) | 안 옮김: 옮기면 새 대화 때 초기화되어 동작이 바뀜(제안이 다시 뜸) |
| `_mode_hint_shown`, `_nongit_new_noted`, `_shell_note_shown` | 안내를 보였는가(세션당 한 번) | 안 지움 | 안 옮김: 같은 이유(동작 변경). 대화별로 해도 안전에는 영향 없음 |
| `_nongit_ok` | 사용자가 비git 편집 경고를 허용했는가 | 안 지움 | **안 옮김, 위험 표시** ↓ |
| `_notes` | 답 본문에 붙일 안내(다음 `drain_notes`가 비움) | 실행 끝에 비움 | **안 옮김, 위험 표시** ↓ |
| `AllowLedger` 세션 항목(`grant_folder_read` 등) | "이 폴더 읽기 이번 세션 허용" | 새 대화 때 안 지움(`clear_session`은 있으나 부르는 곳 없음) | **안 옮김, 위험 표시** ↓ |
| `_caps`, `_batch`, `_policy`, `_default_mode` 등 | 설정 값 | 안 바뀜 | 해당 없음 |

**상한 2 전에 정해야 할 위험(이 PR에서 고치지 않음)**
1. `_nongit_ok`: A에서 사용자가 허용한 비git 편집 경고가 B에도 적용된다(허용이 새는 방향).
2. `AllowLedger` 세션 항목: A에서 허용한 폴더 읽기가 B에서도 맞는다(같은 방향). 현재도 새 대화에서 지워지지 않는데, 대화가 하나일 때는 사용자가 이어 쓰는 같은 세션이라 보였지만 상한 2에서는 다른 대화로 샌다.
3. `_notes`: A에서 쌓인 안내가 B의 답에 붙을 수 있다(안전보다는 표시 문제).
→ 권고: 위 1~2를 대화별로 나누는 일을 PR 3(실행 잠금) 직전에 별도 PR로 하는 것이 낫다. 옮기면 새 대화 때 초기화되는 동작 변경(허용이 사라짐)이 생기므로 사용자 결정이 필요하다.

## 한 일
- `safety/run_state.py`(새): `RunState` 데이터 클래스.
- `safety/gate.py`: 위 11개 필드를 `RunState`의 속성으로 잇는 속성 11개(`_run_prop`), `conversation_fn`(지금 대화 번호) 인자, `new_run()`은 **지금 대화의 것만** 되돌림, `forget_conversation()`.
- `safety/rules.py`: `Rule.conv`(세션 규칙을 만든 대화 번호, 파일에는 저장하지 않음), `match(conv=...)`, `add(conv=...)`, `clear_session(conv=None)`(대화를 알면 그 대화 것만, 대화 번호 없이 만든 규칙은 함께 지움), `RuleStore.conversation_fn`.
- `kernel/loop.py`: 게이트와 규칙 저장소에 지금 대화 번호를 알려 주고, 대화를 떠날 때 그 대화의 실행 상태를 버린다. 새 대화 경로의 `self._rules.clear_session()` 호출 문구는 그대로다(기존 소스 검사 시험 불변).

## 통과 기준
| 기준 | 결과 | 확인 |
|---|---|---|
| 상한 1에서 기존 시험 불변 | 통과 | `pytest -q -n auto` 4144 통과·3 건너뜀, 기존 시험 수정 0개 |
| A의 세션 허용이 B에서 적용되지 않음 | 통과 | `test_a_session_allow_made_in_a_does_not_apply_in_b_and_permanent_ones_apply_in_both` |
| A의 오염(꼬리표)이 B로 새지 않음, A로 돌아오면 그대로 | 통과 | `test_taint_made_in_a_does_not_leak_into_b_and_returns_with_a` |
| B의 새 실행이 A의 꼬리표·카운터를 지우지 않음 | 통과 | `test_a_new_run_in_b_does_not_clear_as_tag_or_counters` |
| 영구 허용(폴더·전역)은 두 대화에서 같음 | 통과 | 첫 시험의 두 번째 절 |
| A의 계획 허용·고위험 수가 B에 적용되지 않음 | 통과 | `test_plan_grant_and_high_risk_count_are_per_conversation` |
| 2F-51 "새 대화에서 비우기"가 그 대화 것만 지움 | 통과 | `test_clearing_one_conversations_session_rules_keeps_the_others`, `test_with_one_conversation_leaving_it_drops_its_state_and_session_rules` |

## 시험 결과
`ruff check .` 통과, `pytest -q -n auto` 전체 통과(새 시험 8개). 대화를 "번갈아" 쓰는 시험은 `Session.conversation_id`를 바꿔 흉내 냈다. 실제 동시 실행은 PR 3 이후라 **못 돌림**.

## 결정한 것
- 대화 번호 없이(빈 글자로) 만든 세션 규칙은 이전처럼 어디서나 맞고 어느 대화 비우기에서도 지워진다. 제품 경로(`SafetyGate`)는 항상 번호를 붙이므로, 번호 없는 규칙은 직접 호출하는 시험·도구에서만 생긴다. 이 때문에 기존 시험이 그대로 통과한다.
- `RuleStore`가 자기 안에 "지금 대화" 함수를 갖는다. 기존 `clear_session()` 호출 모양을 바꾸지 않기 위해서다.
- 사용자 편의 영향: 없음(상한 1에서 동작 불변). 새 설정·저장 형식(규칙 파일에 `conv`를 쓰지 않음)·의존성 없음.

## 측정
없음.

## 충돌과 한계
- 위 표의 "위험 표시" 3건은 이번에 고치지 않았다(동작 변경이 따라와서).
- 대화를 떠날 때 `forget_conversation`이 그 대화의 실행 상태를 버린다. 상한 1에서는 이전에도 다음 요청이 시작될 때 지우던 값들이라 같은 결과다.
- 죽은 코드 보고: `AllowLedger.clear_session()`은 부르는 곳이 없다(이번 PR이 만든 것 아님, 건드리지 않음).

## 다음 단계
PR 2(대화별 session_id). 사용자가 "다음"이라고 하면 시작한다. 그 전에 위 "위험" 1~2를 PR 3 전에 처리할지 알려 주시면 좋다.
