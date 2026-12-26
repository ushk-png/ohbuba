# 하네스 묶음 3 1단계 보고 (기록 점검 J, 버튼·집계 K, F·G 확인 L, 분기 측정 N)

## 한 줄 결론

버튼·집계 화면·사례 저장을 만들었습니다. 맥의 사용 기록은 집계 대상 실행이 **0건**이라 상수를 바꾸지 않았고, F·G 실모델 확인은 사용자의 "실행해"로 맥에서 2번 불러 **모두 통과**했습니다(환산 $0.0096).

## 통과 기준

| 기준 | 결과 |
|---|---|
| J 집계 함수: 맞는 예시와 틀린 예시 | 통과 |
| J 사용 기록 집계와 상수 조정 | 맥에서 집계함: 집계 대상 실행 0건(20건 미만). 상수 변경 없음 |
| K 카드 버튼, 알림 번호마다 한 건, 마지막 선택이 덮어씀, [무관함]은 사례 아님 | 통과 |
| K 불일치 카드에는 [실제 문제였음]만 | 통과 |
| K 사례 필드: 정해진 것만 저장, 그 밖은 거부 | 통과 |
| K 표시: 토큰·Origin·CSRF 없거나 다른 기기면 거부 | 통과 |
| K 스위치: 다른 기기의 변경 거부, 텔레그램에서 쓰는 `/설정`으로 못 바꿈 | 통과 |
| K 모델의 사례 파일 읽기·쓰기(파일 도구, 셸) 차단(승인해도 거부) | 통과 |
| 스위치를 모두 끈 상태에서 기존 흐름 그대로 | 통과 |
| $0.15 합계 상한(가짜 비용) | 통과(1-2차 시험 `test_cost_cap_stops_both_features`) |
| L 실모델 확인 | 통과: 호출 2번 모두 ok, F 출력이 고정 메뉴, 결과가 "참고, 사용자 요청 아님"으로 표시, 사용자 요청으로 세지 않음, G 출력 형식 맞음, 환산 $0.0096(상한 $0.15), finish()·응답 출력·로그 오류 없음 |
| N 분기 필요성 측정 | 함수는 통과, 맥 집계는 0번(기록 없음) |
| 화면 모양 | 눈으로 확인하지 못함(브라우저 없음). JS 문법 검사만 함 |

## 시험 결과

- 기준선(main `62c7c7a`, 코드 변경 전) 전체 `pytest -q` 1번: 6309 통과, 18 실패, 4 건너뜀, 6 예상 실패(12분).
- 변경 뒤 전체 1번: 6353 통과, 22 실패, 4 건너뜀, 6 예상 실패(13분).
- 실패 ID 비교: 18개는 기준선과 같습니다. 새 4개는 화면 미리보기 파일이 낡았다는 시험(`test_preview_file_is_current…` 3개와 `test_memnote_detail_align`)이었습니다. 미리보기 파일 4개를 다시 만든 뒤 그 시험 파일들과 새 시험만 돌려 110개 통과했습니다. 전체는 다시 돌리지 않았으므로 CI에서 확인합니다. 남은 신규 실패는 없습니다.
- 건너뜀 4, 예상 실패 6은 전후가 같습니다.
- 새 시험 `tests/test_harness_c3.py` 48개 통과. 새 판정 코드를 일부러 5가지로 틀리게 바꿔 확인했습니다. 4가지는 바로 적발됐고, 1가지(분기 측정의 출처 초기화)는 놓쳐서 예시를 더한 뒤 적발됐습니다. 모두 되돌렸습니다.
- `ruff check src scripts tests/test_harness_c3.py`: 통과.
- 실행 환경: 패키지를 설치하지 않고 컨테이너에 있던 `httpx`, `httpcore`를 `PYTHONPATH`로 빌려 돌렸습니다. `pytest-xdist`가 없어 한 프로세스로 돌렸습니다.
- 수동 전체 실행(workflow_dispatch) 0번. 실제 모델 호출은 클라우드 작업에서 0번, 맥에서 2번(F 1, G 1, 사용자 승인, 환산 $0.0096).

기준선의 기존 실패 18개(이 컨테이너의 환경 문제로 보임):

- `tests/test_beginner_checks.py`: `test_a1_lint_still_catches_file_made_in_the_same_run`, `test_a1_new_conversation_is_not_checked_against_pr…]`, `test_a2_lint_only_finding_is_a_note_and_answer_is_delivered`, `test_a2_syntax_error_is_still_a_failure_with_plain_message`, `test_a3_no_card_after_model_already_ran_passing_tests`, `test_a3_subproject_with_own_tests_gets_command_for_that_folder`, `test_a4_model_ran_tests_one_line_says_confirmed`, `test_a4_no_tests_run_one_line_says_not_confirmed`, `test_ran_program_directly_is_not_reported_as_unrun`
- `tests/test_real_home_guard.py`: `test_the_demo_script_stops_without_a_temporary_home`
- `tests/test_real_test_findings.py`: `test_chat_after_a_code_task_is_not_replaced_by_check_summary`, `test_code_answer_keeps_the_models_own_explanation`
- `tests/test_rev14_test_detect.py`: `test_card_once_then_tests_run_and_pass`, `test_decline_is_not_a_failure_and_never_asks_again`, `test_no_tests_found_adds_the_note_once_without_failing`, `test_user_specified_tests_win_and_skip_the_card`
- `tests/test_step4.py`: `test_forbidden_path_fails_and_allowed_path_passes`
- `tests/test_telegram_unlocks.py`: `test_files_that_must_not_be_sent_get_no_card[big.p…]`

## 결정한 것

### 화면과 버튼

- 웹에는 "알림 카드"가 없었습니다. 알림마다 작은 카드를 새로 띄우고 버튼 두 개를 둡니다. 누르지 않아도 됩니다.
- 카드가 뜨는 알림: 같은 호출, 같은 오류, 계획 항목 정체, 압축 품질 의심, 중간 점검(F), 답 검증(G). **진척 부진은 원래 모델에게만 가는 알림이라 카드를 두지 않았습니다.** 그래서 진척 부진은 오탐·실제 문제 수가 쌓이지 않습니다.
- 완료 근거 "불일치"는 실행이 끝날 때 카드 하나([실제 문제였음])를 띄웁니다. 짧은 작업에도 띄우고, 같은 근거 글에는 한 번만, 알림을 끄면 띄우지 않습니다. 그래서 불일치의 "실제 문제" 수가 "발동" 수보다 클 수 있습니다.
- 버튼은 이 컴퓨터의 화면에서만 됩니다. 사례 파일이 이 컴퓨터에 있어서입니다. 폰에서 누르면 "이 컴퓨터에서 눌러 주세요"가 나옵니다.
- 텔레그램과 예약 실행에는 카드를 보내지 않습니다.
- 서버를 다시 켜면 화면의 카드는 사라집니다. 누른 기록은 남습니다.
- 집계와 끄기: 설정 > 승인과 예산 > 승인과 안전의 "알림 집계와 끄기". 스위치는 기존 설정 저장 길이라 바꿀 때 확인이 한 번 뜹니다. F·G는 켜기 스위치이며 기본 꺼짐 그대로입니다.
- 사용자가 해야 할 일: 늘지 않습니다. 버튼은 선택입니다.

### 저장 형식 (병합 전에 확인해 주세요)

- 사례 파일: `~/.ohbuba/safety/cases.jsonl`. `safety/`는 원래 모델이 읽지도 쓰지도 못하는 폴더입니다.
- 필드 이름은 정해 주신 항목을 영어로 옮겼습니다.

| 지시서 | 파일의 이름 |
|---|---|
| 번호, 날짜, 실행 번호, 알림 번호 | `number`, `date`, `run_id`, `notice_id` |
| 신호 유형 | `signal` |
| 모델 호출 수, 누적 비용, 시간 한도 대비 경과 비율, 반복 횟수 | `model_calls`, `cost_usd`, `time_ratio`, `repeats` |
| 완료·전체 요구사항 수 | `requirements_done`, `requirements_total` |
| 입력 크기 구간 | `input_band` |
| 압축 직전·직후 반복·막힘 수 | `compaction`(`before_repeats`, `before_blocked`, `after_repeats`, `after_blocked`) |
| 계획 유무 | `has_plan` |
| 사용자 표시 | `mark`(`real`) |

- "반복 횟수"는 같은 호출·같은 오류 알림에만 값이 있고, "압축 수"는 그 실행에서 압축을 비교한 적이 있을 때만 있습니다. 없으면 `null`입니다.
- 숫자는 버튼을 누를 때가 아니라 **알림이 뜬 때**의 값입니다.
- 무관함으로 바꾸면 그 사례 줄을 지웁니다. "한 줄 추가"와 "마지막 선택이 덮어씀"을 함께 지키려고 파일을 통째로 다시 씁니다.
- 대화 기록 DB에 `notice_marks` 표를 더했고, 실행 요약에 근거 대조 수(`evidence`)를 더 남깁니다. 1-1차는 대조 결과를 저장하지 않아, 불일치·확인 불가 비율은 이 PR 뒤의 기록부터 나옵니다.

## 측정

맥에서 `scripts/harness_usage_stats.py`를 돌렸습니다(읽기 전용, 모델 호출 0, 개인 정보 출력 없음).

- 집계 대상 실행 0건, 모델 호출 0번 → 기록 부족, 상수 변경 없음. 알림 8종 모두 발동 0, "끌까요" 후보 없음.
- 입력 20만 토큰 이상 호출 비용 비중, 짧은 작업 비율, 실패 유형 태그, 근거 불일치 비율: 기록 없음.
- 압축 직전·직후 비교 0번, 결정 직전 지점 0번(출처 3개 이상 0번).
- 왜 0건인지: 이 집계가 읽는 실행 요약은 이 묶음(1-1차 이후)의 기록부터 남는 것으로 보이며, 맥의 어부바에 아직 쌓이지 않았습니다. 이 점은 원인을 따로 확인하지 않았습니다(추정).

F·G 실모델 확인(`scripts/checkpoint_live_check.py --run`, 모델 grok-4.7 low, HOME은 그대로, 데이터·로그는 임시 폴더):

| 항목 | 결과 |
|---|---|
| 감독 호출 | 2번, 둘 다 ok |
| F 메뉴 | 재계획 (고정 메뉴 안) |
| F 결과 표시 | 참고, 사용자 요청 아님 |
| 사용자 요청으로 세지 않음 | 예 |
| G 지적 수 / 형식 | 2개 / 정해진 형식 |
| 환산 비용 | $0.0096 (상한 $0.15, 청구액 아님) |
| finish()·응답 출력 / 로그 오류 | 오류 없음 / 없음 |

표본은 F·G 각 1번뿐이라, 출력 품질이 아니라 형식·표시·비용 경로가 동작하는지만 본 것입니다. 설정은 바꾸지 않아 F·G는 꺼진 채입니다.

사용자의 컴퓨터에서 아래 한 줄이면 J와 N의 숫자가 나옵니다. 읽기 전용이고 모델을 부르지 않으며 숫자만 출력합니다. 병합 전에도 저장소 폴더에서 됩니다.

```
git fetch origin feat/harness-c3 && git show origin/feat/harness-c3:scripts/harness_usage_stats.py | python3 -
```

병합 뒤에는 `python scripts/harness_usage_stats.py`입니다.

## 충돌과 한계

- N은 공급자 내장 검색의 순서를 기록에서 알 수 없어 지점에 세지 않고 총 횟수만 적습니다. 셸 명령은 읽기 전용이어도 "행동"으로 셉니다. 그래서 실제보다 적거나 다르게 나올 수 있습니다.
- "출처 3개 이상"은 서로 다른 읽기 호출 인자가 3개 이상인 것으로 셉니다.
- F·G의 일하는 쪽은 지적 종류와 번호만 받습니다(1-2차 결정 그대로).
- 작업 중에 PR #269, #271이 main에 병합돼 이 브랜치에 합쳤습니다. 충돌은 없었고, 합친 뒤에는 관련 시험만 돌렸습니다(296 통과). 전체는 CI에서 확인합니다.
- 2단계 M(사례 재생)은 만들지 않았습니다.

## 다음 단계

1. (완료, 0건) 병합 뒤 기록이 20건 이상 쌓이면 집계를 다시 돌려 상수 조정을 따로 봅니다.
2. (완료, 통과) F와 G를 각각 따로 "켤까요" 여쭙습니다.
3. 병합 뒤 [실제 문제였음] 사례가 3건 이상 쌓이면 "사례 재생 시작"으로 2단계를 시작합니다.
