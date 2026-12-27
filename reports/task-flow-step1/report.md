# 작업 흐름 설계서 단계 1 보고: 작업 중 정정 반영

## 한 줄 결론

실행 중인 대화에 온 사용자 말을 기본으로 "지금 반영"(개수 제한 없음)으로 받아 다음 모델 호출 전에 붙이고, 남은 도구 호출 취소·도구 호출-결과 짝 유지·웹/Telegram 선택 UI·다중 채널 엄격 승인 규칙·설정 끄기(`queue.midrun_apply`)를 구현했으며, `ruff check .`와 전체 `pytest -q`(**6,978 passed, 5 skipped, 5 xfailed, 0 failed**)를 통과했습니다.

## 통과 기준 표

| 통과 기준 | 결과 | 확인 근거 |
| --- | --- | --- |
| 1. 정정 뒤 옛 지시로 새 파일을 쓰지 않는다 (이미 썼다면 답에 알린다) | 통과 | `tests/test_midrun_apply.py::test_correction_during_model_call_cancels_old_write_and_keeps_pairs`, `test_correction_after_first_tool_cancels_remaining_and_reports_already_changed` |
| 2. 도구 호출과 결과의 짝이 깨지지 않는다 | 통과 | `_assert_tool_pairs_valid()`로 모델 호출 중 취소·첫 도구 뒤 취소·승인 카드 뒤 취소 모두 짝 일치 확인 |
| 3. 다섯 개를 이어 보내도 모두 반영된다 | 통과 | `test_five_consecutive_midrun_messages_all_applied_regardless_of_max_waiting` (`queue.max_waiting=2` 설정에서도 `#1`~`#5` 전원 반영) |

## 시험 결과

- **정적 검사**: `/workspace/ohbuba-2b-venv/bin/ruff check .` → `All checks passed!`
- **신규 시험**: `tests/test_midrun_apply.py` 16개 전원 통과 (실모델 호출 0, 실네트워크 0, 가짜 모델·가짜 채널·임시 HOME)
  - 모델 호출 중 도착 / 첫 도구 뒤 도착(이미 실행한 변경 목록 포함) / 5개 연속 정정 / 마지막 답 직전 도착(답 보류 후 `exit.py:finish()` 1회 송신)
  - 이미 나간 읽기 결과에 `[새 말 이전에 읽은 것` 표시만 추가(축소 안 함)
  - 승인 카드가 떠 있을 때 도착(카드 유지, 허용한 호출 실행, 남은 호출 취소)
  - `[중지]` 시 `midrun` + `끝나고` 대기열 합산 취소 알림
  - 한도·오류·일시 정지 종료 시 전달하지 못한 말을 `max_waiting`과 상관없이 다음 작업 맨 앞으로 이동·알림
  - `_compact_request`가 `MIDRUN_HEAD`에서 턴을 자르지 않음 / `compact.required_items`가 원문 포함(번호 제외)
  - 대상 제외(`/` 명령, 다른 대화, 예약 실행 중, `queue.midrun_apply: false`)
  - 말이 없을 때 `ModelRequest.messages`·`tools`가 설정 켬/끔 사이에 완전히 동일(캐시 앞부분 불변)
  - Telegram 기본 "지금 반영" 및 `/끝나고 <할 말>`
  - WebAdapter `when="now" | "after"` 및 `"midrun"` 표시
  - 첨부: `midrun_prepare` 연결 시 함께 반영, 미연결 시 "끝나고" 대기열로 이동·알림
  - 다중 채널 혼합 시 더 엄격한 규칙 합집합 적용(단조 증가, 로컬 말이 다시 와도 완화 안 됨)
  - 붙여넣기 외부 요약 본문이 `session.user_texts`에 들어가지 않음
- **전체 시험 (최종 수정 후 재실행)**:
  - `SHELL=/bin/bash PYTHONPATH=src /workspace/ohbuba-2b-venv/bin/pytest -q`
  - 결과: **6,978 passed, 5 skipped, 5 xfailed in 527.78s (0:08:47)** (종료 코드 0)
  - 건너뛴 5건(환경 미지원): macOS 키체인 확인(1), `rhwp-python` 미설치(2), `sqlite3` 명령 없음(1), Windows PowerShell 인코딩(1)
  - 1차 전체 실행에서 잡힌 9건 실패 모두 원인 수정 완료:
    1. `src/ohbuba/safety/gate.py:_is_remote_web()`가 `_remote_web_fn`만 보고 `_remote_fn` 직접 오버라이드를 놓치던 문제 → 논리 OR로 수정(`test_mode_shift.py` 2건 통과)
    2. `src/ohbuba/gateway/hub.py:begin_task()`가 시험용 더미 `object()`를 받을 때 `AttributeError` → `hasattr(task, "channel")` 확인 추가(`test_conversation_task_state.py` 1건 통과)
    3. 새 설정 키 `queue.midrun_apply` 추가에 따라 기존 관례(커밋 `497226d`)대로 `reports/settings-inventory/settings-table.md` 206번 행 및 `tests/test_settings_basic_screen.py` 개수(`205 → 206`, `194 → 195`) 갱신
    4. `static/app.css`·`static/index.html` 변경에 따라 4개 미리보기 생성 스크립트(`scripts/make_*_preview.py`) 재실행으로 `preview.html` 동기화
- **CI 여섯 조합(ubuntu·macOS·Windows × Python 3.11·3.13, Windows UTF-8 끔 포함)**:
  - 로컬은 Linux + Python 3.13.5만 확인 가능하므로 나머지 5개 조합은 **못 돌림**(GitHub Actions CI 실행 필요).
  - 변경 코드는 모두 Python 3.11+ 표준 라이브러리와 `pathlib`만 사용하고, 외부 셸 유틸리티(`grep`·`sed`·`awk`·`find`) 호출 없음, 파일 입출력은 `encoding="utf-8"` 명시.

## 웹 화면 확인 (폰 폭 380px)

별도 임시 `OHBUBA_HOME`과 임시 포트(`port=0`)로 로컬 웹 서버를 띄우고 Headless Chrome(380×700 뷰포트)에서 작업 중 + 입력창에 글이 있는 상태를 렌더링해 캡처했습니다. 측정값: `scrollWidth=380`, `clientWidth=380`(가로 넘침 없음), `midrunHidden=false`, `sendHidden=false`, `stopHidden=false`, 보내기·멈추기 버튼 모두 44×44px로 나란히 표시. 확인 후 임시 서버 프로세스는 종료하고 임시 폴더를 삭제했습니다.

![폰 폭 380px 작업 중 정정 UI](web-380px-midrun.png)

## 결정한 것

1. **설계서와 다르게 한 점 (지시서 지정)**
   - **5번(이미 나간 읽기)**: 말이 온 뒤에 도착한 읽기 결과에 `[새 말 이전에 읽은 것: 위 결과는 작업 중 새 말이 오기 전에 시작한 읽기입니다.]` 표시만 추가하고, 1단계에서는 정정인지 추가인지 가릴 수 없어 **한 줄로 줄이지 않았습니다**. (2단계에서 다시 정함)
   - **6번(승인 카드가 떠 있을 때)**: 카드는 그대로 두고 말은 쌓습니다. 사용자가 카드를 허용하면 그 호출은 실행하고 남은 호출은 취소합니다. **"필요 없어진 카드 닫기"**는 이해 기록이 필요하므로 2단계로 미뤘습니다.
   - **`queue.max_waiting` 기본값 차이**: 현재 코드 기본값은 **5**(`src/ohbuba/config_schema.py`), 설계서 Rev 3에는 **3**으로 적혀 있습니다. 지시서대로 설정값은 바꾸지 않았고(`queue.max_waiting`은 "끝나고"에만 적용), 차이만 보고합니다.
2. **CLI 확인 결과**: `src/ohbuba/cli.py`는 `gateway.run_pending()`을 메인 스레드에서 동기 실행하고, `CliApprover`가 승인 시 동일 `stdin`을 블로킹으로 읽습니다(`blocking_approval=True`). 실행 중 사용자 말을 따로 받을 수 없어 **CLI 코드는 바꾸지 않았습니다**.
3. **첨부 처리**: `src/ohbuba/attachments/intake.py:Intake.prepare(task)`를 그대로 재사용할 수 있어 `gateway.midrun_prepare = intake.prepare`로 연결했습니다. `midrun_prepare`가 연결되지 않은 환경에서 첨부가 있는 말이 오면 "끝나고" 대기열로 두고 안내합니다.
4. **다중 채널 혼합 승인 규칙**: `Gateway`는 채널 이름으로 분기하지 않고(`test_gateway_code_never_branches_on_channel_names`) 선언된 `_remote`·`_own_only` 속성으로 판정합니다. 한 작업에 여러 채널의 말이 섞이면 `mixed_remote`, `mixed_remote_web`, `mixed_telegram` 플래그를 **단조 증가(OR)**로 누적해 `SafetyGate`의 `_mode()`, `_is_remote()`, `_is_remote_web()`, `_channel_kind()`와 `Gateway._auto_allowed()`, `_remote_high()`가 항상 더 엄격한 규칙 합집합을 따릅니다. `mixed_channels`에 포함된 채널에는 승인 카드도 함께 보냅니다. 외부 붙여넣기 요약 본문은 `session.user_texts`와 `session.midrun_texts`에서 제외합니다.
5. **`Gateway.midrun_wired` 분리**: 커널이 연결되지 않은 독립 `Gateway` 단위 테스트(`test_gateway.py`)가 기존 대기열 계약을 유지하도록 `web/run.py`에서 커널 연결 시 `gateway.midrun_wired = True`로 켭니다.
6. **출구 단일 경로 유지**: `src/ohbuba/kernel/exit.py`는 건드리지 않았으며, 최종 답 송신은 `finish()` 한 곳뿐입니다.
7. **`tests/test_input_buttons.py` 보존**: 기존 테스트의 `JS.count('$("btn-send")') == 2`와 `showStop(running)` 빈 입력 동작을 약화 없이 그대로 통과시켰습니다.

## 측정

- `ruff check .`: 오류 0건
- `tests/test_midrun_apply.py`: 16개 통과 (0.44s)
- 전체 `pytest -q`: 6,978 passed, 5 skipped, 5 xfailed (527.78s / 8분 47초, 상한 25분 이내)
- 웹 380px 캡처: 가로 넘침 0px (`scrollWidth=380 / clientWidth=380`), 보내기 44×44px, 멈추기 44×44px

## 충돌과 한계

- **설계서 0단계(PR #297, `feat/task-flow-step0`, 현재 OPEN)와 겹친 파일 (4개)**:
  - `src/ohbuba/gateway/conv_state.py`
  - `src/ohbuba/gateway/hub.py`
  - `src/ohbuba/kernel/loop.py`
  - `src/ohbuba/safety/gate.py`
  - 설계서 파일(`OhBuba-workflow-design-Rev3.md`)과 `CLAUDE.md`는 이 PR에 넣지 않았습니다. 0단계가 먼저 병합되면 최신 `main`을 받아 충돌을 해소하고 시험을 다시 돌려야 합니다.
- **사용자가 해야 할 일이 늘었는지**: 늘지 않았습니다. 기본 동작이 "지금 반영"이고 별도 설정 없이 바로 작동하며, 기존 동작으로 돌아가고 싶을 때만 `queue.midrun_apply: false`로 끌 수 있습니다. 미루고 싶을 때만 웹의 "끝나고" 버튼 또는 Telegram `/끝나고 <할 말>`을 누르면 됩니다.
- **승인 동작 완화 여부**: 느슨해지는 곳은 발견하지 못했습니다(모든 혼합 조합에서 제한 플래그를 OR로 합산).
- **한계**:
  - 묶음 승인 카드(`_batch_verdicts`)가 여러 호출을 한 번에 승인받는 경우, 첫 호출 실행 뒤 새 말을 확인해 남은 호출을 취소합니다. 첫 번째가 아니라 두 번째 이후 호출에만 카드가 걸려 있었고 첫 번째 읽기 도중 말이 오면 두 번째 호출도 실행하지 않고 취소합니다(더 안전한 쪽).
  - 정정으로 필요 없어진 승인 카드 자동 닫기(6번)와 이미 나간 읽기 결과 1줄 축소(5번)는 2단계 과제입니다.
  - CLI는 동기 `stdin` 구조 때문에 실행 중 입력을 받지 않습니다.
  - 실모델·실제 Telegram·macOS/Windows CI 조합은 이 환경에서 돌리지 못했습니다.

## 다음 단계

1. Draft PR 검토 및 0단계(PR #297) 병합 순서 결정
2. 0단계가 먼저 병합되면 최신 `main` 반영 후 시험 재실행
3. 사용자 확인 후 **설계서 2단계("이해 기록")** 착수 여부 결정 (여기서 5·6번 보류 항목도 함께 검토)
