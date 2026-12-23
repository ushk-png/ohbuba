# OhBuba 재시험 발견 사항 수정 보고서 (Rev 2.53, 2F-32)

## 한 줄 결론

항목 A(자동 통과를 감사 기록에 "자동 통과(승인 모드 규칙)"로 구분), 항목 B(제출물이 여럿인 큰 요청의 첫 `plan_set` 허용)를 고쳤고, 항목 C(없는 파일의 `files_edit`)는 기존 오류 안내가 이미 분명해 코드·설명을 바꾸지 않고 시험만 더했습니다. `ruff check .`와 전체 `pytest -q`가 통과했고, 도구 정의 크기 상한은 그대로입니다.

## 통과 기준 표

| # | 기준 | 결과 | 확인 |
| --- | --- | --- | --- |
| 1 | 자동 통과는 감사 기록에 사용자 승인으로 남지 않음. 사용자가 누른 승인은 "사용자가 승인함" | 통과 | `test_hub_auto_pass_is_not_logged_as_user_approval[high_only/auto]`, `test_user_clicked_approval_is_logged_as_user_approval` |
| 2 | 판정 결과와 `approvals/log.jsonl` 동작 불변 | 통과 | 기록 문구 한 줄만 바꿈. 기존 승인 시험(`approval_2c`, `test_2c1_cards`, `test_2c3_auto`, `test_2c4_rules` 등) 그대로 통과 |
| 3 | 산출물이 여럿인 큰 요청의 첫 `plan_set`이 거부되지 않음 | 통과(재현 후 수정) | 수정 전 `test_big_multi_deliverable_request_can_plan_on_first_call` 실패 확인 → 수정 후 통과 |
| 4 | 단순 요청의 `plan_set` 남용은 여전히 거부 | 통과 | `test_simple_request_first_plan_set_is_still_rejected`("안녕"/실행 요청/조회 요청), `test_model_listed_requirements_do_not_unlock_first_plan_on_greeting`, 기존 `test_kernel_step2::test_plan_tool_is_blocked_on_direct_answer_path`와 2F-24 시험 그대로 통과 |
| 5 | 없는 파일의 `files_edit`은 분명한 안내와 함께 실패, 도구 정의 크기 예산 상수 그대로 | 통과 | `test_files_edit_on_missing_file_fails_with_new_file_guidance`, `DEFINITIONS_MAX_CHARS = 26_870` 변경 없음 |
| 6 | `ruff check .`와 `pytest -q` 통과 | 통과 | 아래 시험 결과 |

## 0단계 표 (코드를 바꾸기 전, 읽기 전용)

| # | 항목 | 확인 결과 (`origin/main` `6cda449`) |
| --- | --- | --- |
| 1 | 감사 기록 문구 | `src/ohbuba/safety/gate.py:642-643`이 `_approver.ask(card)` 뒤 항상 `"사용자가 승인함: ..."`을 기록합니다. `gateway/hub.py:476-486`은 승인 모드 규칙으로 카드 없이 통과하면 `last_outcome`, `last_card_id`, `last_channel`을 `""`로 둡니다. `gate.py:1179-1182`(`_log_decision`)는 `outcome is not None and not card_id`로 이 경우를 알아보고 `approvals/log.jsonl` 기록을 건너뜁니다. 기존 "사용자가 승인함" 문구에 기대는 화면·코드는 없습니다. 가짜 모델 + `Gateway`로 재현: 작업 공간 밖 읽기(`files_read /etc/hostname`)가 `high_only`·`auto`에서 카드 없이 통과하고 감사 기록에 "사용자가 승인함: 작업 공간 밖 읽기: ..."로 남으며 `approvals/log.jsonl`에는 남지 않았습니다. |
| 2 | `plan_set` 거부 | `src/ohbuba/tools/plan_set.py:44-49`: `tool_uses_this_turn == 0`이면 요청 크기와 상관없이 "이번 요청에서 아직 다른 도구를 쓰지 않았습니다..."로 거부. 50-60행: 3회 미만이고 단순 실행 요청이면 거부(예외: 이미 계획·요구사항이 있는 세션, 세션 요구사항 3개 이상). `plan_set`은 `NON_WORK_TOOLS`라 도구 호출 수에 세지 않으므로 첫 `plan_set`이 거부되면 다시 불러도 계속 0회입니다. "단순 실행 요청" 판정은 `src/ohbuba/kernel/work_contract.py:298-303`(`is_simple_run_request`: 60자 이하, 다단계 표현 없음, 실행·조회 표현 또는 20자 이하 후속 요청). 제출물 추출은 `extract_deliverables`(`work_contract.py:217-239`, `MIN_SEEDED = 3`). |
| 3 | `files_edit` | 새 파일 전용 도구는 없고 `files_edit`이 새 파일 만들기(`start_line=1, end_line=0, old_text=""`)를 겸합니다. `src/ohbuba/tools/files_edit.py:139-154`는 없는 파일에 편집 형식으로 부르면 "파일이 없어 고칠 수 없음: <경로>", 이유 "새 파일은 start_line=1, end_line=0, old_text=\"\"로만 만들 수 있습니다.", 다음 "경로를 확인하거나 새 파일 형식으로 호출하세요."를 돌려줍니다. 설명 `tools/descriptions/files_edit.md` 2행에도 새 파일 형식이 있습니다. 도구 정의 크기 26,866자(상한 26,870자, 여유 4자). |
| 4 | 재시험 임시 폴더 기록 | 실제 재시험(Rev 2.48) 기록은 없음. 다만 0단계 재현 폴더 `/tmp/2f32-repro`에 가짜 모델 재현 기록이 남아 있었고, `A_*_plan_first` 두 건의 오류 문구는 "오류: 도구 오류 — plan_set을 지금은 쓸 수 없음 / 이유: 이번 요청에서 아직 다른 도구를 쓰지 않았습니다. 바로 답할 수 있는 요청에는 계획을 만들지 않습니다."였습니다. `A_*_read_then_plan`(먼저 `files_read`)은 저장에 성공했습니다. |

## 재현 여부

- A: 재현됨(위 0단계 1번).
- B: 재현됨. 수정 전 코드(`git stash`로 소스 변경만 잠시 되돌린 상태)에서 새 시험 파일을 돌리면 A 2건과 B 1건(`test_big_multi_deliverable_request_can_plan_on_first_call`, 요청 "작은 앱을 만들어 설치 파일, 사용 설명서, 시험 보고서를 제출해줘", 첫 호출 `plan_set`)이 실패했습니다. 이때 C 시험 1건도 실패했는데, 시험 준비(작업 공간·세션 ID) 문제였고 시험을 고친 뒤 통과했습니다.
- C: 없는 파일 + 편집 형식 호출은 기존 코드에서 이미 새 파일 형식을 안내하며 실패합니다(시험으로 확인).

## 시험 결과

- 관련 시험 먼저: `tests/test_2f32_retest_findings.py`, `test_descriptions.py`, `test_kernel_step2.py`, `test_2f24_run_efficiency.py`, `test_files_edit.py`, `test_2f13_work_contract_and_plan_grant.py`, `test_2f16_provenance_plan.py`, `test_2f19_research_repeat_plan_revise.py`, `test_2c3_auto.py`, `test_2c1_cards.py`, `test_2c4_rules.py`, `tests/approval_2c`, `test_2f14_context_cost.py`, `test_gateway*` → `485 passed`.
- `/workspace/ohbuba-2b-venv/bin/ruff check .` → `All checks passed!` (처음 한 번 import 정렬 I001이 나와 정렬만 고침).
- 전체 `/workspace/ohbuba-2b-venv/bin/pytest -q -p no:cacheprovider` → `3369 passed, 2 skipped in 161.50s`. 전체 실행 횟수: **1회**.
- 새 시험 10개(`tests/test_2f32_retest_findings.py`): 임시 폴더, 가짜 모델, 가짜 채널만 사용. 실제 모델·네트워크 호출 없음.
- 참고: 이 상자의 venv에는 `ohbuba`가 다른 작업 폴더에서 설치되어 있어, 시험은 `PYTHONPATH=src`로 이 가지의 코드를 쓰게 해서 돌렸습니다.

## 결정한 것

- A: `_log_decision`과 같은 기준(`last_outcome is not None and not last_card_id`)으로 자동 통과를 알아보고 감사 기록 문구만 "자동 통과(승인 모드 규칙): ..."로 바꿉니다. `last_outcome`이 없는 승인자(시험 대역 등)는 기존대로 "사용자가 승인함"입니다. 판정, `approvals/log.jsonl`, 이미 쌓인 기록은 건드리지 않았습니다.
- B: 첫 호출 거부(`tool_uses_this_turn == 0`)에만 예외를 두었습니다. 예외 기준은 **이번 요청 글**에서 `extract_deliverables`로 뽑힌 항목이 기존 상수 `MIN_SEEDED`(3) 이상일 때입니다. 세션의 `requirements_count`를 쓰지 않은 이유: 앞 요청에서 요구사항이 남은 세션에서 "안녕" 같은 요청의 첫 `plan_set`까지 열릴 수 있기 때문입니다. 모델이 `plan_set`에 넘긴 `requirements`도 쓰지 않았습니다. 모델이 적은 값이라 "안녕"에서도 3개를 적어 차단을 피할 수 있기 때문입니다(이를 확인하는 시험을 넣었습니다). 3회 미만 단순 요청 거부(2F-24)는 그대로입니다.
- C: 오류 문구와 설명이 이미 새 파일 형식을 분명히 안내하므로 `files_edit.py`와 `files_edit.md`를 바꾸지 않았습니다. 예산 여유가 4자뿐이라 설명을 늘리기도 어렵습니다. 참고: 없는 파일 확인은 작업 복사본 준비 뒤에 합니다. 작업 복사본은 원래 저장소 파일을 담고 있어, 준비 전에 원래 경로만 보면 작업 복사본에만 있는 파일을 "없음"으로 잘못 볼 수 있으므로 순서를 바꾸지 않았습니다.

## 측정

- 도구 정의 크기: 26,866자, 상한 `DEFINITIONS_MAX_CHARS = 26_870` 그대로(변경 없음).
- 개인 정보 점검: 코드·시험·커밋·보고서·PR에 실명, 이메일, 실제 홈 경로, 키, 토큰을 넣지 않았습니다.

## 변경 파일 목록

- `src/ohbuba/safety/gate.py` (A)
- `src/ohbuba/tools/plan_set.py` (B)
- `tests/test_2f32_retest_findings.py` (새 시험)
- `reports/2f32/report.md`

금지 파일(`workbench*`, `tools/doc_read.py`, `kernel/limitreview.py`, `kernel/loop.py`, `gateway/web/server.py`, `gateway/web/run.py`, `config_schema.py`)은 건드리지 않았습니다.

## 충돌과 한계

- 요청 A의 원래 글은 남아 있지 않아, B의 예외는 "제출물 추출(2F-20)로 3개 이상 뽑히는 요청"에만 적용됩니다. 산출물이 여럿이어도 `extract_deliverables`가 뽑지 못하는 형태(예: "…를 제출하고"처럼 '제출'로 끝나지 않는 문장)는 지금처럼 첫 `plan_set`이 거부됩니다. 그 경우에도 다른 도구를 한 번 쓴 뒤에는 저장됩니다.
- 열린 PR #125(`feat/workbench-2`)는 `safety/`를 건드리지 않습니다. 카드 감소 A2(Rev 2.51)는 이 작업이 병합된 뒤 시작해야 합니다.
- GitHub Actions CI 결과는 푸시 직후라 확인하지 않았습니다.

## 다음 단계

여기서 멈춥니다. 다음 단계는 사용자가 "다음"이라고 해야 시작합니다.
