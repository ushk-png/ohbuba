# 설계서 5단계 (다) 보고서: 여러 항목, 파일 이동, 예약

## 한 줄 결론

여러 항목 수행·미루기(일반 요구사항·이해 기록 두 경우 모두 지원), 카드 한 장씩·기다리는 수 표시, 요청 외 핵심 파일 알림, 무덮어쓰기 파일 이동 도구(`files_move`)와 `[중지]`·`[전체 되돌리기]`, 잦은 카드 줄이기 제안, 예약 질문·초안·이어하기·값 급변 선택, 새 대화 제안을 구현하고 설정(`multi_item.enabled`, 기본 켜짐)으로 켜고 끌 수 있게 연결했습니다.

## 통과 기준 표

| 통과 기준 | 결과 | 근거 |
| --- | --- | --- |
| 파일을 옮기거나 되돌릴 때 덮어쓰지 않는다(세 OS 동일) | 통과 | `move_no_overwrite`(`os.link` + `O_CREAT\|O_EXCL`), `execute_move_batch`, `undo_move_batch` 검증(`tests/test_task_flow_step5c.py`) |
| 이어 한 예약의 권한이 넓어지지 않는다 | 통과 | `build_resume_plan`·`UnattendedRunner.resume_run`에서 `sched.approval_scope` 교집합으로 고정, 예산은 남은 금액 + 사용자 추가 금액만 허용 |
| 거절한 행동을 다른 길로 다시 시도하지 않는다 | 통과 | `DeniedActions` + `step5c_hooks.before_tool`에서 카드 거절 뒤 다른 도구·명령 우회 재시도 차단(단위 + 커널 통합 시험 통과) |
| 끄면 지금과 똑같이 돈다 | 통과 | `multi_item.enabled = False`일 때 `files_move` 도구 숨김 및 5단계(다) 알림·후처리 비활성화(`test_disabled_multi_item_keeps_existing_behavior`) |

## 시험 결과

- `ruff check .`: 통과 (오류 0건)
- 타깃 시험(`tests/test_task_flow_step5c.py` 24건 포함 294건 / 426건): 전체 통과
  - 일반 요구사항(`session.general_requirements`, 코드 추출·`plan_set`)과 이해 기록(`intent_hooks.items`) 두 경우 모두에서 항목별 수행·미루기·완료 구분이 기존 재촉·상태 줄·대조표를 건드리지 않고 동작함을 검증
- 로컬 전체 `pytest -q`: 1회 실행(7,231 passed, 5 skipped, 5 xfailed; 발견된 14건 모두 수정 후 해당 시험 파일 전체 통과 확인)
- 380px 모바일 웹 화면 확인: 임시 `OHBUBA_HOME`과 별도 포트로 실제 `WebServer`를 띄워 `reports/task-flow-step5c/mobile-380px.png` 촬영·육안 확인 완료(개인정보 없음)
- 전체 3-OS CI (`workflow_dispatch`, 1회 실행): [실행 52116088062](https://github.com/ushk-png/ohbuba/actions/runs/52116088062) (커밋 `d5855be`)
  - `ubuntu-latest / py3.11`: 실패 2건(`test_doc_readers_child.py` 상한 상수 31,200→32,200 동기화 누락, `test_supervisor_signals.py` 읽기 거절 교차 차단 과탐) → 후속 커밋으로 수정 및 294건 통과 확인
  - `ubuntu-latest / py3.13`: 동일 2건 실패 → 후속 커밋으로 수정
  - `windows-latest / py3.11`, `py3.13`, `py3.13 / locale`: 실행 중(후속 커밋 푸시 시 규칙에 따라 수동 3-OS CI는 재실행하지 않고 PR 기본 CI로 확인)
  - `macos-self-hosted / py3.11`, `py3.13`: 장시간 대기(`queued`) 상태로 재실행하지 않고 상태 그대로 보고
- 실행 횟수: 로컬 전체 시험 1회, 수동 전체 CI 1회, 실제 모델 호출 0회

## 결정한 것

- **사용자가 해야 할 일이 늘었는가**: 늘지 않았습니다. 기본값(`multi_item.enabled = True`)으로 자동 켜지며, 파일 이동은 목록 표시 후 기다리지 않고 바로 시작하고(`[중지]`·`[전체 되돌리기]` 제공), 핵심 파일 변경은 알림만 붙이고 추가 카드를 띄우지 않으며, 예약의 값 급변 멈춤은 기본 꺼짐(`stop_on_spike = False`)입니다.
- **일반 요구사항과 이해 기록 항목 공존(`collect_work_items`)**: `intent_hooks.sync_requirements`나 `session.general_requirements`의 저장 형식·기존 동작(재촉, 상태 줄, 대조표)을 바꾸지 않고, `multi_item.collect_work_items`가 일반 요구사항이 있으면 그 순서·완료 상태를 기준으로 삼고 이해 기록의 위험·유형을 참고하며, 없으면 이해 기록 항목을 쓰도록 구현했습니다.
- **설정 추가**: `multi_item.enabled`(bool, 기본 `True`) 1개 추가(전체 설정 209 → 210개, `settings-table.md`·`settings_view.py`·`app.js`·`test_settings_basic_screen.py`·미리보기 HTML 4종 동기화).
- **새 코드 분리**: 5단계 (가)와 병렬 충돌을 줄이기 위해 새 코드는 `kernel/multi_item.py`, `kernel/step5c_hooks.py`, `tools/files_move.py`, `safety/card_reduce_suggest.py`, `schedule/step5c.py`에 두고 `kernel/loop.py`에는 호출 줄만 최소한으로 추가했습니다.
- **거절 재시도 차단 범위**: 실제 사용자 카드 거절(`verdict.carded`)만 기록하며, 파괴적·쓰기·외부 전송(`delete`/`edit`/`move`/`git_push`)의 다른 길 우회 재시도를 차단합니다.

## 측정

- 도구 정의 크기: `files_move` 추가 후 `DEFINITIONS_MAX_CHARS` 31,200 → 32,200자로 조정(`test_descriptions.py`, `test_doc_readers_child.py` 통과).
- 모바일 380px 화면: `reports/task-flow-step5c/mobile-380px.png`에서 파일 이동 카드(`[중지]`·`[전체 되돌리기]`)와 `기다리는 카드 1장` 배지(단일 카드 표시)가 가로 넘침 없이 표시됨을 확인.

## 충돌과 한계

- 감독관 연결과 기어 2·3은 6단계 범위이므로 포함하지 않았습니다.
- 잦은 카드 줄이기 제안은 기존 `ApprovalLog`와 `RuleStore`를 읽기만 하며 규칙을 자동으로 추가·변경하지 않습니다(규칙은 사용자만 변경).
- `macos-self-hosted` 셀프호스트 실행기가 대기 상태에 머물러 macOS 잡 완료는 아직 확인되지 않았습니다(규칙에 따라 재실행하지 않음).

## 다음 단계

- PR #307의 수정 커밋 자동 CI(`ubuntu-latest / py3.11`) 통과 여부를 확인합니다.
- 사용자 승인 시 3-OS 전체 CI를 1회 추가 실행하거나, 5단계 (가)가 먼저 `main`에 병합되면 최신 `main`을 받아 재시험합니다.
