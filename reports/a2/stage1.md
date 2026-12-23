# 카드 감소 A2 단계 1 보고서 (지시서 Rev 2.51, 2F-31)

## 한 줄 결론

단계 1의 푸시 사전 검사, 셸 직접 푸시·발송 카드, 깨끗한 환경, 거부 문구 일정화, 그리고 0단계에서 찾은 지목 폴더 읽기 결함 수정(사용자 결정 (가))을 마쳤습니다. 4.1.1은 2F-32에서 이미 끝나 있었습니다. `ruff check .`는 통과했고, 전체 `pytest -q`는 1회 돌려 1건이 실패했으며 그 시험의 기대값을 사용자 결정에 맞춘 뒤 해당 파일만 다시 돌려 통과했습니다.

## 통과 기준 표 (단계 1 해당분)

| # | 기준 | 결과 | 확인 |
| --- | --- | --- | --- |
| 1 | 자동 통과는 감사 기록에 사용자 승인으로 남지 않음 | 통과(2F-32에서 끝남) | `test_2f32_retest_findings.py`의 두 시험이 남아 있고 통과 |
| 2 | 푸시는 전용 도구로만, 사전 검사를 어기면 카드 | 통과 | `tests/test_a2_stage1.py` 4.1.2 시험(맞는 예시: 깨끗한 변경은 검사 통과, 틀린 예시: 목록 밖 원격·보호 브랜치·키 모양·이메일 모양·크기 초과·이진 파일은 카드, 승인 뒤 인자 바꿈은 거부) |
| 3 | 셸 직접 푸시·발송은 카드, 키 환경변수는 셸에 안 넘어가고 정상 변수는 남음 | 통과 | 셸 `git push`(사용자가 명령을 그대로 적은 경우, `high_only`·`auto`), `mail` 카드, `git status`는 영향 없음, `clean_env` 시험 |
| 4 | 보안 거부 문구가 모델에게 일정하고 안내 문구는 유지 | 통과 | 거부 사유가 달라도 모델 문구가 `SECURITY_DENIED_TEXT` 하나, 셸 푸시 카드 거절 뒤에도 "푸시는 git_push 도구로" 안내 |
| 12 | 새 설정을 모델이 읽거나 쓸 수 없음 | 통과(기존 장치) | `safety.push.*`는 보호 설정 키 `safety.`에 속하고 `config.yaml` 읽기도 보호 항목 |
| 13 | 푸시 키·텔레그램 토큰이 로그·카드·보고서·시험 데이터에 안 나옴 | 통과 | 키 모양 시험에서 값이 카드에 나오지 않음을 확인. 어부바는 푸시 키를 저장하지 않음 |
| 14 | 프롬프트 4,700자 이하 | 통과 | 4,654자(Linux) |
| 15 | `ruff check .`, `pytest -q` 통과 | 통과 | 아래 시험 결과 |

## 0단계 표 (코드를 바꾸기 전, `origin/main` `8c9fc6e`)

## 0단계 표

| # | 항목 | 확인 결과 |
| --- | --- | --- |
| 1 | 푸시·발송 경로 | 푸시 전용 도구 `git_push`가 이미 있습니다(`tools/git_push.py`, `action_class = OUTBOUND`). 사전 검사(허용 원격, 보호 브랜치, 추가된 줄 비밀 검사, 크기 상한)는 없고, 기본 브랜치면 카드에 "(기본 브랜치입니다)"만 붙입니다. 강제 푸시 인자는 받지 않습니다. 셸의 `git push`는 `shellrisk`가 `exfil`(외부)로 분류해 고위험입니다. **발송(메일 등) 도구는 없습니다.** |
| 1-1 | 지금 푸시 판정 | 고위험 동작표: 에이전트가 만든 푸시는 카드, 사용자가 요청한 푸시는 "알림 후 진행"(카드 없음), 자동 모드는 알림 후 진행. 셸 `git push`도 같습니다. 즉 지금은 "셸 푸시는 항상 카드"가 아닙니다. |
| 2 | 외부 통신 경로 | 모델이 부를 수 있는 것: `git_push`(전용), `web_fetch`(URL 인자, 게이트가 주소 유출·비밀 모양 검사), 공급자 내장 웹 검색(`models/xai.py`, 서버에서 실행되어 **실행 전에 막을 수 없음**, `_record_searches`가 사후 경고만 함), 셸 네트워크 명령(curl·wget·scp·nc·mail·rsync·gh·npm publish 등 → `exfil`), 사용자 도구(`user_tool`, 실행 파일이 무엇을 하는지 모름). 메신저 발송 도구·브라우저 도구는 없습니다. `screen_capture`는 내 화면 읽기(READ)라 밖으로 보내지 않습니다. 모델과 무관한 어부바 자체 통신: 모델 API, Telegram API(채널 응답), 업데이트·로그인·앱 설치. |
| 3 | 푸시 키 저장 | 어부바는 푸시 키를 저장하지 않습니다. `git_push`는 시스템 `git`을 부르고 사용자의 git 자격 증명(자격 증명 도우미, SSH 에이전트 등)을 그대로 씁니다. 채팅·로그로 새는 곳은 없고 출력은 `redact`합니다. 단 `gitutil.py:30`은 `git`에 **환경변수 전체**를 넘깁니다(셸만 거름). |
| 4 | 감사 기록 | `safety/gate.py`(2F-32 수정 뒤)가 `last_outcome is not None and not last_card_id`로 자동 통과를 알아보고 "자동 통과(승인 모드 규칙): ..."로 적습니다. `gateway/hub.py`의 자동 통과는 카드 ID 없이 끝나며 `approvals/log.jsonl`에는 카드로 물은 것만 남습니다(`gate._log_decision`). |
| 5 | 판정 모듈·보호 항목·해시 | **`DecisionEngine.evaluate()`는 제품 코드 어디에서도 부르지 않습니다**(시험 `test_card_reduction_a1.py`만 부름). 게이트는 판정 모듈의 장부(허용 장부, 프로세스·파일 장부)만 쓰고, 실제 판정은 `gate.review` 안의 조건문과 `modes.decide` 동작표가 합니다. 그래서 `add_rule`로 규칙을 더해도 지금은 동작이 바뀌지 않습니다. 보호 항목 목록: `safety/scope.py:is_a1_protected_path`의 `protected_suffixes`(`/safety`, `/trash`, `/approvals/rules.yaml`, `/workbench`, `~/.ohbuba/` 기준). 승인 해시: `safety/approval.py:action_hash`(도구 이름 + 인자 정규 JSON의 SHA-256). |
| 6 | 셸 환경변수·거부 문구 | `tools/shell_run.py:child_env`가 비밀 이름(`SECRET_MARKERS`·`SECRET_PARTS`, `XAI_API_KEY`)과 비밀번호가 든 URL 값, `OHBUBA_DEV`·`OHBUBA_SERVICE`를 뺍니다. 스킬 실행기는 정의에 적은 변수만 넘깁니다. `git` 호출(`gitutil.py`)은 거르지 않습니다. 거부 문구는 여러 개입니다: `REFUSE_PROTECTED_TEXT`(gate.py:79), `PROTECTED_LINK_TEXT`(scope.py:347, 대상 경로를 보여 줌), 스킬 보호 `DENY_TEXT`, 주소 비밀 모양 `ToolError` 등. 이유가 문구마다 다르게 모델에게 갑니다. |
| 7 | 외부 문장 경고 | `safety/provenance.py`: 도구 결과 조각을 기억했다가 인자에 12자(로컬 출처 30자) 이상 겹치면 경고, 이때 모든 모드에서 카드(점검 A S2). 턴 단위 표시 `gate.turn_external_seen`(loop.py:1539에서 턴마다 초기화)은 지금 **삭제 카드 유지에만** 쓰입니다. 작업대는 항목 단위 `external_text`가 있고(`workbench.py`), 기억·스킬 초안에는 표시가 없습니다. 웹 검색 결과는 `turn_external_seen`을 켜지 않습니다. |
| 8 | Telegram | `gateway/telegram/adapter.py`: 개인 1:1·허용 사용자만, 명령은 한국어 슬래시(`/정리 /검토 /프로필 /상태 /중지 /예약 /스킬 /도구 /잠금`). **전달 메시지를 구분하지 않고**(`forward_origin` 확인 없음), 첨부 설명(caption)도 사용자 글로 받습니다. 읽기 폴더 제한·보낼 양 상한(글자 수)은 없고 `max_message_parts`(조각 수 5)만 있습니다. `approve_high_risk_remote` 기본 꺼짐(`config_schema.py:90`), 원격 고위험 요청은 에이전트 작업으로 낮춤(`allow_high_risk_requests` 기본 꺼짐). 무인 실행: `schedule/unattended.py`의 `UnattendedApprover`, 계획 허용은 `safety/plan_grant.py`. |
| 9 | 승인 모드 | `safety/modes.py:resolve_mode`가 `approvals.mode`(없으면 옛 `approvals.default_level`)를 읽습니다. 자동은 저장하지 않아 `high_only`로 낮춥니다. 기본 `high_only`. |
| 10 | 파일 읽기 외부 처리 | `files_read`·`doc_read`(그리고 `shell_run`, `files_search`, `git_read`, `app_tool`, `user_tool`)가 `external_source = True`입니다. 읽으면 출처 기억에 넣고 `turn_external_seen`을 켭니다(예외: 이번 세션에 모델이 쓰고 안 바뀐 파일). 그래서 **내 프로젝트 파일을 읽은 뒤의 삭제도 카드**가 됩니다. 설계서 6.2절("사용자의 프로젝트 파일은 꼬리표 대상이 아님")과 다릅니다. 고치지 않았습니다. |
| 11 | 지목 폴더 읽기 | **결함 재현됨.** 가짜 승인자 + 실제 게이트 + `files_read`/`doc_read`로, 메시지 "~/projects/notes 폴더의 a.txt 읽어줘"에 대해 `high_only`·`medium_up` 모두 카드 없이 통과했지만 `outside_ok=False`라 `Workspace.resolve()`가 "작업 공간 밖의 경로는 읽을 수 없음"을 냈습니다. 원인: 게이트가 지목 폴더 안이면 이유를 붙이지 않고 `outside_read=True`로 두지만, 이유가 없는 읽기는 `_decide_by_origin`의 `Verdict(True, outside_ok=False)`로 끝나 허용이 도구까지 전달되지 않습니다. `httpx`가 없어 커널 전체(가짜 모델) 재현은 못 했고, 게이트와 도구만으로 재현했습니다. 고치지 않았습니다. |


## 사용자 결정 (2026-12-23)

1. 판정 모듈 연결: 게이트가 A2 규칙(`A2_RULES`)만 판정 모듈로 평가하고 기존 판정과 합쳐 더 엄격한 쪽을 따른다.
2. 이름: 푸시 도구는 기존 `git_push`. 설정 `safety.push.allowed_remotes`·`protected_branches`·`max_added_bytes`. 단계 3용으로 `channels.telegram.read_folders`·`max_send_chars`, `safety.auto_pass.*`, `safety.card_learning.days`, Telegram 명령 `/폴더`·`/분량`·`/되돌리기`.
3. 카나리는 `~/.ohbuba/` 안의 별도 미끼 파일(단계 2).
4. 푸시 키: 새 저장 없이 사용자 git 자격 증명 사용. 자격 증명은 읽거나 출력하지 않는다.
5. 지목 폴더 읽기는 카드를 거쳐 고친다(승인은 폴더 단위·이번 실행 한정). '~'·상위 폴더·보호 폴더·비밀 경로·링크 탈출은 카드 없이 거부. 프로젝트 파일 꼬리표만 없애고 문서 읽기·웹 가져오기·내려받은 폴더는 유지(단계 2).
6. 가지·설치: 아래 "결정한 것".

## 시험 결과

- 새 시험: `tests/test_a2_stage1.py` 26개(임시 홈, 임시 로컬 저장소와 로컬 bare 원격, 가짜 모델, 가짜 PATH 없이 시험용 파이썬만). 모두 통과. A2 규칙을 끈 상태로 돌리면 셸 푸시·푸시 자동 통과 시험 5개가 실패하는 것을 확인했습니다(시험이 규칙을 실제로 잡음).
- 관련 시험 먼저: 푸시·게이트·승인·환경·문서 읽기 관련 파일들을 여러 번 나눠 돌림(마지막 묶음 40개 통과).
- 전체 `pytest -q` **1회**: `1 failed, 3414 passed, 2 skipped in 340.36s`. 실패 1건은 `tests/test_doc_readers.py::test_safety_workspace_outside_secret_and_named_folder`로, 지목 폴더 읽기에서 "files_read와 같은 판정(카드 없음)"을 카드 목록의 동등 비교로 확인하던 부분입니다. 사용자 결정 (가)로 둘 다 카드 한 장이 되어 카드 객체 내용이 달라 실패했고, 비교를 "둘 다 카드 한 장 + 같은 결과"로 바꾼 뒤 그 파일만 다시 돌려 통과했습니다. 전체는 다시 돌리지 않았습니다.
- `ruff check .`: 시험 가상환경의 ruff 0.17.8로 `All checks passed!`. (작업 상자의 다른 ruff 0.16.9는 `main`에도 있는 I001 2건을 보고하는데, 버전 차이라 손대지 않았습니다.)
- PR #130 CI: 첫 푸시에서 ubuntu·macOS가 `tests/test_2f1_reliability.py::test_a8_shell_child_env_drops_restart_variables` 1건으로 실패했습니다. 4.1.4에서 `OHBUBA_*`를 넘기지 않게 바꿨는데 이 시험이 "다른 OHBUBA_ 변수는 넘어간다"를 기대했기 때문입니다. 지시서 4.1.4에 맞춰 기대값을 바꿨습니다(아래 "바꾼 기존 시험").
- 시험 실행 시간: 한 번의 실행은 모두 25분 이하(전체 시험 5분 40초).

## 바꾼 기존 시험

| 이유 | 파일 수 | 시험(경우) 수 | 줄 |
| --- | --- | --- | --- |
| 4.1.5 거부 문구: 거부 확인 내용은 그대로, 찾는 문구만 상수 `SECURITY_DENIED_TEXT`로 | 11 | 80 | +31 −21 |
| 4.1.4 `OHBUBA_*` 변수도 넘기지 않음(`test_2f1_reliability.py`) | 1 | 1 | +2 −2 |
| 지목 폴더 카드(`test_doc_readers.py`) | 1 | 1 | +2 −2 |

4.1.5에서 바꾼 파일: `skills_2e/test_s01_protection.py`, `test_2b2_unattended.py`, `test_2c3_auto.py`, `test_2c4_rules.py`, `test_2f7_protected_links.py`, `test_history.py`, `test_rev22_approval_scope.py`, `test_rev25_safety_followup.py`, `test_safety_flow.py`, `test_web_kernel.py`, `tools_2e/test_s01_s03_s04_protection.py`. `test_2f7_protected_links.py`의 "거부 문구에 실제 경로 대신 ~/만" 시험은 같은 확인을 사용자 화면 쪽(실행 끝 알림 줄)으로 옮겼습니다.

## 결정한 것

- **판정 연결**: `safety/decision.py`에 `A2_RULES`와 `DecisionInput` 필드(`is_push`, `push_check_passed`, `has_strong_tag`, `is_shell_push_or_send`, `is_named_folder_read`)를 더했습니다. 게이트는 같은 장부를 쓰는 A2 전용 `DecisionEngine`을 두고, A2 규칙이 하나도 걸리지 않으면 기존 판정을 그대로 씁니다. 카드면 모드·요청 출처와 상관없이 카드(기존 "외부 문장" 강제 카드와 같은 길), 통과 + 기록이면 감사 기록에 "자동 통과(푸시 사전 검사 통과, 통과 + 기록)"로 남깁니다. 새 판정 경로나 승인 우회 경로는 만들지 않았습니다.
- **푸시 자동 통과**: 코드 상수 `PUSH_AUTO_PASS_ENABLED = False`(설정 항목 아님). 단계 2의 꼬리표 시험이 통과하면 켭니다.
- **허용 원격 비교**: 원격 이름이 아니라 `git remote get-url`로 얻은 주소를 `호스트/경로`로 바꿔 목록과 비교합니다(https·ssh·scp 모양, 끝의 `.git`과 `/`는 무시). 모델이 원격 이름을 다른 주소에 붙여도 목록 밖이면 카드입니다.
- **신뢰 대상(`policy.trusted`)**: 기존 사용자 설정이라 없애지 않았습니다. 신뢰 대상은 허용 원격 목록을 대신할 뿐이고, 보호 브랜치·비밀 검사·크기 상한·이진 파일에 걸리면 카드를 생략하지 않습니다.
- **강제 푸시**: `git_push`는 강제 푸시 인자를 받지 않아(`HEAD:refs/heads/<브랜치>`만) 따로 검사하지 않았습니다.
- **비밀 검사**: 이번 범위(`작업 시작 커밋..HEAD`)의 추가된 줄만 `redact()`의 키 모양 규칙과 이메일 정규식으로 봅니다. 카드에는 "파일: 종류"만 보이고 값은 보이지 않습니다.
- **셸 푸시·발송**: `shellrisk`의 `exfil` 분류(git push, mail·sendmail, scp·sftp·nc, rsync 원격, curl·wget 업로드, npm·cargo·twine publish, docker push, gh pr·issue·release 쓰기, aws s3·gsutil 복사)를 모두 카드로 봅니다. 명령 문자열 검사는 보안선이 아니라 편의이며, 스크립트 안에서 일어나는 통신은 잡지 못합니다(샌드박스 도입 전까지 남는 한계).
- **깨끗한 환경에서 걸러 내는 패턴**: 이름에 `KEY`, `TOKEN`, `SECRET`, `PASSWORD`, `PASSPHRASE`(이번에 더함)가 들어 있거나 `_`로 나눈 조각이 `CREDENTIAL(S)`, `AUTH`, `PAT`, `PASSWD`인 변수, `XAI_API_KEY`, 값에 비밀번호가 든 주소(`scheme://user:pass@host`), `OHBUBA_`로 시작하는 변수(이번에 더함)를 뺍니다. `SSH_AUTH_SOCK`, `GPG_AGENT_INFO`, `PATH`, `HOME`은 넘깁니다. 적용 범위: 셸 명령(`shell_run`)과 완료 검사 명령(`checks/runner.py`, pytest 등). 스킬 실행기는 원래 정의에 적은 변수만 넘깁니다.
- **거부 문구**: 모델에게는 `"오류: 허용되지 않음\n다음: 같은 시도를 반복하지 말고, 필요하면 사용자에게 알리세요."` 한 가지(`safety/gate.py`의 `SECURITY_DENIED_TEXT`). 적용: 보호 항목 접근, 링크로 닿는 보호 항목, 스킬 보호 경로, 주소의 비밀 값 모양, 에이전트가 만든 보호 항목 변경, 지목 폴더 거부. 실제 이유는 감사 기록 `denial`과 실행 끝 알림 줄(`보안 거부(도구): 이유`)에 남깁니다. 시스템 지침의 승인 카드 줄에 "허용되지 않음"이면 다시 시도하지 않는다는 말을 더했습니다.
- **지목 폴더 읽기**: 게이트는 지목 폴더면 이유를 붙이지 않고 통과시켰지만 `outside_ok=False`가 도구까지 가서 "작업 공간 밖" 오류가 났습니다. 이제 지목 폴더 읽기는 A2 규칙으로 카드가 뜨고, 승인하면 허용 장부에 그 폴더를 **이번 실행 한정**으로 넣습니다(`grant_folder_read(..., run_id=...)`). 이미 허용된 밖 읽기가 이유 없이 통과할 때 허용이 도구까지 가도록 `outside_ok`를 넘깁니다. 지목에서 홈의 상위 폴더도 빼고(전에는 `~`와 `/`만 뺐음), '~'·상위 폴더·`~/.ohbuba` 지목, 지목 폴더 안의 비밀 경로, 마지막 이름이 링크로 밖을 가리키는 경로는 카드 없이 거부합니다.
- **가지 이름**: 지시서는 `feat/card-reduction-a2`이지만, 이 작업 환경은 `claude/project-thread-1ibqqt`에만 올릴 수 있어서 그 가지를 썼습니다(사용자 승인).
- **설치**: `httpx` 0.29.0과 `ruff` 0.17.8을 저장소 밖 임시 시험 가상환경에만 설치했습니다. 의존성 목록(`pyproject.toml`)은 바꾸지 않았습니다.

## 측정

- 시스템 프롬프트: 4,641자 → 4,654자(Linux, 상한 4,700자). Windows는 OS·셸 이름 때문에 약 10자 더 깁니다(기존 시험 주석).
- 카드 수는 새로 재지 않았습니다(재시험은 하지 않기로 함).

### 새 설정 초기값

| 설정 | 초기값 |
| --- | --- |
| `safety.push.allowed_remotes` | `[]`(비면 항상 카드) |
| `safety.push.protected_branches` | `main`, `master`, `trunk`, `develop` |
| `safety.push.max_added_bytes` | 1,048,576(1MB) |

## 변경 파일 목록 (`git diff --name-only origin/main..HEAD`)

- `reports/a2/progress.md`
- `src/ohbuba/checks/runner.py`
- `src/ohbuba/config_schema.py`
- `src/ohbuba/prompts/system.md`
- `src/ohbuba/safety/allow_ledger.py`
- `src/ohbuba/safety/decision.py`
- `src/ohbuba/safety/gate.py`
- `src/ohbuba/safety/scope.py`
- `src/ohbuba/tools/base.py`
- `src/ohbuba/tools/git_push.py`
- `src/ohbuba/tools/shell_run.py`
- `tests/skills_2e/test_s01_protection.py`
- `tests/test_2b2_unattended.py`
- `tests/test_2c3_auto.py`
- `tests/test_2c4_rules.py`
- `tests/test_2f1_reliability.py`
- `tests/test_2f7_protected_links.py`
- `tests/test_a2_stage1.py`
- `tests/test_doc_readers.py`
- `tests/test_history.py`
- `tests/test_rev22_approval_scope.py`
- `tests/test_rev25_safety_followup.py`
- `tests/test_safety_flow.py`
- `tests/test_web_kernel.py`
- `tests/tools_2e/test_s01_s03_s04_protection.py`
- `reports/a2/stage1.md`

## 충돌과 한계

- 판정 모듈의 `evaluate()`를 게이트가 부르지 않던 구조는 A2 규칙에만 연결했습니다. A1 기본 규칙은 여전히 게이트의 조건문이 판정합니다.
- git 호출(`gitutil.py`)은 환경을 거르지 않았습니다. 푸시가 사용자의 git 자격 증명 도우미를 그대로 써야 하는데, 도우미가 토큰 환경변수를 읽는 경우 걸러 내면 푸시가 깨질 수 있기 때문입니다. git 읽기 도구 출력은 지금처럼 가립니다.
- 완료 검사 명령(pytest 등)에도 비밀 변수를 넘기지 않게 했습니다. 프로젝트 시험이 비밀 환경변수를 필요로 하면 검사가 실패할 수 있습니다(이 저장소 시험에서는 보지 못함).
- 지목 폴더 추출(A1)은 `~/`·`/`로 시작하는 경로만 알아봅니다. Windows의 드라이브 경로(`C:\...`)는 지목으로 보지 않아 일반 작업 공간 밖 읽기 카드로 갑니다. 그래서 "홈의 상위 폴더 지목" 거부 시험은 Windows에서 건너뜁니다(CI에서 확인).
- 지목 폴더 안의 **중간 폴더**가 링크로 밖을 가리키면 "링크 탈출"로 거부하지 않고, 일반 작업 공간 밖 읽기 카드로 갑니다. `..`로 지목 폴더를 벗어나는 경로도 일반 카드입니다.
- 실행 끝 알림 줄(사용자 화면)에 자세한 거부 이유가 남는데, 이 답이 대화 기록에 들어가면 다음 턴의 모델도 볼 수 있습니다. 확인하지 못했습니다.
- 공급자 내장 웹 검색은 서버에서 실행되어 실행 전에 막을 수 없습니다(단계 2 카나리·비밀 검사에서 사후 확인만 가능).
- 설계서 "카드 감소 Rev 1.5"는 저장소와 프로젝트 파일에 없어 지시서만 보고 했습니다.
- 4.1.2와 4.1.3은 게이트의 같은 부분을 고쳐 한 커밋(`b4162d3`)입니다.
- Windows CI에서 새 시험 `test_shell_and_check_commands_do_not_receive_secret_variables` 1건이 실패했습니다. PowerShell에서 따옴표로 감싼 실행 파일 경로를 `&` 없이 불러 생긴 시험 쪽 문제라, 기존 시험과 같은 방식(`& '<파이썬>'`)으로 고쳤습니다. 제품 코드는 바꾸지 않았습니다.

## 다음 단계

단계 2(출처 꼬리표와 유출 방지)입니다. 25분 실행 상한 때문에 여기서 멈춥니다. 사용자가 "이어서"라고 하면 단계 2를 시작합니다.
