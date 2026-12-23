# 2F-30 보고서: 한도 연장 대기 기준과 반복 정지 오탐 (지시서 Rev 2.47)

## 한 줄 결론

시간 한도 코드 규칙의 승인 대기 기준(조건⑤)이 10분 고정값 대신 승인 카드 만료 값을 쓰고, 반복 정지(조건③)가 조사 도구가 아닌 도구도 "같은 인자·같은 결과"일 때만 세도록 고쳤습니다. 관련 시험은 모두 통과했고, 전체 시험의 실패 16개는 수정 전 `main`에서도 똑같이 납니다.

## 0단계 확인 (코드 변경 전, 사용자에게 보고함)

| 확인 항목 | 결과 |
| --- | --- |
| 1. "승인 대기 10분 초과" 판단 위치 | `kernel/limitreview.py`의 `RULE_PENDING_WAIT_MAX_SEC = 10 * 60`. 코드에 박힌 값이었고 설정값이 아니었음. 실패 문구에도 "10분"이 글자로 있었음. 대기 시간은 `limitctl._pending_approval_wait_sec()`가 `approver.longest_pending_wait_sec()`(가장 오래 기다린 미응답 카드)에서 가져옴. |
| 2. 카드 만료 값 | 설정 `approvals.card_ttl_min`(기본 15분, `config_schema.py`, `gateway/cards.py`의 `ApprovalPolicy`). `config.approval_policy()`로 만든 정책 하나를 게이트웨이가 갖고, 카드 만료는 웹·Telegram이 같이 쓰는 `CardBroker` 하나가 계산함. |
| 3. 조건③ 세는 법 | 조사 도구(web_fetch, files_read, files_search)는 같은 이름·같은 인자가 연속일 때만 셈(2F-19). 다른 도구는 이름만 같으면 인자·결과와 상관없이 셈. |
| 4. `test_other_tools_still_count_by_name` | `shell_run`을 인자·결과가 모두 다르게 5번 부르면 5로 센다고 기대. |

0단계에서 지시서가 허락하지 않은 시험 두 곳(`test_2f13_work_contract_and_plan_grant.py`의 조건③·조건⑤ 확인)이 옛 기준을 적고 있어 멈추고 물었고, 사용자가 "두 곳 다 바꾸기"를 골랐습니다.

## 통과 기준

| 기준 | 결과 | 확인 |
| --- | --- | --- |
| 카드가 살아 있는 동안 한도 연장이 "승인 대기" 때문에 거부되지 않음 | 통과 | `test_extension_not_refused_while_card_alive_at_12_minutes`(커널 전체 경로, 12분 대기 → 연장), `test_wait_rule_follows_card_ttl_not_a_fixed_ten_minutes` |
| 카드 만료를 넘기면 기존처럼 걸림 | 통과 | `test_extension_refused_after_card_expiry`(16분 대기 → 조건⑤로 정지) |
| 같은 인자·같은 결과 5번 연속은 여전히 정지 | 통과 | `test_same_command_same_result_five_times_still_stops`, `test_other_tools_with_same_args_and_result_still_count`, 2F-13 조건③ 확인(수정본) |
| 서로 다른 명령 9번, 결과가 바뀌는 상태 확인은 정지하지 않음 | 통과 | `test_2f29_nine_different_commands_do_not_stop_by_repeat_rule`, `test_status_check_with_changing_result_is_not_a_repeat` |
| 기존 시험은 승인된 것 외에 바뀐 것이 없음 | 통과 | diff: `test_other_tools_still_count_by_name`(지시서 승인), 2F-13 조건③·조건⑤ 두 곳(사용자 승인)만 바뀜 |
| `ruff check .` | 내 변경 파일은 통과 | 전체로는 오류 2건. 이번에 안 건드린 `tests/test_limit_review_scheduled.py`, `tests/tools_2e/tools2e_helpers.py`의 import 정렬(I001)이고 `origin/main`에서도 똑같이 남. 이 환경의 ruff 0.16.9 기준 |
| `pytest -q` 전체 | 3327 통과, 16 실패, 2 건너뜀 | 실패 16개는 수정 전 `origin/main`에서도 같은 16개가 실패함(아래) |

## 시험 결과 (실제로 돌린 것)

1. 수정 전 코드로 새 시험 확인: 관련 3개 파일 25개 중 6개 실패. 2F-29 재현 시험은 모델 호출 8회에서 멈췄고, 기록된 정지 이유는 "조건③ 같은 도구 연속 반복(shell_run 8회 >= 5회)"이었음.
2. 수정 후 관련 시험: `tests/test_2f30_limit_wait_and_repeat.py`, `tests/test_2f19_research_repeat_plan_revise.py`, `tests/test_2f13_work_contract_and_plan_grant.py` → 25개 통과(0.56초).
3. 전체 `pytest -q`: 한 번 돌림. 3327 통과, 16 실패, 2 건너뜀(304.81초). 처음에 실수로 `-x`를 붙여 시작했다가 몇 초 만에 멈추고 다시 돌렸음. 끝까지 돈 전체 실행은 1회.
4. 실패 16개(`test_beginner_checks.py` 9, `test_real_test_findings.py` 2, `test_rev14_test_detect.py` 4, `test_step4.py` 1)는 `origin/main`을 따로 꺼내 같은 4개 파일만 돌려 보니 똑같이 16개가 실패함. 원인은 깊이 보지 않았음. 이 환경에는 `python -m ruff`가 없는데(ruff가 단독 실행 파일로만 있음), 검사 코드가 `ruff`를 모듈로 돌리므로 그 때문일 가능성이 있음(추정).
5. 전체 실행 뒤 고친 것은 없어서 다시 돌리지 않았음.

실행 환경: Linux, Python 3.13. macOS·Windows와 Python 3.11은 CI에서 확인합니다(이 보고서 작성 시점에는 결과 없음).

## 결정한 것

- **조건⑤ 기준 값:** `limitctl._card_ttl_sec()`가 승인자(게이트웨이)의 `policy.card_ttl_min`을 먼저 보고, 없으면 설정 `approvals.card_ttl_min`(`config.approval_policy()`)을 씀. 실제 카드 만료를 계산하는 것이 게이트웨이 정책이고, 설정을 실행 중에 바꿔도 게이트웨이 정책은 다시 만들어지지 않기 때문.
- **순수 함수 기본값:** `evaluate_time_extension_rules()`에 `pending_wait_max_sec` 인자를 추가하고, 기본값은 `ApprovalPolicy.card_ttl_min * 60`(현재 15분)으로 둠. 새 숫자를 박지 않으려는 것. 카드 만료를 정하는 값 자체는 바꾸지 않았음.
- **경계:** 대기 시간이 카드 만료와 같을 때(`<=`)는 통과. 카드는 `now >= expires`에 만료되므로 살아 있는 동안은 걸리지 않음.
- **조건③:** 조사 도구가 아닌 도구는 이전 호출과 이름·인자(`args_key`)·결과 해시(`result_digest`)가 모두 같을 때만 이어 셈. 하나라도 바뀌면 그 호출부터 다시 1로 셈. 조사 도구 규칙(같은 인자만)은 그대로.
- **기존 시험 수정:** `test_other_tools_still_count_by_name`은 이름을 그대로 두고 기대값을 5→1로 바꿈(지시서 승인). 바로 옆에 같은 인자·같은 결과 5번이면 5로 세는 시험을 추가함. 2F-13의 조건③ 확인은 같은 인자·같은 결과 5번으로, 조건⑤ 확인은 650초→950초(카드 만료 15분 초과)로 바꿈(사용자 승인). 세 곳 모두 여전히 "멈춘다"를 확인함.
- 새 시험은 2F-13 시험 파일의 가짜 시계·가짜 모델·커널 도우미를 가져다 씀(같은 코드를 복사하지 않으려고).

## 측정

- 관련 시험 25개: 0.56초.
- 전체 시험: 304.81초, 1회.
- 걸린 시간: 2026-12-22 22:32 UTC 시작, 2026-12-23 01:05 UTC쯤 보고서 작성. 이 사이 사용자 답을 두 번 기다림(시험 수정 허락, httpx 설치 허락).
- 변경 규모: 5개 파일, 148줄 추가, 11줄 삭제.

## 건드린 파일 (`git diff --name-only origin/main..HEAD`)

```
src/ohbuba/kernel/limitctl.py
src/ohbuba/kernel/limitreview.py
tests/test_2f13_work_contract_and_plan_grant.py
tests/test_2f19_research_repeat_plan_revise.py
tests/test_2f30_limit_wait_and_repeat.py
reports/2f-30/report.md
```

지시서가 건드리지 말라고 한 `safety/`, `tools/files_delete.py`, `gateway/web/server.py`, `gateway/web/run.py`, `config_schema.py`, `workbench*`, 카드 만료 값, 포트 공유 코드는 바꾸지 않았습니다. `limitreview.py`가 `gateway/cards.py`의 `ApprovalPolicy`를 읽기만 합니다.

## 충돌과 한계

- 지시서는 `test_other_tools_still_count_by_name` 하나만 수정을 허락했는데, 2F-13 시험 두 곳도 옛 기준을 적고 있었음. 멈추고 물어 사용자 승인을 받은 뒤 바꿈.
- 이 작업 환경에 `httpx`(pyproject 의존성)가 없어 시험이 시작되지 않았음. 사용자 승인을 받아 작업 환경 안에서만 설치함.
- 같은 오탐이 있어 보이는 곳(이번에 안 바꿈):
  - 재검토 방식(`time_extension_mode=review`)의 `repeated_call`은 최근 20단계에서 같은 도구·같은 인자를 결과와 상관없이 셈. 결과가 바뀌는 상태 확인(같은 명령 3번)도 "반복"으로 잡혀 멈출 수 있음.
  - `loop.py`의 반복 호출 경고(`repeat_warn_at`)도 같은 도구·같은 인자의 실행 전체 누적 횟수를 결과와 상관없이 셈. 이쪽은 경고만 하고 멈추지는 않음.
- 2F-29에서 쓴 재현 코드 자체는 저장소에 없어서, 지시서의 설명(시간 한도 5분, 호출마다 0.7분, 서로 다른 명령 9번)대로 새로 씀.
- 실제 모델과 실제 채널(웹·Telegram) 카드로는 확인하지 않았음. 가짜 모델·가짜 시계·가짜 승인자로만 확인함.

## 다음 단계

- draft PR의 CI(ubuntu·macOS·Windows × Python 3.11·3.13) 결과 확인.
- `main` 병합은 사용자가 결정.
- 재검토 방식의 `repeated_call`도 같은 규칙(같은 결과일 때만)으로 맞출지는 사용자 결정이 필요함.
