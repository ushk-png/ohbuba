# 2F-3 사용량 정확도 보고서 (지시서 Rev 2.19)

한 줄 결론: C1~C2를 브랜치 `feat/usage-accuracy`에서 항목별 커밋 2개로 구현했다. 항목마다 시험을 먼저 만들어 현재 코드에서 실패하는 것을 확인한 뒤 고쳤고, 기존 시험 전체와 `ruff`가 통과했다. 한도 판정(하루 상한, 요청당 상한)의 계산과 동작은 바꾸지 않았다. 병합은 하지 않았다.

- 브랜치: `feat/usage-accuracy` (시작점 `main` `87a183d`, PR #53 병합 커밋. 병합을 GitHub에서 확인한 뒤 땄다)
- PR: https://github.com/ushk-png/ohbuba/pull/54 (draft)
- 새 시험 파일: `tests/test_2f3_usage_accuracy.py` (C1 3개, C2 3개)
- 시험 환경: 임시 venv(`/tmp` 아래)에만 `.[dev]` 설치, 임시 HOME·`OHBUBA_HOME`, 임시 작업 폴더. 실제 모델 호출 없음(가짜 모델만). 장부 시험에 쓴 `state.db`(이전 구조 장부 포함)는 모두 pytest 임시 폴더의 임시 파일이며 실제 `~/.ohbuba/state.db`는 열지 않았다.

## 1. "현재 코드 상태"와 다른 점, 장부 구조, "알 수 없음" 표시 방법

시작점 코드는 지시서 설명과 대체로 맞아 멈추지 않았다. 다른 점과 처리는 다음과 같다.

| 다른 점 | 처리 |
|---|---|
| 응답에 사용량이 없을 때 `usage`가 `None`이 되는 것이 아니라 `Usage()`(모든 칸 `None`)가 온다. 장부의 토큰·비용 칸은 이미 `NULL`로 들어가고, 합계(`SUM(cost_usd)`)에서 빠져 0처럼 더해진다 | 지시서가 말한 문제와 결과가 같다. 칸은 `NULL` 그대로 두고 `usage_known` 열로 구분했다 |
| "실패한 시도는 한 줄로 남지 않는다"는 일부만 맞다. 서버 오류(5xx)와 시간 초과·연결 오류(`BILLED_KINDS`)는 이미 `purpose='failed'`로 한 줄 남고, 입력 토큰을 추정한 비용이 하루 합계(한도 판정)에 들어간다. 429, 402, 401, 문맥 초과, 거부, 분류되지 않은 오류는 남지 않았다 | 한도 판정을 바꾸지 않으려고 추정 비용 합산은 그대로 두었다. 이 줄에도 상태와 시도 번호를 적고, 남지 않던 실패는 비용 없는 줄(`purpose='failed_unbilled'`)로 새로 남긴다 |
| 기존 시험 `test_quota_failures_are_not_billed_…`가 "402 실패는 `purpose='failed'` 줄이 0개"를 확인한다 | 비용 없는 실패를 다른 `purpose`(`failed_unbilled`)로 적어 이 시험의 뜻(과금 안 됨)을 그대로 지킨다. 시험은 고치지 않았다 |
| `/상태` 채널 명령 시험(`tests/test_setup.py:353`)이 `channel_commands.format_status`를 대역으로 바꾼다 | `/상태`가 부르는 함수가 `format_status_command`로 바뀌어 대역 대상 이름만 바꿨다(확인 내용은 같음) |

장부 표와 이전 방식:

- 표: `state.db`의 `calls`. 기존 열은 `id, run_id, session_id, conv_id, purpose, model, started_at, latency_sec, input_tokens, output_tokens, cached_tokens, tool_calls, slow, cost_usd, search_calls`.
- 더한 열: `usage_known INTEGER NOT NULL DEFAULT 1`(C1), `status TEXT NOT NULL DEFAULT 'ok'`, `attempt INTEGER`(C2).
- 이전 방식: 기존 `Observer._migrate()`가 `PRAGMA table_info`로 열이 없으면 `ALTER TABLE … ADD COLUMN … DEFAULT …`를 실행한다. 같은 방식으로 세 열을 더했다. 기존 줄은 지우거나 고쳐 쓰지 않고, 기본값 때문에 "알려짐(1)·성공('ok')"으로 읽힌다. 되돌리려면 세 열만 지우면 된다(SQLite 3.35 이상 `ALTER TABLE … DROP COLUMN`). `config_version`은 올리지 않았다.
- "알 수 없음" 표시: 공급자가 입력 토큰을 보고하지 않으면(`usage.input_tokens is None`) `usage_known=0`. 환산 비용(`call_cost_usd`)이 입력 토큰 없이는 계산되지 않으므로 같은 기준을 썼다. 토큰·비용 칸은 `NULL`로 두고 0을 넣지 않는다. 실패한 시도 줄은 `usage_known=0`이지만 `status != 'ok'`라 미집계로 세지 않는다.

## 2. 항목별 변경 요약

| 항목 | 커밋 | 변경 한 줄 | 먼저 실패한 시험(고치기 전 결과) |
|---|---|---|---|
| C1 | `85ad1ac` | `usage_known` 열을 더하고, 오늘 합계 옆에 "미집계 N회(한도 집계가 적게 나올 수 있음)"를 상태 줄·`/상태`·웹 설정 패널에 같은 문구로 붙인다(0이면 없음) | `test_c1_unknown_usage_…`: `KeyError: 'usage_known'`. `test_c1_no_unknown_…`: `KeyError: 'uncounted_note'`. (`test_c1_daily_limit_…`는 한도 불변을 지키는 회귀 시험이라 고치기 전에도 통과) |
| C2 | `7f78622` | `status`·`attempt` 열을 더하고, 모델 호출이 실패할 때마다 시각·모델·상태·시도 번호만 한 줄 남긴다. `/상태`에만 "실패한 시도 N회(오늘)" | 세 시험 모두 실패: 429 줄이 없음(`assert 1 == 2`, 이전 구조 장부에서 `assert 4 == 5`), `KeyError: 'status'` |

바뀐 파일: `observe.py`(열, 이전, 세는 함수), `kernel/loop.py`(`status_info`에 개수, `_record_failed`), `kernel/exit.py`(문구 함수, `/상태` 전용 형식), `models/recovery.py`(시도 번호 넘기기, 분류되지 않은 모델 오류도 기록 뒤 그대로 올림), `commands.py`·`channel_commands.py`(`/상태`), `gateway/web/run.py`·`static/app.js`(설정 패널 사용량 줄만). `safety/`와 승인 관련 파일은 건드리지 않았다.

PR: https://github.com/ushk-png/ohbuba/pull/54 (draft, 병합하지 않음)

CI 결과: 세 OS × Python 3.11·3.13 여섯 조합 모두 통과(5절 아래 "CI").

## 3. 세 표시 위치의 실제 문구와 "미집계"의 정의

격리 환경에서 가짜 모델로 사용량 없는 응답 2번, 429 뒤 성공 1번, 기록 실패 1번을 만들고 실제 출력을 옮겼다.

- CLI 답 끝 상태 줄: `── 호출 1회 · 0.0초 · 직전 입력 100토큰 · 오늘 환산 $0.00 / 상한 $30.00 · 미집계 3회(한도 집계가 적게 나올 수 있음)`
- `/상태`: 위와 같은 첫 줄 아래에 `   실패한 시도 1회(오늘)`가 더 붙는다(0이면 줄 없음).
- 웹 설정 패널 "오늘 환산 비용" 줄: `$0.00 / $30.00 · 미집계 3회(한도 집계가 적게 나올 수 있음)`. 문구는 서버(`/api/state`의 `uncounted_note`)가 같은 함수(`kernel/exit.py`의 `uncounted_note`)로 만든다.
- 채팅 창과 다른 화면에는 넣지 않았다. 가격표가 없어 "상한 미적용"이 보일 때는 합계가 없으므로 미집계도 붙이지 않는다(구현자가 정한 것).

"미집계" N = 오늘(자정 이후, 로컬 시간) 장부에서 `status='ok' AND usage_known=0`인 호출 수 + 이 프로세스에서 기록하지 못한 호출 수(`Observer.record_failures`, 2F-1 A6). 실패한 시도는 미집계에 넣지 않고 따로 센다. 단 서버 오류·시간 초과처럼 추정 비용이 있는 실패 줄의 기록이 실패하면 그 비용이 합계에서 빠지므로 미집계에 넣는다.

한계: 기록 실패 횟수는 장부에 저장되지 않아 프로세스 안에서만 센다. 재시작하면 0이 되고, 자정이 지나도 줄지 않는다(하루가 아니라 "이번 실행" 기준).

## 4. 한도 판정이 바뀌지 않았다는 확인

- 코드: 한도가 쓰는 `Observer.spend_usd_since`, `spend_usd_for_run`, `spend_usd_for_session`, `Kernel._spent_today`, `kernel/limitctl.py`, `kernel/limitreview.py`, `_guards`의 하루 상한 비교는 diff에 없다(`git diff main..feat/usage-accuracy`로 확인). 새로 더한 비용 없는 실패 줄은 `cost_usd`가 `NULL`이라 합계에 더해지지 않고, 서버 오류·시간 초과의 추정 비용 줄은 이전과 같은 값으로 남는다.
- 시험: `test_c1_daily_limit_still_uses_only_the_known_total`(사용량 없는 호출 3번은 막지 않고, 알려진 호출 2번째 합이 상한 이상일 때 이전처럼 "하루 상한에 닿음"으로 멈춤), `test_c1_unknown_…`의 `_spent_today() == 알려진 1번의 비용`, `test_c2_server_and_unclassified_…`의 서버 오류 추정 비용 합산. 기존 한도 시험(`test_2b3_limits.py`, `test_limit_review.py`, `test_2a1_provider_recovery.py` 등)도 모두 통과.

## 5. 시험 결과

| # | 시험 | 결과 |
|---|---|---|
| C1 | `test_c1_unknown_usage_is_kept_apart_and_uncounted_is_shown_in_three_places` | 통과(고치기 전 실패 확인) |
| C1 | `test_c1_no_unknown_means_no_uncounted_text_anywhere` | 통과(고치기 전 실패 확인) |
| C1 | `test_c1_daily_limit_still_uses_only_the_known_total` | 통과(회귀 시험, 고치기 전에도 통과) |
| C2 | `test_c2_failed_attempt_leaves_one_row_without_content` | 통과(고치기 전 실패 확인) |
| C2 | `test_c2_old_ledger_rows_stay_and_count_as_success` | 통과(고치기 전 실패 확인). 이전 구조 장부 파일을 만들어 연 뒤 같은 시험 |
| C2 | `test_c2_server_and_unclassified_failures_get_their_own_status` | 통과(고치기 전 실패 확인) |
| 전체 | `pytest -q` (로컬 Linux, Python 3.13, venv) | 기준선 2141 통과·1 건너뜀 → C1 뒤 2144 통과·1 건너뜀 → C2 뒤 2147 통과·1 건너뜀 (건너뜀은 기존 시험 `approval_2c/test_auto_remote_misc.py:73`, 이 작업과 무관) |
| 전체 | `ruff check .` | 통과 |

웹 설정 패널은 서버가 돌려주는 값(`/api/state`의 `uncounted_note`)과 `app.js`가 그 값을 사용량 줄 뒤에 붙이는지(정적 검사)를 확인했다. 실제 브라우저로 화면을 그려 보는 확인은 하지 않았다(미실시: 이 환경에 브라우저 시험 도구 없음).

CI: 커밋 `7f78622`(C2까지)에서 ubuntu·macOS·Windows × Python 3.11·3.13 여섯 조합이 push 실행과 pull_request 실행 모두(12개) 통과했다. 보고서 커밋의 CI는 이 보고서를 쓴 뒤에 돈다(코드 변경 없음).

## 6. 발견했지만 범위 밖이라 고치지 않은 문제

- `src/ohbuba/pricing.py:75`: 입력 토큰은 있고 출력 토큰이 `None`이면 출력을 0으로 계산한다. 이런 부분 보고는 "알려짐"으로 기록되며 비용이 적게 잡힐 수 있다(한도 계산이라 바꾸지 않음).
- `src/ohbuba/kernel/loop.py:476`: 실행 상태(`self._run`)가 없을 때의 실패(예: `/검토` 호출)는 장부에 남지 않는다(기존 동작과 같은 조건 유지).
- `evals/phase1/harness.py:213`, `:227`: 평가 도구가 `calls`의 모든 줄을 호출 수와 `unpriced_calls`로 센다. 이제 429 등 실패한 시도 줄(`failed_unbilled`)도 여기에 들어간다(제품 코드가 아니라 고치지 않음).
- 마이그레이션 전에 이미 있던 `purpose='failed'` 줄(서버 오류·시간 초과의 추정 비용 줄)은 지시서대로 `status='ok'`로 읽힌다. 그래서 이 줄들은 "실패한 시도" 개수에 들어가지 않는다.
