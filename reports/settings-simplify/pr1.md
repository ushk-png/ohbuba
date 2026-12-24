# 2F-50 PR-1: 멈춘 이유 기록 보강

## 한 줄 결론
작업이 멈추는 14가지 이유 모두가 같은 모양의 `stop_reason` 기록(실행당 1건)을 `events` 표에 남기고, 기존 기록과 사용자 안내 문구는 그대로입니다. 전체 시험 3996개 통과, ruff 통과.

## 통과 기준
| 기준 | 결과 |
|---|---|
| 보고서 C의 모든 멈춤 경로가 기록을 남김(경로마다 시험 1개) | 통과. 아래 표 참고 |
| 기록에 개인 정보·명령 본문·경로 원문 없음 | 통과(가리기 시험). 기록은 코드와 숫자뿐 |
| 기록 실패해도 멈춤은 정상 처리 | 통과(기록 함수 예외 주입 시험) |
| 저장 형식(표·열) 변경 없음 | 통과. 새 `kind` 값 `stop_reason` 하나만 추가 |
| 기존 기록 호환 | 통과. 기존 event·`runs.status`는 그대로 쓰고, 기존 시험 전체 통과 |

## 기록 모양
`events.kind = "stop_reason"`, `detail` = JSON 한 줄. 예: `{"reason":"budget_limit","setting":"budget.daily_usd","used":12.3,"limit":10,"unit":"usd"}`
필드: `reason`(이유 코드) · `setting`(한도의 설정 키, 없을 수 있음) · `used`/`limit`(숫자) · `unit`(usd·min·count·tokens·steps) · `cause`(세부 원인 코드, 있을 때만). 시각은 `events.ts`, 실행 식별자는 `events.run_id`(지금 있는 식별자). 필드 이름을 `key`로 쓰면 기존 비밀 가리기가 값을 `[비밀]`로 지워서 `setting`으로 정했습니다.
코드: `src/ohbuba/kernel/stopreason.py`(형식), `kernel/loop.py`의 `_note_stop`(한 곳에서 기록, 실행당 1건, 실패해도 삼킴).

## 이유 코드와 시험 (`tests/test_stop_reason_records.py`, 21개)
| 이유 코드 | 설정 키 / 단위 | 시험 |
|---|---|---|
| `budget_limit` | `budget.daily_usd` / usd | 있음 |
| `time_limit` | `run_time_limit_min` 또는 상위 한도 도달 시 `limits.hard_max_minutes` / min | 있음 |
| `cost_limit` | `limits.interactive_cost_usd`(예약은 `schedule_item.limits.max_cost_usd`) / usd | 있음(둘 다) |
| `step_limit` | `schedule_item.limits.max_steps` / steps | 있음 |
| `loop_stop` | 없음, `cause`=멈춘 한도 종류(time·cost·steps) | 있음 |
| `approval_limit` | `approvals.max_approvals_per_task` 또는 `approvals.max_total_wait_min` | 있음(값 있음/없음) |
| `approval_needed`(예약) | 없음 | 있음 |
| `user_stop` | 없음 | 있음 |
| `context_limit` | `context.working_set_max_tokens` / tokens | 있음 |
| `check_failed` | `limits.check_retries`·`limits.check_retry_max_tokens`·`limits.check_timeout_sec`, 비슷한 실패 반복은 키 없음 | 있음(2가지) |
| `paused` | 쿼터면 `provider.on_quota_exhausted`, `cause`=정지 원인 | 있음 |
| `model_error` | 없음 | 있음 |
| `tools_changed` | 없음 | 있음 |
| `internal_error` | 없음, `cause`=예외 이름 | 있음 |
이 밖: 한 번의 멈춤은 1건뿐(`one()` 확인), 이유 코드 모양·거부 시험, 기록 실패 주입, 기존 event도 계속 쓰이는지 확인.

## 시험 결과
- `pytest -q -n auto`: 3996 통과, 3 건너뜀(기존: HWP 라이브러리 없음, Windows 전용 1건). `ruff check .`: 통과.
- 못 돌림: 세 OS 전체 CI(병합 뒤 일정대로 돎), 실제 모델 호출(0회), 실제 홈 접근(0회).

## 결정한 것
- 사용자 편의 영향: 사용자가 할 일은 늘지 않습니다(화면·카드 변화 없음). 다음 PR의 제안 카드가 이 기록을 근거로 씁니다.
- 새 `kind` 이름은 `stop_reason` 하나입니다(저장 형식 변경 아님).
- 읽기 전용 요약 도구는 필수가 아니라 만들지 않았습니다.

## 발견한 것 (2F-48 보고서 정정 포함)
1. **기본 시간 한도의 키는 `run_time_limit_min`(기본 30분)** 이고 `limits.hard_max_minutes`는 연장해도 넘지 못하는 상위 한도입니다(`limitctl.base`·`hard_max_sec`). 2F-48 보고서 4절의 "시간 한도 = hard_max_minutes"는 부정확했고, 그 키는 스키마에 없는 `DEFAULTS` 항목이라 화면에서도 안 보입니다. PR-2 제안 카드의 시간 한도 대응은 이 점을 먼저 정해야 합니다(사용자에게 물을 것).
2. 지켜보는 실행이 **비용 한도**에서 유예 수준 0으로 멈추면 기존 코드는 `runs.status = time_limit`으로 끝냅니다(사용자 안내 문구도 시간 한도로 읽힘). 기록은 정확히 `cost_limit`으로 남기되, 기존 status는 건드리지 않았습니다.
3. 기록하지 않은 것(이번 범위 밖, 멈춤이 이 경로를 안 지남): `KeyboardInterrupt`(`interrupted`), 시작 시 복구(`recovery`), 중계(`relay`), 승인 카드 만료(`approval_timeout` — 호출만 거절하고 작업은 계속될 수 있어 "멈춤"이 아님, 기존 event 그대로).
4. 예약 한도의 설정 키는 설정 파일 키가 아니라 예약 항목의 `limits.*`라서 `schedule_item.limits.*`로 적었습니다.

## 충돌과 한계
- 승인 대기 합계 상한의 `used`는 분 단위 근삿값입니다.
- 한도 근접(80%) 알림은 여전히 기록 없음(이번 범위가 아님, 필요하면 후속).

## 다음 단계
PR-2(멈춤 제안 카드)는 사용자가 "다음"이라고 하고 PR-1이 병합된 뒤 시작합니다. 위 발견 1번(시간 한도 키)을 먼저 정해야 합니다.
