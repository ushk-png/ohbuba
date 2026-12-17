# 2F-8 보고서: 영수증 정확도 보정(R1)과 설정·승인 저장 경로 CSRF 확인(R2)

지시서: OhBuba 2F-8 Rev 2.25 · 브랜치 `fix/receipt-and-csrf` · draft PR #61

## 1. 한 줄 결론

R1(영수증 "그 밖의 도구" 칸, "파일 변경 없음"은 읽기·내부 도구만일 때)과 R2(`/api/config`, `/api/approvals/*` 쓰기 요청의 CSRF 확인)를 넣었고, 새 시험이 먼저 실패한 것을 확인한 뒤 통과시켰습니다. 로컬 전체 시험과 CI 6개 조합이 모두 통과했습니다.

| 항목 | 커밋 |
| --- | --- |
| R1 | `1f4e703` fix(2F-8 R1): 영수증에 '그 밖의 도구' 칸을 두고 '파일 변경 없음'은 읽기·내부 도구만 돌았을 때만 붙인다 |
| R2 | `53e32bf` fix(2F-8 R2): /api/config와 /api/approvals/* 쓰기 요청에 /api/model과 같은 CSRF 확인을 넣는다 |
| 보고서 | 이 문서(docs 커밋) |

선행 조건: 2F-4(#55), 2F-5(#59), 2F-6b(#58, `feat/guards-and-cleanups`), 2F-7(#60)이 모두 `main`에 병합되어 있음을 `git log origin/main`으로 확인한 뒤 시작했습니다.

## 2. 시험 결과

| 단계 | 결과 |
| --- | --- |
| R1 새 시험, 구현 전 | 10개 중 7개 실패, 3개 통과(읽기만, 내부 도구만, 거절된 푸시: 원래부터 맞아야 하는 쪽) |
| R1 새 시험, 구현 후 | 10개 모두 통과 |
| R2 새 시험, 구현 전 | 9개 중 6개 실패, 3개 통과(올바른 CSRF로 저장, 올바른 CSRF로 승인 변경, 원격·세션 없음 거부: 원래부터 맞아야 하는 쪽) |
| R2 새 시험, 구현 후 | 9개 모두 통과 |
| 로컬 전체 `pytest -q` (Linux, Python 3.11 가상환경) | 2369 통과, 1 건너뜀(기존 "미실시" 시험), 실패 0, 약 2분 43초 |
| `ruff check .` | 통과 |

CI: 지시서는 12개 조합이라고 했지만 `.github/workflows/ci.yml`의 행렬은 **6개 조합**(ubuntu·macOS·Windows × Python 3.11·3.13)입니다. 워크플로가 `push`와 `pull_request` 둘 다에서 돌아 같은 커밋에 검사가 12개 붙습니다. 코드 커밋(`53e32bf`) 기준:

| 조합 | pull_request 실행 | push 실행 |
| --- | --- | --- |
| ubuntu / 3.11, 3.13 | 통과 | 통과 |
| windows / 3.11, 3.13 | 통과 | 통과 |
| macOS / 3.11, 3.13 | 통과 | 취소됨: GitHub가 macOS 실행기를 잡지 못함("not acquired by Runner … capacity constraints"), 코드와 무관 |

보고서 커밋을 올리면 CI가 다시 돕니다. 그 결과는 PR에서 확인합니다.

## 3. R1: 영수증

### 바꾼 것
- `src/ohbuba/kernel/exit.py`: `Receipt`에 `others_ok`, `others_failed`를 더하고, `format_receipt`의 순서를 파일 수정 → 명령 → 그 밖의 도구 → 시간 초과로 바꿨습니다. "파일 변경 없음"은 세어진 칸이 하나도 없을 때만 붙습니다.
- `src/ohbuba/kernel/loop.py`의 `_count_receipt`: `shell_run`은 명령, `writes_files` 도구는 쓰기(사용자 도구 제외), `action_class`가 READ이거나 내부 도구(`_internal_tool`: `plan_set`, `ledger_record`, 스킬 저장소 읽기 도구)면 세지 않고, **나머지는 모두 그 밖의 도구**로 셉니다. 목록에 없는 새 도구도 여기로 갑니다(안전한 쪽). 공급자 서버 검색은 원래 `_count_receipt`를 거치지 않아 그대로 "변경 없음" 쪽입니다.
- 게이트가 거절했거나 실행 전에 막힌 호출은 원래대로 세지 않습니다(`_count_receipt`는 실행 뒤에만 불림).

### 영수증 문구 예(시험이 그대로 확인하는 글)
1. 그 밖의 도구만(`memory_save` 1회): `이번 작업에서 실제로 한 일: 그 밖의 도구 1회(성공 1, 실패 0)`
2. 쓰기 + 그 밖의 도구(`files_edit` 1회, `memory_save` 또는 `git_push` 1회): `이번 작업에서 실제로 한 일: 파일 수정 1회(성공 1, 실패 0), 그 밖의 도구 1회(성공 1, 실패 0)`
3. 읽기만(`files_read`, `files_search`, `memory_search`): `이번 작업에서 실제로 한 일: 파일 변경 없음`

### 도구 분류 표

| 영수증 칸 | 도구 | 기준 |
| --- | --- | --- |
| 파일 수정 | `files_edit`, `files_delete` | `writes_files` |
| 명령 | `shell_run` | 이름 |
| 그 밖의 도구 | `memory_save`, `memory_update`, `memory_forget`, `schedule_create`, `ohbuba_command`, `skill_draft_write`, `tool_draft_write`, `git_push`, 모든 `user_*`, 목록에 없는 새 도구 | 읽기·내부·쓰기·명령이 아닌 나머지 |
| 세지 않음(읽기) | `files_read`, `files_search`, `git_status`, `git_log`, `git_diff`, `git_show`, `web_fetch`, `session_search`, `memory_search`, 공급자 서버 검색 | `action_class` READ |
| 세지 않음(내부) | `skill_load`, `skill_find`, `plan_set`, `ledger_record` | `_internal_tool` |

### 새 시험(`tests/test_2f8_receipt_other_tools.py`, `tests/tools_2e/test_2f8_receipt_user_tool.py`)
`memory_save`만, `schedule_create`, 실제 승인 뒤 로컬 bare 원격으로 실행된 `git_push`, 거절된 `git_push`(세지 않음), 사용자 도구(`user_echo-words`), 목록에 없는 가짜 쓰기 도구, 읽기만, 내부 도구만, 쓰기+그 밖의 도구, 문구 순서.

### 기존 시험
문구가 바뀌어야 하는 기존 시험은 없었습니다. 2F-4 시험의 시간 초과 문구는 `in`으로만 확인해서 순서 변경(시간 초과가 맨 뒤)에 영향을 받지 않았고, 기존 "파일 변경 없음" 시험은 읽기만 하거나 거절된 명령이라 그대로 맞습니다.

## 4. R2: CSRF

### 값을 바꾸는 POST 경로와 CSRF 적용 여부(`src/ohbuba/gateway/web/server.py`)

| 경로 | 이전 | 지금 | 원격 |
| --- | --- | --- | --- |
| `/api/config` | 없음 | **확인** | 거부(그대로) |
| `/api/approvals/rules` (삭제·모두 지우기) | 없음 | **확인** | 거부(그대로) |
| `/api/approvals/preset` | 없음 | **확인** | 거부(그대로) |
| `/api/approvals/auto` | 없음 | **확인** | 거부(그대로) |
| `/api/approvals/level` | 없음 | **확인** | 거부(그대로) |
| `/api/model` | 확인 | 확인 | 거부 |
| `/api/skills`, `/api/tools` | 확인 | 확인 | 거부 |
| `/api/schedules` | 확인 | 확인 | 일부만 허용(기존) |
| `/api/connect/*` | 확인 | 확인 | 거부 |
| `/message`, `/approve`, `/unstage`, `/stop`, `/command`, `/upload` | 없음 | 없음(바꾸지 않음) | 허용(LAN 채팅) |
| `/settings`, `/api/memory`, `/api/conversations` | 없음 | 없음(바꾸지 않음) | 처리기마다 다름 |

구현: POST 분기 앞에서 위 다섯 경로(`CSRF_POST_PATHS`)의 **이 컴퓨터 요청**에 `_csrf_ok`(본문의 `csrf`, `/api/model`과 같은 함수)를 확인하고, 없거나 틀리면 403 "화면을 새로 고친 뒤 다시 시도하세요"로 거부합니다. 다섯 경로는 모두 원래 원격을 CSRF와 상관없이 거부하므로, 원격 요청은 기존 처리기가 같은 응답으로 거부하게 두었습니다. Host, 차단, 세션 쿠키, Origin 검사 순서는 바꾸지 않았습니다. 거부 응답과 감사 기록에는 상태 코드, 경로, 고정 문구만 남고 CSRF 값, 쿠키, 설정 값은 없습니다(시험으로 확인).

### 화면 코드에서 고친 곳
`src/ohbuba/gateway/web/static/app.js`의 `connectPost`. 설정 저장(`/api/config`), 승인 방식(`/api/approvals/level`, `/auto`, `/preset`), 승인 규칙(`/api/approvals/rules`)은 이미 모두 `connectPost`로 부르고 있었고 `connectPost`는 `csrf`를 실어 보냈습니다. 다만 연결 화면을 열기 전에는 `csrf`가 비어 있을 수 있었습니다. 그래서 `/api/model` [적용]과 같은 방식으로, `csrf`가 비어 있으면 `/api/connections`에서 먼저 받은 뒤 보내게 했습니다.

### 시험(`tests/test_2f8_csrf_settings.py`)
CSRF 없음·틀림·빈 값으로 `/api/config` 저장 → 403, 값 그대로 / 올바른 CSRF → 저장, 범위 밖 값은 여전히 400 / 승인 네 경로(level, preset, auto, rules)도 같은 세 경우 / 세션 없는 요청은 다섯 경로 모두 401, 원격 요청은 올바른 CSRF여도 403 / 거부 글·기록에 CSRF·쿠키·설정 이름이 없음 / 화면 코드 정적 확인.

### 기존 시험에서 고친 것
`tests/test_usability.py`의 `_json` 도우미가 `/api/connect*`뿐 아니라 `/api/config`, `/api/approvals/*` POST에도 CSRF를 실어 보내게 했습니다(확인을 느슨하게 하지 않고 시험 쪽이 보내게 함). 원격으로 바꾼 시험에서는 CSRF를 받을 수 없어 빈 값을 보내고, 그 요청은 원래대로 거부됩니다. 이 도우미를 쓰는 `test_2c3_auto.py`, `test_rev22_approval_scope.py`, `approval_2c/test_auto_remote_misc.py`는 고치지 않고 통과합니다.

## 5. 못 돌린 것과 이유

- 실제 브라우저에서 설정 저장·승인 방식·규칙 변경 화면 동작: 확인 못 함(브라우저 없음).
- Node 가짜 DOM 시험: 미실시. 저장소에 Node 가짜 DOM 시험 환경이 없어 정적 확인(정규식으로 호출 함수와 `connectPost` 본문 검사)만 했습니다.
- CI macOS 2개(push 실행): GitHub 실행기 부족으로 취소됨. 같은 커밋의 pull_request 실행에서 macOS 2개는 통과.
- 로컬은 Linux만 돌렸습니다. 이 작업 컨테이너의 임시 가상환경에 `pip install -e '.[dev]'`로 이 저장소의 개발 의존성을 설치해 돌렸습니다.

## 6. 범위 밖이라 고치지 않은 것

- `src/ohbuba/gateway/web/server.py` 936~991줄 근처의 `/message`, `/approve`, `/unstage`, `/stop`, `/command`, `/api/memory`, `/settings`, `/api/conversations`, 925줄 근처 `/upload`: 값을 바꾸는 POST인데 본문 CSRF 확인이 없습니다. 세션 쿠키(`SameSite=Strict`), 같은 출처 Origin 검사, Host 검사는 있습니다. 지시서는 "같은 규칙으로 처리"라고 했지만, 이 경로들은 채팅·승인 버튼처럼 LAN 원격 화면에서도 쓰고 웹 시험 다수가 이 경로를 부르므로, 넣으면 채팅 흐름 전체와 원격 동작이 바뀝니다. 보안 동작을 넓게 바꾸는 결정이라 이번에는 목록만 적고 사용자 결정을 기다립니다.
- `/api/approvals/level`은 모드 값 검사(400)를 원격·CSRF 검사보다 먼저 합니다(기존 순서). 값은 바뀌지 않아 그대로 두었습니다.

## 7. 다음 단계

- 사용자: PR #61 검토와 병합.
- 결정 필요: 6절의 채팅·승인·기억·대화 경로에도 CSRF를 넣을지.
