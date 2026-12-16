# 2-C 승인 개선 구현 보고서 (2C-1 ~ 2C-5)

브랜치 `feat/approval-2c`, 커밋 단계별 6개. 로컬에서 돌린 것: `ruff check .` 통과, `pytest -q` 1739개 통과(약 64초, macOS·Python 3.11). 세 OS CI 결과는 PR에서 확인합니다.

## 1. 변경 요약

| 단계 | 내용 |
| --- | --- |
| 2C-1 | 카드: 코드가 본 사실(위험 표시, 설명과 실제 동작이 다르면 경고), 변경 미리보기(diff), 비밀 가림 표시, 거절 이유 입력(모델에는 "참고 데이터"로만), 승인 기록 `~/.ohbuba/approvals/log.jsonl`(600, 90일), `/승인 기록` |
| 2C-2 | 위험 3단계(읽기/중위험/고위험)와 보호 항목을 한 함수(`safety/modes.py`)로 매김. 승인 모드 `high_only`·`medium_up`·`auto`와 동작표, 요청 출처 판정(`safety/origin.py`, 글자 비교만), 알림 후 진행(`approver.notice`), 보호 항목은 에이전트가 바꾸면 모든 모드에서 거부, 옛 승인 수준 옮겨 읽기, 웹 선택·설정 화면·서버 값 검사 교체, 말 명령(`ohbuba_command`)의 R2 확인 카드 제거와 설정 값 글자 검사, 원격 요청은 고위험 인정 안 함, 6건 이상 삭제는 묶음 알림 |
| 2C-3 | 자동 모드: 이 컴퓨터에서 경고 확인으로만 켜짐(웹 버튼+확인 창, CLI `/승인 자동 켜기`→`확인`), 저장 안 됨, 켜진 동안 표시와 한 번에 끄기, 고위험이 `pause_after_high_risk`(10)을 넘으면 멈추고 계속할지 묻기, 보호 항목 거부는 그대로 |
| 2C-4 | 허용 규칙(`safety/rules.py`, `~/.ohbuba/approvals/rules.yaml`), 카드 버튼(이번 세션/이 폴더/모든 폴더), 같은 종류 3번 허용 뒤 버튼 제안, 자동 허용 한 줄 알림("규칙 #N로 허용 … 삭제: /승인 규칙 삭제 N"), `/승인 규칙`·`삭제`·`초기화`, "같은 종류 허용" 체크 제거, 묶음 승인(중위험까지 확인 모드의 파일 수정, 항목별 미리보기·제외, 항목 수로 승인 횟수 셈, 기본 한도 5→30), 작업 범위 프리셋 |
| 2C-5 | Telegram 카드 문구("이 컴퓨터에서 확인해 주세요"), 규칙 버튼 없음 확인 시험, 설정 화면 "승인과 안전"에 모든 `approvals.*` 키 이름·설명, 규칙 목록·삭제·초기화와 승인 기록 보기, 모든 폴더 규칙 켤 때 경고(막지는 않음), 사용자 문서 `docs/approvals.md` |

`config_version`은 이 작업 전체에서 한 번만 올렸습니다(8→9).

## 2. 지시서/부록 A와 코드가 다른 곳과 처리

- **`approvals.mode` 기본값을 빈 글자(`""`)로 둠**: 설정 기본값이 합쳐진 뒤에는 옛 `default_level`을 읽을 수 없어서입니다. 비어 있으면 옛 키를 옮겨 읽고, 없으면 `high_only`. 옛 키가 기본값과 같은 `few`면 이동 안내는 띄우지 않습니다(사용자가 고른 것인지 알 수 없음).
- **예약 만들기(`schedule_create`)**: 모델이 불러도 보호 항목 거부 대신 기존처럼 내용을 카드로 확인합니다(Rev 2.4 결정). 요청 출처는 "예약 확인 카드"로 기록. 카드 없이 저장되는 길은 없습니다.
- **말 명령 `승인수준·승인모드·유예수준·말명령·확인방식` 설정**은 말로 바꾸지 않고 설정 화면 안내만 합니다(보호 항목). `기억 모드`·`예약 만들기`·`개선`은 보호 항목 표(에이전트가 만들면 거부). 말 명령 R2(예약 삭제 등)는 카드 없이 알림 후 진행. 예약 만들기·개선 카드, 확인 방식 `always`와 "웹 페이지를 읽은 턴의 R1은 카드"(결정 4)는 유지.
- **웹 승인 엔드포인트**: 세션 승인 모드는 이 컴퓨터에서만 바꿀 수 있습니다(예전엔 원격도 세션 수준은 바꿀 수 있었음).
- **`auto.confirm_by_speech`**: `warn_screen` 하나만 선택지로 둠(`notice_only`는 만들지 않음). 말만으로는 자동 모드가 켜지지 않습니다.
- **묶음 승인**은 "중위험까지 확인" 모드에서만(고위험만 확인에서는 중위험 수정을 묻지 않으므로). 한 묶음이 `max_items`(20)을 넘으면 묶지 않고 각각 묻습니다(나눠 묻기는 아님).
- **묶음 알림(6건 이상)**은 삭제 묶음에만 적용했습니다.
- **작업 범위**는 입력창 옆 선택 칸으로 해제합니다(진행 줄의 클릭 해제는 만들지 않음). 프리셋이 덮는 것은 git 폴더 안 파일 수정과 사용자가 적은 명령 하나입니다.
- 비git 새 파일은 카드 없이 세션당 1회 안내(중위험), 덮어쓰기는 고위험으로 매겨 기존 백업·카드를 유지.

## 3. 새 설정 키 · 화면 위치 · 마이그레이션

모두 `approvals.` 아래(보호 키). 설정 화면 "승인과 안전" 그룹에 표시: `mode`(기본 비어 있음), `user_request.{skip_approval,notice_delay_sec,exclude_code_blocks,bulk_notice_threshold}`, `auto.{keep_across_restart,pause_after_high_risk,confirm_by_speech}`, `rules.{enabled,session_rules,folder_rules,global_rules,folder_ttl_days,global_ttl_days,max_rules,suggest_after,scheduled_use_rules}`, `batch.{enabled,max_items}`, `scope_presets`, `remote.{allow_rule_creation,allow_high_risk_requests}`, `card.{show_diff,diff_max_lines}`, `log.{enabled,retention_days}`; `max_approvals_per_task` 기본 5→30. 모르는 키는 경고하고 무시. 마이그레이션: 옛 `default_level` few→high_only, always→medium_up, all→high_only(자동은 저장 안 함), 옛 키는 지우지 않음.

## 4. 시험용 인터페이스 메모

- 키 이름: 위 3번. 승인 모드 값 `high_only|medium_up|auto`. 규칙 범위 `session|folder|global`.
- CLI: `/승인 기록 [개수]`, `/승인 규칙`, `/승인 규칙 삭제 <번호>`, `/승인 규칙 초기화`, `/승인 범위 읽기만|폴더수정|테스트까지 <명령>|해제`, `/승인 자동 켜기|확인|끄기`.
- 웹 API: `POST /api/approvals/level {mode: high_only|medium_up|off_auto, save_default}`, `POST /api/approvals/auto {confirm:true}`, `POST /api/approvals/preset {preset, test_command}`, `GET /api/approvals/rules`, `POST /api/approvals/rules {op: delete|clear, id|count}`, `GET /api/approvals/log`, `POST /approve {…, remember, excluded:[번호]}`. 모두 이 컴퓨터(loopback)에서만 바꿀 수 있음.
- 화면 문구: 알림 "요청하신 대로 …를 …합니다" / "자동 모드로 진행합니다: …", 자동 허용 "규칙 #N로 허용: … (지우기: /승인 규칙 삭제 N)", 거부 "…설정·승인 수준·예산·보안을 바꾸거나 오부바 자신을 고치는 일은 사용자가 직접 요청한 경우에만…", 카드 "요청 출처: 사용자 요청(근거: “…”)" 또는 "에이전트가 만든 작업(사용자 메시지에 이 대상이 적혀 있지 않음)", 고위험 원격 "…이 컴퓨터에서 확인해 주세요."
- 기록 파일(`log.jsonl`): 한 줄 JSON `{ts, card, tool, target(60자·가림), tier, source, result, channel, rule, basis}`. result는 허용/거절/시간 초과/규칙으로 자동 허용/알림 후 진행/자동 모드/묶음 항목 제외/거부. 규칙 파일(`rules.yaml`): `{version:1, rules:[{id, scope, tool, kind, match, tier, folder, created, last_used, expires}]}`, 세션 규칙은 파일에 없음.
- 시험 보조: 요청 출처는 `session.turn_message`(새 메시지에서만 갱신, `/재개`에서 유지)를 보고, 승인자 대역은 `approval_mode`·`notice(text, delay_sec, irreversible)`·`take_choice(card_id)`·`scope_preset`·`scope_test_command` 속성을 선택적으로 가질 수 있음.

## 5. 구현자 시험 결과표 (모두 모델 없음, 로컬)

| 파일 | 개수 | 내용 | 결과 |
| --- | --- | --- | --- |
| `tests/test_2c1_cards.py` | 12 | 코드 사실·경고, diff, 비밀 가림, 거절 이유, 기록(비밀·개인정보 없음, 정리) | 통과 |
| `tests/test_2c2_origin.py` | 46 | 경로 판정(`build`/`build_old`, `..`, 링크, 대소문자, Windows 경로 형식, 조사), 셸 앞부분·합친 명령, 코드 블록·인용·첨부 제외, 동작표 3단계×3모드×2출처, 이동 3종과 옛 키 보존, 게이트 연결, 묶음 알림 | 통과 |
| `tests/test_2c3_auto.py` | 10 | 자동 모드 켜기 조건(로컬+확인)·저장 안 됨·원격 거부·일시 멈춤·보호 항목 거부 | 통과 |
| `tests/test_2c4_rules.py` | 17 | 규칙 파일(정상/손상/손으로 쓴 고위험), 일치·만료·최대 개수, 제안과 버튼, 규칙 자동 허용 기록, 보호 경로, 묶음 항목 제외·항목 수 셈, 작업 범위, `/승인 규칙` | 통과 |
| `tests/test_2c5_remote_settings.py` | 12 | 모든 키의 화면 이름·기본값, 보호 키, 원격 두 키 구분, 전역 규칙 경고, Telegram 규칙 버튼 없음·위조 콜백, 규칙 API | 통과 |
| 전체 | 1739 | 기존 포함 | 통과 |

규칙 변경으로 고친 기존 시험(약해지게 고친 것 없음, 같은 내용을 새 규칙으로 다시 확인): 설정 버전 8→9, 승인 수준→승인 모드(`approval_level`→`approval_mode`, always/few/all→medium_up/high_only/auto), 보호 항목은 에이전트가 하면 카드 대신 거부(`test_rev22_*`, `test_rev25_*`, `test_safety_flow`, `test_2b2_*`), 말 명령 R2는 카드 없이 알림 후 진행(`test_natural_commands`), "같은 종류 허용" 삭제(`test_usability`, `test_2b4`), 승인 한도 기본 30, 고위험 원격 문구, 묶음 카드 시험의 메시지에서 경로를 뺌, `/승인` 슬래시 머리말 추가.

## 6. 시험 이의

별도 시험 담당의 `tests/approval_2c/`는 이 브랜치에 없어 만지지 않았고 돌리지 못했습니다. 이의 없음(시험을 받은 뒤 확인).

## 7. 남은 위험 · 세 OS 미확인 · 사용자가 정할 것

- 세 OS CI는 PR에서 확인(로컬은 macOS만). Windows는 파일 권한(600)이 적용되지 않고(기록·규칙 파일), 경로 판정의 Windows 경로는 형식 처리만 시험했습니다.
- 실제 모델 호출 확인, 실제 Telegram 기기, 원격 LAN 기기 시험은 하지 않았습니다(원격 웹은 `is_loopback`을 바꿔 모의). 미실시.
- CLI 카드에는 규칙 버튼이 없습니다(웹 카드 버튼과 설정 화면으로만). 자동 모드 일시 멈춤 카드·묶음 알림·작업 범위 UI는 웹 화면을 눈으로 확인하지 못했습니다(자바스크립트 문법만 확인).
- 말 명령 설정 변경 알림에 [되돌리기] 버튼은 없고, 되돌리는 슬래시 한 줄을 안내하는 기존 방식입니다.
- 사용자가 정할 것: ① 묶음 승인을 "고위험만 확인"에서도 쓸지(지금은 중위험까지 확인에서만), ② 말 명령 `기억 모드`를 보호 항목(에이전트가 만들면 거부)로 둔 것이 맞는지, ③ 작업 범위를 진행 줄에서도 해제하게 할지, ④ 이전 질문(모델의 파일 도구가 보호 설정을 읽고 쓰지 못하는지 확인할지)에 대한 답.
