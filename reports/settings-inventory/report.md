# 설정 전수 조사 보고서 (2F-48, Rev 2.71)

## 0. 한 줄 결론

스키마에는 설정이 **181개**인데 설정 화면의 값 항목은 **15개**만 보이고(나머지 166개는 이름·도움말이 코드에 있어도 화면에서 숨김), 작업이 멈추는 길은 **15가지 안팎**이며 그중 "한도에 얼마나 가까웠는지"가 기록에 남는 것은 사실상 하나도 없습니다. 말로 조정하려면 먼저 멈춤 이유 기록을 보강해야 합니다.

- 이 작업은 조사만 했습니다. 제품 코드·시험·설정 기본값·화면은 바꾸지 않았습니다. 바뀐 파일은 `reports/settings-inventory/` 안뿐입니다(7절의 `git diff --stat` 참고).
- 모두 **코드를 읽어서** 확인한 것입니다. 앱을 눈으로 띄워 본 것이 아닙니다. 실제 모델 호출 0회, 실제 `~/.ohbuba/` 읽기·쓰기 0회, 실제 설정값·로그·비용은 이 문서에 없습니다(코드 기본값만 적음).
- 사용자 편의 영향: 이 보고서는 사용자가 할 일을 늘리지 않습니다. 아래 "정할 것"은 6개 질문이며 전부 추천 답이 있어 "네"로 답할 수 있습니다.

## 1. 읽은 범위 / 못 본 것

읽음: `config_schema.py`(전체), `config.py`(`DEFAULTS`·접근자), `config_apply.py`, `config_store.update` 호출부, `command_settings.py`, `setup_commands.py`(CLI), `commands.py`/`command_registry.py`(말 명령·슬래시), `tools/ohbuba_command.py`(`GUIDED_SETTINGS`), `safety/scope.py`(보호 목록), `gateway/web/static/app.js`(설정 화면)·`index.html`, `gateway/web/server.py`(`/api/config`), `gateway/web/run.py`(`live_appliers`), `kernel/loop.py`·`kernel/limitctl.py`·`kernel/limitreview.py`(멈춤 경로), `observe.py`(기록), `models/recovery.py`.

**못 찾은 곳 / 못 확인한 것**
- 2F-47이 만든 설정: 이 저장소에서 2F-47 보고서를 찾아 읽지 않았습니다 → "못 확인".
- `gateway/hub.py`의 승인 대기 계산 내부, Telegram `/분량` 처리기가 쓰는 정확한 키 이름: 이름만 확인했고 줄 단위로는 안 읽음.
- 이벤트·감사 표의 실제 열 이름은 `observe.record_event(run_id, kind, detail)`와 `runs.status`만 확인했고, `calls`·`audit` 표의 모든 열은 열거하지 못함.
- 이 지시서가 요구한 "눈으로 본 화면"은 못 봄(코드로만).
- 다른 OS에서의 차이: 조사 대상 아님.

## 2. 표 A — 설정 전수

181개 전체 표는 [settings-table.md](settings-table.md)에 있습니다(번호·화면 이름·키·뜻·기본값/범위·지금 화면·바꾸는 경로·보호·안전 영향·제안 분류). 요약만 여기에 적습니다.

| 구분 | 개수 | 비고 |
|---|---|---|
| 스키마 항목 | 181 | `SETTINGS` 튜플 |
| 보호(`P`, 모델이 못 바꿈) | 146 | `safety/scope.py:PROTECTED_CONFIG_KEYS` 접두어 기준. 보호 아님: 35 |
| 웹에서 원격(LAN)으로도 바꿀 수 있음(`R`) | 3 | `ui.theme`, `ui.font_size`, `ui.enter_to_send`(브라우저별 저장). 나머지는 "이 컴퓨터에서 변경하세요" |
| 화면에 값 항목으로 보임 | 15 | `ESSENTIAL_KEYS` |
| 이름·도움말은 있는데 화면에서 숨김 | 104 | `NAMES` 119개 − 보이는 15 |
| 이름조차 없어 "기타 설정"으로 표시될 항목 | 62 | 표의 "(이름 없음)" |

**바꾸는 경로 (코드로 확인)**
- 웹 설정 화면 → `POST /api/config` → `config_store.update` → `config_apply.apply_live`. 이 컴퓨터(loopback)+CSRF만.
- CLI: 값 설정 명령은 없음. `ohbuba connect|channels|disconnect|doctor`(채널·점검)뿐. 값은 파일 직접 편집 또는 웹.
- 슬래시/Telegram: `/설정 <이름> <값>`은 7개만(승인수준, 자세히, 유예수준_지켜보는, 유예수준_예약, 실행시간한도, 말명령, 확인방식). Telegram 전용 `/폴더`, `/분량`, `/잠금`. 원격에서는 승인 모드 변경 거부.
- 말(모델 도구 `ohbuba_command`): `GUIDED_SETTINGS`(승인수준·승인모드·말명령·확인방식)는 **말로 못 바꾸게 막혀 있음**. 한도(실행시간·유예수준)는 "사용자가 말한 값이면 알림 후 진행".

**기본 화면 후보(8개, 제안)**: ① 승인 방식(`approvals.mode`) ② 하루 비용 한도(`budget.daily_usd`) ③ 한 번 작업 시간 최대(`limits.hard_max_minutes`) ④ 한 번 작업 비용 최대(`limits.interactive_cost_usd`) ⑤ 긴 작업 여유(`limits.grace.level_interactive`) ⑥ 기억 저장 방식(`memory.save_mode`) ⑦ 테마(`ui.theme`) ⑧ Telegram 연결(키가 아니라 연결 카드; 이미 화면 맨 위에 있음). 지금 보이는 15개 중 ⑥·⑦ 외 `memory.enabled`, `attachments.enabled`, `skills.enabled`, `skills.tools_enabled`, `apps.enabled`, `schedule.enabled`, `ui.font_size`, `ui.enter_to_send`는 "고급(접힘)"으로 내리는 안.

**2F-44/45/46/47과 설정**
- 2F-45 PR-1(#157)·PR-2(#159), 2F-46(#158): 설정 키를 추가·변경하지 않았습니다(자동 모드 버튼 문구, 설치 요약 행, 기록 화면 카드는 설정과 무관).
- `supervisor.plan_check.*`(4개, 기본 꺼짐): 코드 주석상 2F-39 소속. 2F-44와의 관계는 못 확인.
- 2F-47: 못 확인.

## 3. 표 B — 지금 설정 화면

- 그리는 파일: `gateway/web/static/app.js`(`renderSettings()`), 틀은 `index.html`의 `#panel-settings`.
- 구성: 큰 분류 5(일반, 연결과 모델, 승인과 예산, 기억과 기록, 도구와 예약) 아래 묶음 12(자주 쓰는 설정, 연결, 승인과 안전, 대화 기록, 기억, 스킬과 도구, 예산과 한도, 모델 재시도, 첨부 파일, 화면, 예약, 고급). 값 항목은 15개. 이 밖에 읽기 전용·도구 블록(오늘 사용량 막대, 한도 재검토 기록, 승인 도구, 스킬/도구 목록, 대화 기록 도구, Telegram/웹 연결 블록, 실행 정보, 점검 블록).
- 코드로 본 헷갈리는 점 5가지(눈으로 본 것 아님):
  1. 이름·도움말이 119개 적혀 있는데 15개만 나옴. 검색(`#set-q`)도 이 15개 안에서만 찾음 → 사용자가 "그 설정 어디 있지?"를 코드로 풀 길이 없음.
  2. 같은 일을 하는 설정이 여러 곳: 시간 한도가 `limits.hard_max_minutes`(화면)·`run_time_limit_min`(옛 키, 화면 없음)·`/설정 실행시간한도`(1~25분)에 걸쳐 있고 범위가 다름(스키마 1~240, 명령 1~25).
  3. "하루 비용 한도"와 "한 번 작업 비용 최대"가 같은 묶음에 있으나, 어느 쪽에 걸려 멈췄는지는 화면에서 구분되지 않음(멈춤 이유가 설정 이름으로 안 적힘).
  4. "고급" 묶음이 접혀 있지만 안에 점검·실행 정보 등 읽기 전용 카드가 섞여 값 설정과 구분이 약함.
  5. 승인 관련 값(카드 만료·대기 합계·재알림)은 화면에서 못 바꾸고 파일에서만 바꿈. 그런데 "승인 대기 때문에 멈춤" 메시지는 설정에서 조정하라고 안내함(`approval_limit`).
- **적용됨 vs 재시작 후 적용** (`live_appliers`, 코드로 확인): 즉시 적용 = `approvals.mode`(기본값만), `memory.save_mode`, `ui.*`, `limits.*`, `commands.*`(단 말 명령 **켜기**는 재시작), `history.*`, `supervisor.*`, `context.working_set_max_tokens`. 그 외 전부(예산 `budget.daily_usd` 포함, `approvals.*` 나머지, `schedule.*`, `skills.*`, `apps.*`, `attachments.*`, `channels.*`, `safety.*`, `provider.*`)는 "저장됨, 재시작 후 적용". 즉 **하루 예산은 저장해도 재시작 전엔 안 먹을 수 있음**(`budget.`에 적용기가 없음 — 실제 반영 여부는 못 돌려봄).

## 4. 표 C — 작업이 멈추는 길

기록 위치: `events`(`record_event(run_id, kind, detail)`) · `runs.status`(`end_run`) · `~/.ohbuba/limit_reviews.jsonl`(한도 재검토 기록, `limitctl`). "근접" = 한도 대비 사용량이 나중에 계산 가능한가.

| # | 멈춤 길 | 관련 설정 | 기록 위치 | 근접 파악 |
|---|---|---|---|---|
| 1 | 하루 예산 | `budget.daily_usd` | event `budget_limit`(상세에 사용액/상한), `runs.status` | 화면 막대(`/api/state`)만. 80% 알림·기록 없음 |
| 2 | 한 번 작업 시간 | `limits.hard_max_minutes`, `limits.grace.*` | event `time_limit`, `limit_extended_by_rule`, `limit_paused`, 재검토 jsonl | 80% 알림은 진행 메시지로만(`limit_near`) → 이벤트 기록 없음 |
| 3 | 한 번 작업 비용 | `limits.interactive_cost_usd` | event `cost_limit` | 위와 같음 |
| 4 | 단계 수 | `limits.max_steps`(예약) | event `step_limit` | 위와 같음 |
| 5 | 예약 1회 비용·단계 | `schedule.*`, 예약의 `limits` | event `cost_limit`/`step_limit` | 기록 없음 |
| 6 | 승인 대기 합계·건수 상한 | `approvals.max_total_wait_min`, `max_approvals_per_task` | event `approval_limit`, status 동명 | 대기 합계 사전 안내(`warn_wait_min`)는 카드 안내만, 기록 없음 |
| 7 | 승인 카드 만료 | `approvals.card_ttl_min` | event `approval_timeout`(상세 비어 있음) | 어느 카드·몇 분인지 기록 없음 |
| 8 | 승인이 필요해 멈춤(예약 무인) | `approvals.*` | event `approval_needed` | — |
| 9 | 모델 응답 대기·공급자 오류 | `provider.retry.*`, `provider.on_quota_exhausted` | event `paused`(`{kind}: {what}`) 또는 `model_error`, `slow_call` | 시간 초과와 서버 오류가 `kind`로만 구분 |
| 10 | 사용량 소진(402) | `provider.on_quota_exhausted` | event `paused`(kind=quota) | — |
| 11 | 완료 검사 재시도·실패 | `limits.check_retries`(3), `check_retry_max_tokens`(스키마에 없음) | event `check_retry`, 정지는 `check_failed`+감사 표 | 재시도 횟수는 event 개수로 계산 가능 |
| 12 | 같은 일 반복·진전 없음 | `limits.grace.loop_repeat_calls/errors/no_progress_steps` | 한도에 닿았을 때만 재검토가 "루프"로 판정(`limitctl` → `_stop(...,"loop")`). event `repeat_call`은 경고만 | 한도에 닿기 전엔 멈추지 않음 |
| 13 | 사용자가 멈춤 | — | event `user_stop` | 해당 없음 |
| 14 | 맥락 크기 상한 | `context.*` | event `auto_compact`, `auto_compact_failed`, `auto_compact_still_over` | — |
| 15 | 도구 목록 바뀜 | — | event `tools_changed` | — |
| 16 | 내부 오류·중단·복구 | — | `runs.status`: `internal_error`, `interrupted`, `recovery`, `relay` | — |

기록 없음/구분 불가: ① 하루 예산·작업 한도의 "근접(80%)"이 이벤트로 남지 않음 ② 승인 카드 만료의 카드·시간 ③ 어떤 한도에서 멈췄는지 `runs.status` 하나로는 "비용 한도: 하루인지 1회인지"를 구분하려면 event 상세 문자열을 읽어야 함 ④ 시간 초과(모델 호출)와 시간 한도(작업)가 사용자 문구로 섞일 수 있음(확인 못 함).
**새 기록 형식 제안(코드 아님)**: 멈춤마다 `stop_reason`(위 15개 중 하나의 고정 코드), `limit_key`(설정 키), `used`, `limit`을 같은 event 상세 한 줄로 남기고, 80% 근접 알림도 같은 형식으로 event에 남김.

## 5. 표 D — 불만 → 설정 매핑(제안)

모델은 **불만 종류**만 고르고, 어떤 설정을 얼마나 바꿀지는 코드 표가 정합니다. 폭 제한과 절대 상한은 제안값이며 사용자 결정 전입니다.

| # | 불만 종류 | 예시 말 | 근거 기록(4절) | 조정 설정 | 방향 | 1회 폭 제한(안) | 절대 상한(안) | 분류 | 이유 |
|---|---|---|---|---|---|---|---|---|---|
| 1 | 하루 예산 때문에 멈춤 | "오늘 또 멈췄어", "예산 늘려" | `budget_limit` | `budget.daily_usd` | 올림 | min(1.5배, +$25) | $200 | 한도류 | 돈만 늘고 승인 장치는 그대로 |
| 2 | 작업 시간 한도로 멈춤 | "너무 일찍 끊겨" | `time_limit`, `limit_paused` | `limits.hard_max_minutes` | 올림 | +30분 | 240분(스키마 최대) | 한도류 | 시간만 늘어남 |
| 3 | 한 번 작업 비용으로 멈춤 | "비싸다고 중간에 끊어" | `cost_limit` | `limits.interactive_cost_usd` | 올림 | min(1.5배, +$10) | $50 | 한도류 | 비용만 |
| 4 | 단계 수로 멈춤 | "도중에 멈춰" | `step_limit` | 유예 수준 `limits.grace.level_*` | 한 단계 올림 | +1 | 2(3은 확인 카드가 이미 있음) | 한도류(수준 3은 보안 성격) | 수준 3은 화면에서도 확인창 |
| 5 | 승인 대기 상한으로 멈춤 | "답 안 했는데 멈췄어" | `approval_limit` | `approvals.max_total_wait_min`, `max_approvals_per_task` | 올림 | +15분/+10건 | 120분/60건 | 한도류 | 사용자가 카드에서 승인하는 구조는 그대로. 단 승인 건수 상한은 "한 번에 너무 많은 허용"과 닿아 있어 애매 → 건수는 보안 성격 |
| 6 | 승인 카드가 너무 빨리 사라짐 | "카드 놓쳤어" | `approval_timeout` | `approvals.card_ttl_min` | 올림 | ×2 | 120분 | 한도류 | 승인 자체는 그대로 |
| 7 | 완료 검사 재시도로 멈춤 | "검사 실패하면 그냥 끝나" | `check_retry`, `check_failed` | `limits.check_retries` | 올림 | +1 | 6 | 한도류 | 비용만 늘고 통과 기준은 그대로 |
| 8 | 모델 응답 지연·오류 | "자꾸 끊겨", "느려" | `paused`, `slow_call` | `provider.retry.max_attempts_*` | 올림 | +1 | 8 | 한도류 | 재시도만 |
| 9 | 승인 카드가 너무 많다 / 없애 줘 | "계속 물어봐" | 카드 수(`audit`/`approval_limit`) | `approvals.mode`, 자동 모드 | 완화 | **말로 못 함** | — | 보안 성격 | 위험이 커지는 방향 |
| 10 | 알림이 너무 많다 | "알림 좀 줄여" | — | `approvals.remind_after_min`, `warn_wait_min`, `provider.pause_notify` | 줄임/끔 | 끔 가능 | — | 한도류 | 알림 끄기는 안전을 줄이지 않음(승인 카드 알림 제외) |
| 11 | 알림이 너무 적다 | "멈춘 걸 못 알았어" | — | 같은 키 | 켬/앞당김 | 즉시 | — | 한도류 | 안전이 커지는 방향 |
| 12 | 너무 느리다 / 비싸다 | "비용 좀 줄여" | `calls` 비용 합 | `limits.interactive_cost_usd`, `budget.daily_usd` | 내림 | 절반 | 바닥 $1 | 한도류 | 줄이는 방향은 안전 |
| 13 | 계획 검토 경고가 귀찮다 / 더 원한다 | "계획 경고 꺼 줘" | 감독 이벤트(상세는 못 확인) | `supervisor.plan_check.*` | 끔 / 켬 | — | — | 끄기=보안 성격, 켜기=한도류 | 끄면 경고 장치가 사라짐 |
| 14 | 화면이 불편 | "글자 커", "어두운 테마" | — | `ui.theme`, `ui.font_size`, `ui.enter_to_send` | 바꿈 | 즉시 | — | 한도류 | 브라우저에만 저장 |

방향이 **위험을 키우면 보안 성격**, 애매하면 보안 성격으로 둡니다(CLAUDE.md 우선순위: 편의보다 보안은 아래지만 "승인 장치를 없애는 근거가 못 됨").

## 6. 발견한 것

- **스키마에 없는 `DEFAULTS` 키**(검증 없이 읽힘): `budget.task_soft_limit_tokens`, `budget.search_usd_per_call`, `model.provider/name/cache_key`, `context.warn_at`, `context.tool_output_max_*`, `run_time_limit_min`, `slow_call_sec`, `limits.check_retries`, `check_retry_max_tokens`, `check_timeout_sec`, `plan_max_tokens`, `review_*`, `plan_calls_per_turn`, `repeat_warn_at`, `shell_timeout_sec`, `shell_timeout_max_sec`, `search_max_results`, `tail_max_tokens`, `tools.shell.*`, `tools.edit.require_range`, `tools.web.search_enabled`, `policy.*`, `approval_channel`, `profiles` 등. 사용자가 조정할 만해 보이지만 화면·명령이 없음(상수처럼 동작).
- **죽어 보임**(코드에서 읽는 곳을 못 찾음, 이름만 `app.js`나 `DEFAULTS`에 있음 — 삭제하지 말고 확인): `model.cache_key`, `tools.edit.require_range`, `tools.shell.warn_risky`, `tools.shell.env_secrets`, `policy.approve_outside`, `policy.hash_lock`, `approvals.auto.keep_across_restart`(화면 문구만 있음), `approvals.auto.confirm_by_speech`, `approvals.wait_counts_toward_run_limit`(화면 문구만), `memory.index_tool_output`(화면 문구만). 단어 검색 기준이라 동적 접근은 놓칠 수 있음.
- **중복/충돌**: 시간 한도가 `limits.hard_max_minutes`(1~240) / `run_time_limit_min`(옛) / `/설정 실행시간한도`(1~25, "25분 상한")로 범위가 다름. `approvals.mode`와 `approvals.default_level`(옛).
- **상수인데 조정될 법한 것**: 한도 근접 알림 80%(`NEAR_RATIO = 0.8`), 한도 재검토 로그 보관 줄 수(`LOG_KEEP_LINES`).
- **하루 예산 즉시 적용 여부**: `live_appliers`에 `budget.`가 없으므로 웹 저장 직후엔 "재시작 후 적용"으로 표시될 것으로 읽힘(실제 동작은 못 돌려봄).

## 7. 표 E — 말로 조정하는 길(설계 제안, 코드 없음)

**지금 있는 길**: 웹 `/api/config`(이 컴퓨터+CSRF), `/설정` 7개, `Gateway.set_approval_mode`(`mode_change` 감사), `config_guard`(셸이 바꾼 보호 키 되돌림), 모델 도구 `ohbuba_command`(`GUIDED_SETTINGS` 차단, 값은 사용자 메시지에 글자 그대로 있어야 함, 웹·파일을 읽은 턴은 카드로 확인).

**후보 1 — 기존 `ohbuba_command` 확장**: 불만 종류 코드를 새 명령으로 등록. 장점: 이미 있는 "사용자 메시지 글자 확인"·카드 규칙 재사용. 단점: 모델이 인자를 채우므로 "종류만 고른다" 원칙을 코드로 강제하는 장치가 추가로 필요.
**후보 2 — 사용자 메시지 직접 처리(모델 밖)**: 입력 단계에서 코드가 불만 종류를 키워드/분류로 잡아 제안 카드를 띄움. 장점: 모델 우회 불가, 외부 글이 끼어들 틈 없음. 단점: 말 이해가 좁아 불편(분류기는 설계서에 없음 → 설계서 변경 필요).
**후보 3 — 멈춤 직후 "제안 카드"**: 멈추면 코드가 이유(4절)를 보고 "시간 한도 30분→60분? [적용][취소]"를 보임. 사용자는 말 대신 한 번 누름. 장점: 모델을 거치지 않고 근거 기록으로 폭을 계산, 편의 최대. 단점: "말로 조정"이 아니라 "누르기"라 사용자의 말 요구를 일부만 충족.

**추천**: 후보 3을 기본으로, 후보 1을 같은 코드 표 위에 얹어 "말로도"(`한도 늘려줘`) 같은 카드를 띄움. 요건 충족 방법:
1. 사용자가 직접 친 메시지에서만(웹·파일·명령 출력에서 온 글은 `source_warning`처럼 무시하고, 읽은 턴이면 항상 카드).
2. 전/후 값은 코드가 계산(모델은 종류만).
3. 폭 제한·절대 상한은 5절 표.
4. 되돌리기(이전 값 저장, `/설정 … <이전 값>` 안내) + `mode_change`처럼 감사 기록.
5. 한도류는 즉시 적용+되돌리기, 보안 성격은 변경 내용을 보이는 카드로 1회 확인.
6. 같은 요청 반복(톱니식 상승) 방지: 같은 종류는 하루 3회, 마지막 변경 후 일정 시간 내 재변경 시 카드로 승격.
새 공개 이름·저장 형식은 정하지 않음(예: 변경 이력 저장 위치, 명령 이름).

## 8. 표 F — 안전 영향이 "커짐"인 설정(보안 성격 후보)

| 키 | 왜 위험이 커지나 | 지금 카드 확인 |
|---|---|---|
| `approvals.mode`, 자동 모드 | 승인 없이 실행 | 웹 저장은 확인 없음, 자동 모드는 경고 화면 |
| `approvals.rules.*`, `approvals.batch.*` | 한 번 허용이 여러 번으로 확대 | 일부 카드(규칙 초기화 카드 있음) |
| `approvals.approve_high_risk_remote`, `approvals.remote.*` | 원격에서 고위험 승인 | 웹 확인 없음(이 컴퓨터만 변경 가능) |
| `safety.*`(push 허용 원격·보호 브랜치, 복원, 백업) | 밖으로 나가는 행동 완화 | `safety.remote_restore`는 확인창 |
| `tools.shell.delete_exempt_session_created` | 삭제 면제 | 확인 없음 |
| `channels.web.lan/host`, `history.allow_lan` | 네트워크 공개 | `history.allow_lan`은 확인창 |
| `channels.telegram.allowed_user_ids/read_folders/locked`, `pairing.*` | 원격 접근자 확대 | 연결 마법사(별도) |
| `skills.*`, `apps.*`, `skills.tools_enabled` | 코드 실행·외부 연결 | 켜기 경고 문구(`TOOLS_WARNING`) |
| `schedule.enabled` | 무인 실행 | 확인 없음 |
| `limits.grace.level_*` (3) | 한도 자동 연장 | 수준 3 확인창 |
| `supervisor.plan_check.enabled`(끄기) | 경고 장치 제거 | 확인 없음 |
| `commands.*` | 말 명령 사용 방식 | 켜기는 재시작 필요 |
| `attachments.enabled`, `memory.enabled` | 외부 파일·기억 취급 | 확인 없음 |

## 9. 사용자가 정할 것 (6개)

1. **기본 화면을 8개로 줄일까?** 가) 8개 후보(2절) 그대로 — **추천** 나) 6개로 더 줄임 다) 지금 15개 유지.
2. **숨겨진 이름 있는 104개를 "고급(접힘)"에서 검색되게 할까?** 가) 예 — **추천** 나) 아니오.
3. **작업 멈춤 시 제안 카드(후보 3)를 먼저 만들까?** 가) 예(말로 조정은 다음) — **추천** 나) 말로 조정 먼저 다) 둘 다 한 번에.
4. **승인 건수 상한·계획 검토 끄기는 보안 성격으로 분류?** 가) 예 — **추천** 나) 한도류로.
5. **절대 상한(5절 표 값)을 그대로?** 가) 예 — **추천** 나) 값 수정(어느 것?).
6. **죽어 보이는 키 10개를 삭제하지 말고 "고정"으로 표시만 할까?** 가) 예 — **추천** 나) 정리 PR을 따로.

## 10. 다음 단계 제안

1. **멈춤 이유 기록 보강**(4절 형식, 80% 근접 포함) — 제안 카드·말 조정의 근거가 됨. 작고 안전함.
2. 화면 정리(기본 8 / 고급 접힘 / 고정 표시, 검색 범위 확대).
3. 제안 카드 → 말로 조정 순서로 조정 경로.

## 검증

`git diff --stat`(main 기준): `reports/settings-inventory/` 두 파일만 추가됨. 제품 코드·시험·설정·화면 변경 0, ruff/pytest는 요청 범위 밖이라 안 돌림.
