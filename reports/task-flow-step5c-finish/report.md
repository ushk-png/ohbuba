# 설계서 5단계 (다) 마무리 보고서: 부르는 곳이 없던 기능 연결

## 한 줄 결론

승인이 필요한 일 뒤로 미루기, 멈춘 예약·한도로 멈춘 항목 이어하기, 먼저 할 것·새 대화 제안, 카드 줄이기 제안이 이제 커널·예약 실행기·웹에서 실제로 불립니다. 설정 화면에는 "일반 > 작업 방식" 묶음을 만들었습니다.

## 통과 기준 표

| 통과 기준 | 결과 | 근거(`tests/test_task_flow_step5c_finish.py`) |
| --- | --- | --- |
| 조회를 넣어도 승인 결과, 카드 수, 학습 횟수, 감사 기록이 전과 같다 | 통과 | `test_query_changes_nothing_and_predicts_only_real_cards`, `test_audit_and_cards_match_with_the_feature_off` |
| 이어 한 예약의 권한과 예산이 넓어지지 않는다 | 통과 | `test_resume_runs_through_the_queue_with_remaining_budget_and_same_scope`, `test_resume_never_grows_budget_past_caps` |
| 같은 예약을 두 번 겹쳐 잇지 않는다 | 통과 | `test_resume_is_refused`(실행 중·대기 중 포함), `test_stopped_run_picks_only_the_latest_started_run` |
| 거절한 행동은 이어하기 뒤에도 다시 시도하지 않는다 | 통과 | `test_continue_reads_saved_items_and_does_not_retry_the_denied_action`, `test_denied_action_of_a_stopped_schedule_is_not_retried` |
| `multi_item.enabled`를 끄면 지금과 똑같이 돈다 | 통과 | `test_audit_and_cards_match_with_the_feature_off`, `test_no_suggestion_when_off`, `test_nothing_is_saved_or_offered_when_off`, `test_resume_is_off_with_multi_item` |

## 연결한 것

| 기능 | 제품에서 불리는 곳 |
| --- | --- |
| 뒤로 미루기 | `kernel/loop.py`의 도구 실행 앞 → `step5c_hooks.defer` → `gate.would_card`(조회만) |
| 먼저 할 것(6개 이상)·새 대화 제안 | 항목을 알게 된 때 `step5c_hooks.announce`(기다리지 않음) |
| 카드 줄이기 제안 | 실행 끝, 대화당 한 번 |
| 한도로 멈춘 항목 이어하기 | 기존 `/계속`, 웹 [이어 가기] |
| 멈춘 예약 이어하기 | `/예약 이어하기 <ID> [새로] [추가=금액]`, 예약 기록 화면 단추 |
| 작업 방식 묶음 | 설정 > 일반: `methods.enabled`, `gear.enabled`, `signals.enabled`, `multi_item.enabled` |

## 화면 (380px, 가짜 모델, 임시 `OHBUBA_HOME`)

| 먼저 할 것 제안 | 예약 이어하기 | 작업 방식 1 | 작업 방식 2 |
| --- | --- | --- | --- |
| ![](many-items-380.png) | ![](schedule-resume-380.png) | ![](settings-workstyle-380.png) | ![](settings-workstyle-2-380.png) |

## 시험 결과

- `ruff check .`: 통과
- `node --check src/ohbuba/gateway/web/static/app.js`: 통과
- 로컬 전체 `pytest -q -n auto`: 3회. 1회차 5건 실패(미리보기 HTML 3종이 오래됨, 설정 분류 시험 1건, 조사표의 분류 칸을 잘못 고친 것 1건) → 고친 뒤 2회차 7404 passed → 바로 적용을 더한 뒤 3회차 7413 passed, 3 skipped, 5 xfailed
- 웹에서 저장한 뒤 재시작 없이 커널 동작이 바뀌는 시험: `tests/test_workstyle_live_apply.py`(9개). 등록을 빼면 8개가 실패함을 확인하고 되돌림
- 새 판정 코드 변형 확인 5개: 모두 시험이 적발(카드 조회의 방식 확인은 처음에 살아남아 시험을 추가함). 모두 원래대로 되돌림
- 전체 CI(workflow_dispatch) 1회차: [실행 52184562767](https://github.com/ushk-png/ohbuba/actions/runs/52184562767)(`047529e`). 7개 중 5개 통과, `ubuntu / py3.13`과 `windows / py3.11`은 `test_conv_intake.py` 1건씩 실패. 시험 도우미 `drop()`이 파일 개수로 이름을 정해 두 스레드가 같은 임시 파일을 쓰던 경합(이번 기능과 무관)이며, 같은 상황을 재현한 뒤 첨부를 스레드 시작 전에 만들도록 고침(`0c4f185`)
- 전체 CI 2회차(재시작 없이 적용을 더한 뒤, 사용자 요청): [실행 52187781206](https://github.com/ushk-png/ohbuba/actions/runs/52187781206)(`5eb7e75`)
  - 통과: `ubuntu` py3.11·3.13, `windows` py3.11·3.13·3.13 locale
  - **못 끝남:** `macos-self-hosted / py3.13`이 30분 넘게 멈춤(pytest 프로세스 CPU 0%, 전부터 있던 현상. 프로세스는 죽이지 않음), `macos-self-hosted / py3.11`은 그 뒤에서 대기. 같은 코드의 macOS 결과는 로컬 전체 시험(7413 passed)뿐이고, 1회차(`047529e`)에서는 macOS 두 작업 모두 통과
- 실행 횟수: 로컬 전체 시험 2회, 수동 전체 CI 2회, 실제 모델 호출 0회

## 결정한 것

- **사용자가 해야 할 일이 늘었는가:** 늘지 않았습니다. 카드는 뒤로 밀릴 뿐 수가 늘지 않고, 제안 줄은 답을 기다리지 않습니다. 이어하기는 누르고 싶을 때만 씁니다. 네 스위치는 한곳에서 찾게 됐습니다.
- **카드 조회는 확실한 것만 봅니다.** 실제 검토를 해 봐야 아는 카드(외부 글 문장, 유출 판정, 푸시 사전 검사)는 미루지 않고 전처럼 그 자리에서 뜹니다. 조회가 실패해도 미루지 않습니다.
- **미루기는 횟수에 상한이 있습니다**(항목 수 - 1). 사용자가 순서를 말했으면 미루지 않습니다. 미룬 일을 모델이 다시 하지 않으면 답 끝에 "실행되지 않았습니다"라고 적습니다.
- **거절 기록은 기존 `events` 표의 행(`denied_action`)으로 남깁니다.** 새 표나 새 형식은 없습니다. 예약 실행 기록에는 `denied_actions`와 `resume_of`, `resume_data_mode`, `resume_extra_usd` 키가 더해집니다.
- **이어하기 대상**은 가장 최근에 시작한 실행이 한도·승인·일시 정지로 멈춘 경우뿐입니다. "중단됨"(프로세스가 꺼짐)은 어디까지 했는지 알 수 없어 잇지 않습니다.
- **예산:** 남은 금액을 알 수 없으면 0으로 봅니다. 추가 금액은 이 컴퓨터에서만 받고, 예약별·전체 상한은 그대로 적용합니다. 모델의 도구로는 부를 수 없습니다.
- **재시작 없이 적용:** `methods`, `gear`, `signals`, `multi_item`, `ask_rules`, `type_check`, `read_write_check`의 `.enabled`를 `live_appliers`에 등록했습니다. 도구 목록이나 지시문에 영향이 있는 것(`methods`, `gear`, `multi_item`, `ask_rules`)은 새 대화부터이고 지금 대화는 그대로입니다. `signals`, `type_check`, `read_write_check`와 예약 이어하기는 바로 적용됩니다. `Scheduler.resume_enabled`는 시작 때 읽어 두지 않고 부를 때마다 읽습니다. 화면 설명도 이 시점에 맞췄습니다. 재시작할 일이 없어져 사용자가 할 일은 줄었습니다.
- **설정 키와 기본값은 그대로**이고 새 스위치는 없습니다.
- **기존 시험 기대값을 두 곳 바꿨습니다**(요청하신 화면 변경 때문). `test_settings_basic_screen.py`는 "고급 설정"에서 이 네 개만 빠지는지 확인합니다. `test_review_a_ui.py`의 "일반 분류는 짧게" 확인은 작업 방식 네 개를 뺀 나머지에 같은 상한을 적용합니다.
- **설계서** "구현 순서" 절에 미룬 두 가지를 "8단계 뒤"로 적었습니다.

## 측정

- `kernel/loop.py` 변경: 호출 줄 위주 14줄 추가·2줄 삭제
- 비용·시간의 실모델 측정: 안 함

## 충돌과 한계

- **이전 (다) 보고서와 다른 점:** 카드 줄이기 제안은 승인 기록을 읽는 함수 이름이 틀려 제품에서는 한 번도 뜨지 않았습니다. "답마다 반복된다"는 설명은 맞지 않았고, 이번에 읽기를 고치고 대화당 한 번으로 했습니다.
- 한도로 멈춘 항목은 항목별 완료 여부를 다 알 수 없어, 확인되지 않은 것은 남은 항목으로 셉니다.
- 원격 웹 채팅(휴대폰)은 기존 `/예약 수정·삭제·재개`에서 이 컴퓨터로 취급됩니다(이번 변경 전부터). 이어하기에서만 원격으로 구분하며, 나머지는 고치지 않았습니다.
- 시간 한도로 멈췄을 때의 기존 안내는 `/재개`를 권하지만 그 경우에는 동작하지 않습니다(기존 동작, 고치지 않음). 저장된 항목이 있으면 `/계속`으로 이어집니다.
- 실제 모델이 미루기 안내를 얼마나 잘 따르는지는 확인하지 못했습니다(가짜 모델로만 시험).
- 지금 이 컴퓨터의 설정은 앞서 요청에 따라 `multi_item.enabled: false`입니다. 병합 뒤 새 코드로 한 번 켠 다음, 설정 > 일반 > 작업 방식에서 켜면 새 대화부터 적용됩니다.

## 다음 단계

사용자 확인 후 병합. 6단계(감독관 연결, 기어 2·3)는 시작하지 않았습니다.
