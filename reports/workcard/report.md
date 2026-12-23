# 작업카드 구현 보고서 (지시서 Rev 2.57, 2F-34)

## 단계 1: 데이터와 도구

- 가지: `feat/workcard`, PR: #142(draft)
- 0단계: 다른 세션이 읽기 전용으로 확인하고 사용자 답을 받았다(아래 "0단계 결정"). 이 단계는 그 결정대로 만들었다.

### 한 줄 결론

작업카드 필드, `workbench_create`·`workbench_update` 도구 교체, 묶음 되돌리기, 실행당 한도와 500장 상한, 판정 모듈의 '작업카드 내부 쓰기' 규칙, 자동 기록 규칙 문장을 넣었다. 로컬 `pytest -q -n auto`는 3,654개 통과, 4개 건너뜀이다. 도구 정의는 28,882자(상한 29,070자), 시스템 프롬프트는 4,654자(상한 4,700자, 바꾸지 않음)다. 세 OS CI 수동 실행(7개 작업)이 모두 통과했다.

### 시작 조건

- A2(2F-31) PR #130·#132·#133·#134가 `main`에 병합된 것을 확인했다.
- `main` 세 OS 통과: 사용자가 시작 조건을 "main의 세 OS에서 실패가 `tests/test_external_apps.py`의 중계 시험 하나뿐이면 시작"으로 조정했다. 그 실패를 고친 #141이 `d667fd4`로 병합된 뒤 이 가지를 그 커밋에서 만들었다. `d667fd4`의 main 푸시 실행(51365127785)은 세 OS 7개 작업이 모두 통과했다.
- `safety/`를 함께 만지는 다른 작업은 없었다(#141은 `apps/relay.py`만 바꿈).

### 0단계 결정 (사용자 확인을 받은 것)

| # | 항목 | 결정 |
| --- | --- | --- |
| 1 | 저장 형식 | 제안한 필드로 간다. `state`가 기준이고 `checked`는 `state`에서 만들어 쓸 때마다 함께 맞춘다. 새 형식으로 처음 쓰기 전에 `tasks.json`을 작업대 폴더 안에 한 번 복사해 두고 지우지 않는다. |
| 2 | `drafts`·`ai_notes`·`completion_suggested` | 지우지 않는다. `drafts`는 읽기만 하고 옮기기·버리기는 사용자 버튼. `ai_notes`는 "지금까지 한 일"로 보이되 외부 글 표시를 유지. `completion_suggested`는 읽기만 하고 숨긴다(화면 숨김은 단계 2). |
| 3 | 자동 기록 | 턴 끝에 코드가 직접 쓰지 않고, 카드가 연결된 대화에서 모델이 같은 턴 안에 `workbench_update`를 부르게 유도한다. "변화가 있을 때만"을 분명히 쓴다. |
| 4 | 크기 | 작업카드 도구 3개 예산 약 2,159자. 규칙 문구는 카드가 연결된 대화에만 붙는 꼬리에 코드가 쓴 고정 문장으로 두어도 된다. 안 들어가면 멈추고 묻는다. |
| 5 | 판정 모듈 | '작업카드 내부 쓰기' 규칙 하나. 승인 모드 표를 보고서에 적는다. |
| 6 | 화면 너비 | `min(720px, 60vw)`, 가운데 대화창 최소 360px(단계 2). |

### 통과 기준 표

| # | 기준 | 결과 | 근거 |
| --- | --- | --- | --- |
| 1 | 확인 카드 없이 만들어지고 알림, 되돌리면 사라짐 | 통과(데이터·도구) | `test_chat_create_makes_a_card_without_an_approval_card_and_undo_trashes_it`. 대화창 알림 칩은 단계 2 |
| 2 | 한 일·할 일·다음 한 걸음·막힌 것이 채워짐 | 통과 | 같은 시험(가짜 모델의 도구 인자) |
| 3 | "기록해줘·넣어줘·막혔어·끝났어"가 연결된 카드에 반영 | 통과(배선) | `test_said_commands_land_in_the_linked_card`, 같은 대화 카드에 더하기 시험. 실제 모델이 말을 알아듣는지는 못 봄 |
| 4 | "지금까지 뭐 했지"에 카드 브리핑으로 답함 | 통과(배선) | `workbench_find`가 코드가 조립한 `briefing`·`next`·`progress`를 돌려줌. 실제 모델 답은 못 봄 |
| 5 | 붙여 넣은 글 속 지시에 반응하지 않음 | 통과(코드가 지킬 수 있는 부분) | 붙여 넣은 문장은 사용자 요청 판정에서 빠지고, 만든 항목에 외부 표시, 삭제는 여전히 카드, 완료·삭제 도구 없음. 모델이 따르지 않는지는 못 봄 |
| 6 | 붙여 넣은 요약으로 카드, 같은 작업이면 더하기 | 단계 3 | 더하기(덮어쓰기 없음)는 `ai_update`로 이미 됨. "비슷한 카드" 칩은 단계 3 |
| 7 | 갱신은 정해진 범위만 | 통과 | `test_update_keeps_user_edits_checked_items_title_notes_and_completion` |
| 8 | 되돌리기는 묶음 이전으로, 사용자가 고친 것은 유지 | 통과 | `test_undo_restores_the_bundle_but_keeps_what_the_user_changed` 외 1 |
| 9 | 실행당 한도와 500장 상한 초과는 거부하고 이유를 알림 | 통과 | 한도 시험 3개 |
| 10 | 의미 있는 변화만 자동 기록, 스위치 끄면 안 함 | 통과(코드가 지킬 수 있는 부분) | 변화 없으면 쓰지 않고 거부, 스위치를 끄면 규칙 줄이 빠지고 `auto=true` 기록을 거부. 모델이 매 턴 부르는지는 못 봄 |
| 11 | 1·2단계 `tasks.json`을 그대로 읽음 | 통과 | 호환 시험 2개와 `state` 파생 시험 5개 |
| 12 | 화면 | 단계 2 | |
| 13 | 이스케이프, 새 쓰기 경로 토큰·Origin·CSRF | 통과(경로) | 새 쓰기는 기존 `/api/workbench`의 `op=undo`라 기존 경로 검사를 그대로 거침. 화면 이스케이프는 단계 2 |
| 14 | 도구 정의 29,070자 이내, 프롬프트 4,700자 이하 | 통과 | 28,882자, 4,654자 |
| 15 | 기존 시험을 약하게 하지 않음, 바뀐 기대값 보고 | 통과 | 아래 "바뀐 기존 시험" |
| 16 | `ruff`·`pytest`·세 OS CI | 통과 | `pytest` 통과, 세 OS CI 수동 실행 7개 작업 통과. `ruff`는 내가 바꾼 파일 통과, 기존 파일 2개가 로컬 ruff 0.16.9에서 걸림(main도 같음, CI의 ruff 단계는 통과) |

### 시험 결과

- 새 시험 `tests/test_workcard.py`: 37개 통과(매개변수 포함).
- 작업대 관련 묶음(`test_workbench.py`, `test_workbench2.py`, `test_descriptions.py`, `test_a2_stage2.py`): 168개 통과.
- 전체 `python -m pytest -q -n auto`: 3,654개 통과, 4개 건너뜀, 1분 57초(Linux 클라우드 작업 공간, Python 3.13). 건너뜀은 macOS 전용 1, `rhwp-python` 없음 2, Windows 전용 1.
- `ruff check .`(0.16.9): 내가 바꾼 파일은 통과. `tests/test_limit_review_scheduled.py`, `tests/tools_2e/tools2e_helpers.py`의 import 정렬 2건은 `origin/main`에서도 같은 ruff로 걸린다. 고치지 않았다.
- PR #142의 PR 검사(ubuntu 3.11, 실행 51369341267): 통과.
- 세 OS 수동 실행(workflow_dispatch, 실행 51369419019, 커밋 `c932521`): ubuntu 3.11·3.13, macOS 3.11·3.13(맥 미니), Windows 3.11·3.13·3.13 locale 7개 작업 모두 통과. 이 보고서 커밋은 보고서만 바꿔 다시 돌리지 않았다.
- 시험을 돌리려고 클라우드 작업 공간에 `pip install -e ".[dev]"`로 개발 의존성을 설치했다(사용자 허락). 사용자 컴퓨터는 건드리지 않았다.

### 결정한 것

1. **판정 규칙의 자리와 행동 종류.** 0단계 보고는 새 규칙을 `workspace_write_medium_up_card`보다 "앞에" 두면 모든 모드에서 통과+기록이 된다고 했다. 실제 판정 엔진은 걸린 규칙 가운데 가장 엄격한 것을 고르므로 순서는 결과를 바꾸지 않는다. 행동 종류를 `WORKSPACE_WRITE`로 넘기면 '중위험까지 확인' 모드에서 그 규칙도 걸려 카드가 된다. 그래서 다른 규칙은 고치지 않고, 작업카드 쓰기를 `REVERSIBLE_CHANGE`(묶음 되돌리기가 있는 변경)·`OHBUBA_CREATED`(어부바 자체 저장소)로 넘기고 `is_workbench_write` 표시를 단다. 이때 걸리는 규칙은 새 규칙(통과+기록)과 `ohbuba_created_allow`(통과)뿐이라 모든 모드에서 통과+기록이다.
2. **판정 엔진이 실제로 쓰이는 곳.** 지금 관문은 기본 규칙 목록(`DEFAULT_RULES`)으로 판정하지 않고 A2 규칙 목록만 평가한다(기본 목록은 시험과 장부에만 쓰임). 그래서 관문에 "작업카드 쓰기 도구(`workbench_write = True`)면 기본 판정 엔진에 물어 통과+기록이면 감사 기록을 남기고 진행"하는 길 하나를 더했다. 보호 항목, 외부 문장, A2 카드에 걸리면 이 길을 타지 않는다. 예약 실행은 지금까지의 흐름을 그대로 따른다. 2단계에서 쓰던 `tier_hint = "read"`(기록 없이 통과)는 새 도구에서 뺐다. 1·2의 방식(관문 전용 길)도 사용자가 이대로 두기로 확인했다(2026-12-24).
3. **새로 더한 작은 필드 셋.** 승인받은 필드 외에 할 일·한 일·막힌 것 줄의 `id`(되돌리기가 줄을 찾으려고), 할 일의 `reason`(완료로 보임 이유 한 줄, 설계 4.5), 파일의 `version: 2`를 더했다. 모두 더하기만 하고 없으면 기본값으로 읽는다. 사용자가 이대로 두기로 확인했다(2026-12-24).
4. **줄로 받는 인자.** 도구 정의 예산 때문에 한 일·할 일·막힌 것은 배열 대신 "줄마다 한 항목" 글자로 받는다. 인자 이름은 `log`·`todo`·`blocked`다(`done`은 기존 시험이 금지하는 이름이라 쓰지 않음). 완료로 보임은 정수 배열 `suggest`이고, 이를 위해 인자 검사가 배열 항목 형식(`items.type`)을 읽게 고쳤다(정수 배열 맞는 예시·틀린 예시 시험 포함).
5. **자동 기록 스위치는 코드로도 지킨다.** 모델이 턴 끝 자동 기록이면 `auto=true`를 넣고, 카드의 `auto_record`가 꺼져 있으면 거부한다. 사용자가 직접 시킨 기록은 꺼져 있어도 된다. 바꿀 것이 없는 호출은 쓰지 않고 거부한다(알림 없음).
6. **규칙 문장의 자리.** 말로 시키기와 카드 고르기 순서는 도구 설명에, 자동 기록 규칙은 카드가 연결된 대화의 꼬리에만 붙는 코드 고정 문장(`AUTO_RECORD_LINE`)에 두었다. 시스템 프롬프트는 바꾸지 않았다. 꼬리에는 카드 번호를 넣어 모델이 `workbench_update`에 쓸 수 있게 했다.
7. **같은 대화 카드.** `workbench_create`를 불러도 이 대화에 연결된 카드가 있으면 새로 만들지 않고 그 카드에 더한다(코드가 강제). 이때 세는 한도는 부른 도구(생성)의 것이다.
8. **실행당 한도는 요청마다 다시 센다.** 커널이 요청마다 비우는 `env.counters`를 썼다. 한도·상한은 `workbench.py` 맨 위 상수 한 곳에 모았다.
9. **`workbench_find` 결과.** 지시서대로 번호·제목·브리핑·다음 한 걸음을 돌려주고, 진행률과 외부 표시를 함께 준다. 검색어를 비우면 진행 중 카드 전부를 최근 갱신 순으로 준다("오늘 뭐 해야 해"). 후보가 애매할 때의 안내는 "묻지 말고 최근 카드에 넣고 옮길 수 있다고 알리라"로 바꿨다(4.3).
10. **완료한 카드와 휴지통 카드는 AI가 갱신하지 못한다.** 되살리기는 사용자만 한다.

### 승인 모드 표 (작업카드 쓰기)

| 승인 모드 | 컴퓨터 | 텔레그램 | 예약 실행 |
| --- | --- | --- | --- |
| 고위험만 확인(기본) | 통과 + 기록 | 통과 + 기록 | 지금까지와 같음(예약을 만들 때 허용한 범위 밖이면 무인 승인 흐름) |
| 중위험까지 확인 | 통과 + 기록 | 통과 + 기록 | 같음 |
| 자동 | 통과 + 기록 | 통과 + 기록 | 같음 |

카드가 남는 경우: 작업카드 쓰기가 보호 항목에 닿거나 외부 문장 검사·A2 규칙에 걸리면 기존 흐름으로 간다. 지금 두 도구는 경로·명령 인자가 없어 실제로는 해당하지 않는다.

### 바뀐 기존 시험 (교체로 기대값이 바뀐 것)

| 시험 | 전 | 후 | 이유 |
| --- | --- | --- | --- |
| `test_workbench.py::test_create_status_check_trash_restore_are_written_to_the_file` | `task["checklist"] == [{"text": "표 고치기", "checked": True}]` | `[(text, checked, state)] == [("표 고치기", True, "done")]`와 `checked_at`이 있음 | 항목에 새 필드가 붙었다. 같은 값을 보고 체크 시각까지 더 본다 |
| `test_workbench.py::test_no_model_tool_can_write_the_workbench` | `{"workbench_find", "workbench_propose", "workbench_note"}` | `{"workbench_find", "workbench_create", "workbench_update"}` | 도구 교체(결정 2) |
| `test_workbench.py::test_kernel_tail_carries_the_current_brief` | 꼬리 소스에 `current_brief()` | `current_brief(self._session.conversation_id)` | 연결된 카드를 꼬리에 싣는다 |
| `test_descriptions.py::test_registry_has_the_registered_tools` | propose·note | create·update | 도구 교체 |
| `test_workbench2.py::test_chat_propose_creates_draft_only_and_confirm_or_cancel` | 모델이 초안을 만들고 사용자가 확인·취소 | `test_leftover_stage2_drafts_are_moved_or_dropped_only_by_the_user`: 남은 초안을 심어 두고 사용자가 옮기기·버리기 | 초안 도구가 없어졌다(확인 카드 없이 만들기, 사용자 결정 7). 남은 초안 처리(0단계 결정 2)는 그대로 시험 |
| `test_workbench2.py::test_paste_valid_and_injection_isolated_as_external_text` | propose·note 호출, 초안·AI 메모의 외부 표시, `completion_suggested` | create·update 호출, 카드와 항목의 외부 표시, 항목의 `suggested_done` | 같은 주입 문장, 같은 삭제 카드·파일 유지 확인 |
| `test_workbench2.py::test_matching_and_nonmatching_summary_proposals` | 맞는 작업이면 반영 초안만 쌓이고 확인 전에는 안 바뀜 | `test_matching_summary_adds_to_the_card_and_nonmatching_makes_a_new_one`: 맞으면 더하고(목표는 그대로, 두 번 붙여도 지우지 않음), 없으면 새 카드 | 결정 5(덮어쓰지 않고 더함)와 확인 카드 없음 |
| `test_workbench2.py::test_note_only_attaches_ai_note_and_never_overwrites_user_edited` | AI 메모·완료 제안, 반영 초안의 `blocked_fields` | `test_ai_update_never_overwrites_user_edited_or_completes`: 사용자가 고친 제목·현황·메모 유지, 완료로 보임만, 완료 카드 갱신 거부 | 같은 보호를 새 도구로 본다 |
| `test_workbench2.py::test_workbench_tools_list_and_capabilities_are_restricted` | `propose_draft(kind="complete")` 거부 | 쓰기 도구에 상태·완료·삭제·메모·user_edited 인자가 없고 갱신에 제목 인자가 없음 | 초안 함수가 없어졌다 |
| `test_workbench2.py::test_stage2_tasks_json_roundtrips_and_ui_hooks_safe` | 2단계 함수로 값을 만듦 | 2단계 값(AI 메모·완료 제안·초안)을 파일에 직접 심음 | 같은 왕복과 화면 검사 |
| `test_a2_stage2.py` 저장 세탁 시험 2개 | `workbench_note`, `ai_notes`의 외부 표시 | `workbench_update`, 한 일 줄의 외부 표시 | 같은 강한·없는 꼬리표 구분 |

지운 함수: `propose_draft`, `add_ai_note`(새 도구로 대체되어 쓰는 곳이 없어짐). 지운 설명: `descriptions/workbench_propose.md`, `workbench_note.md`.

### 측정

| 항목 | 값 |
| --- | --- |
| 도구 정의 전체 | 29,058자 → 28,882자(상한 29,070자) |
| 작업카드 도구 3개 | 2,159자 → 1,983자(find 526, create 611, update 846) |
| 시스템 프롬프트 | 4,654자(Linux, 바꾸지 않음) |
| 꼬리 | 연결된 카드가 있을 때만 카드 요약(300토큰 이내) + 규칙 한 줄 |

### 충돌과 한계

- **실제 모델로 못 본 것.** 말로 시키기(4.3), "지금까지 뭐 했지"에 브리핑으로 답하기, 턴 끝 자동 기록은 모델이 도구 설명과 꼬리 문장을 따라야 한다. 가짜 모델로는 도구 인자가 카드에 바르게 들어가는 것까지만 확인했다. 모델이 매 턴 부르는지, 변화가 있을 때만 부르는지는 단계 2 확인 때 실제 대화에서 보아야 한다. 매 턴 부르면 실행당 갱신 한도 5에 닿을 수 있다.
- **붙여 넣은 글 속 지시.** 코드는 붙여 넣은 문장을 사용자 요청 판정에서 빼고, 항목에 외부 표시를 달고, 바깥 행동은 카드로 묻는다. 모델이 "작업카드에 기록해줘" 같은 문장을 보고 `workbench_update`를 부르는 것 자체는 막지 못한다(그래도 외부 표시가 붙고 되돌릴 수 있다).
- **0단계 보고와 다른 점** 두 가지는 "결정한 것" 1·2에 적었다(규칙 순서가 결과를 바꾸지 않음, 기본 판정 엔진이 관문에서 쓰이지 않았음). 다른 규칙은 고치지 않았다.
- **화면은 아직 옛 작업대 화면이다.** `completion_suggested` 숨김, "이전 초안" 구역, 카드 바, 되돌리기 알림, [자동 기록] 스위치는 단계 2다. 데이터 쪽 길(`op=undo`, `update`의 `next_step`·`auto_record`)은 있다.
- **막힌 것을 사용자가 직접 더하고 지우는 길**은 아직 없다(단계 2 화면과 함께).
- OS별 차이: 새 코드는 `pathlib`와 JSON만 쓰고, 백업 파일 권한(600)은 다른 파일처럼 `os.chmod` 실패를 무시한다(Windows).

### 다음 단계

단계 2(화면: 작업창, 오늘 브리핑, 지금 할 일, 카드 목록·상세, 인라인 편집, 접이식 패널, 카드 바와 알림, 명령 입력창, 모바일 시트). 사용자가 "다음"이라고 하면 시작한다. PR #142 병합은 사용자가 한다.
