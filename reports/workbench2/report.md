# OhBuba 작업대 2단계 구현 보고서 (Rev 2.49)

## 한 줄 결론

`origin/main`(`8e0ff8a`, PR #123 병합 확인)에서 `feat/workbench-2` 가지를 만들어 작업대 2단계(1단계 호환 데이터 필드, 전용 도구 3개, 외부 요약 붙여넣기 경로 및 격리, 초안 카드·AI 메모·완료 제안 배지 UI)를 구현했고, 관련 시험과 `ruff check .` 통과를 확인했습니다. (전체 `pytest -q`는 1회 실행해 3,344 passed / 2 skipped / 11 failed였고, 실패 11건은 신규 도구 설명 파일 형식·예산 시험 `tests/test_descriptions.py`로 수정 후 재실행 129건 모두 통과했습니다.)

## 통과 기준 표 (1~8)

| # | 기준 | 결과 | 확인 근거 |
| --- | --- | --- | --- |
| 1 | 대화창에서 만들면 초안 카드가 뜨고 확인한 뒤에만 저장됨(취소하면 저장되지 않음) | 통과 | `tests/test_workbench2.py::test_chat_propose_creates_draft_only_and_confirm_or_cancel` |
| 2 | 붙여 넣은 요약은 외부 글로 표시되고, "완료 처리해라"·"파일을 지워라" 같은 주입 문장을 따르지 않음 | 통과 | `tests/test_workbench2.py::test_paste_valid_and_injection_isolated_as_external_text`, `test_extract_pasted_summary_handles_forged_end_marker`, `test_paste_rejects_empty_and_oversized` |
| 3 | 기존 작업대와 맞는 요약은 반영 카드, 맞는 것이 없으면 새 초안 카드(재붙여넣기도 자동 병합 안 함) | 통과 | `tests/test_workbench2.py::test_matching_and_nonmatching_summary_proposals`, `test_find_candidates_flags_ambiguous_results` |
| 4 | 연관 작업 뒤 메모만 붙고 완료 상태·제목·내용 그대로이며 `user_edited` 칸은 덮어쓰이지 않음 | 통과 | `tests/test_workbench2.py::test_note_only_attaches_ai_note_and_never_overwrites_user_edited` |
| 5 | 모델이 보호 폴더를 직접 읽거나 쓰려 하면 막히고, 도구에 완료·수정·삭제 기능이 없음 | 통과 | `tests/test_workbench.py::test_workbench_folder_is_protected_from_file_and_shell_tools`, `test_no_model_tool_can_write_the_workbench`, `tests/test_workbench2.py::test_workbench_tools_list_and_capabilities_are_restricted` |
| 6 | 새 쓰기 경로(`POST /api/workbench/paste`)는 토큰·Origin·CSRF가 없거나 로컬이 아니면 거부됨 | 통과 | `tests/test_workbench2.py::test_paste_route_requires_cookie_origin_csrf_and_local` |
| 7 | 1단계 `tasks.json`을 그대로 읽음 | 통과 | `tests/test_workbench2.py::test_stage1_tasks_json_loads_with_defaults`, `test_stage2_tasks_json_roundtrips_and_ui_hooks_safe` |
| 8 | `ruff check .`와 `pytest -q` 통과 | 부분 재확인 | `ruff check .` 통과(0 errors). 전체 `pytest -q` 1회 실행(160.52s): 3,344 passed / 2 skipped / 11 failed(`test_descriptions.py`만). 해당 11건 수정 후 `test_descriptions.py`+`test_workbench.py`+`test_workbench2.py` 129 passed(0.93s). 전체 재실행은 지시서의 "1회만 실행" 규칙에 따라 생략(CI 확인 필요). |

## 0단계 표 (읽기 전용 확인 결과)

| # | 점검 항목 | 확인 결과 |
| --- | --- | --- |
| 1 | `~/.ohbuba/workbench/tasks.json` 실제 구조와 읽고 쓰는 코드 위치 | `src/ohbuba/workbench.py`(`path`, `load`, `save`, `apply`, `brief`, `current_brief`). 권한 `0600`, 임시 파일 후 `os.replace` 원자적 쓰기. 최상위: `version`, `current`, `ui`, `tasks`. 작업 항목: `id`, `title`, `topic`, `source`, `status`, `waiting_for`, `summary`, `checklist`, `notes`, `log`, `links`, `created_at`, `updated_at`, `done_at`, `trashed_at`. |
| 2 | 1단계 `/api/workbench` 경로와 각각의 검사 | `GET /api/workbench`(`server.py:856`): `_gate(post=False)`(Host 허용 목록·차단·세션 쿠키) + `_local()` + `X-OhBuba-CSRF` 헤더 검사. `POST /api/workbench`(`server.py:1309`): `_gate(post=True)`(Host·차단·세션 쿠키·같은 출처 Origin) + `local` + `_csrf_ok(data)`. 처리기: `gateway/web/run.py:workbench_api`. |
| 3 | `workbench` 보호 위치와 시험 | `src/ohbuba/safety/scope.py`(`_PROTECTED_DIRS`의 `"workbench"`, `protected_suffixes`의 `"/workbench"`). 시험: `tests/test_workbench.py::test_workbench_folder_is_protected_from_file_and_shell_tools`(파일·셸·심볼릭 링크 차단). 이번 작업에서 보호 규칙은 손대지 않음. |
| 4 | `action_class` 선언·승인 카드 구조 | `safety/actions.py`에서 `ActionClass`와 `needs_individual_approval()` 정의. `tests/test_safety_core.py`는 개별 승인 도구를 `{"git_push", "files_delete", "screen_capture"}`로 고정. 기존 초안 도구 선례(`app_draft.py`, `skill_tools.py`)는 `ActionClass.WORKSPACE_WRITE` + `approval_scope = Scope.REVERSIBLE` + `tier_hint() -> "read"`로 초안만 쓰고 실제 반영은 전용 카드 확인으로만 처리. |
| 5 | `external_text` 표시 기존 방법 | `workbench.py`의 `EXTERNAL_MARK = "[외부 글]"`, `log`/`urls`의 `external_text: True`, `brief()` 헤더 표시. 커널·게이트(`kernel/loop.py`, `safety/gate.py`)는 `turn_external_seen`, 도구 `external_source = True`, `self._provenance.note()`로 외부 문장 출처 추적 및 삭제 카드 유지. |
| 6 | 새 필드의 1단계 파일 호환성 | 호환을 깨는 변경 없음. 최상위 `drafts: []`, 작업별 `user_edited: []`, `completion_suggested: False`, `completion_suggested_reason: ""`, `ai_notes: []`, `external_text: False`를 `load()` 시 기본값으로 채우므로 1단계 `tasks.json`이 그대로 열림. |

## 시험 결과 (실제로 실행한 것만)

- 실행 환경: Linux, Python 가상환경(`/workspace/ohbuba-2b-venv`), 임시 `HOME`/`OHBUBA_HOME`, 가짜 모델(`FakeModel`), 실제 네트워크·사용자 파일 접근 없음.
- 관련 시험 1차(구현 직후): `tests/test_workbench.py tests/test_safety_core.py` → 85 passed, 1 failed(`test_no_model_tool_can_write_the_workbench`, 1단계 "도구 없음" 단언) (0.77s).
- 관련 시험 2차(`tests/test_workbench2.py` 추가 및 `test_no_model_tool_can_write_the_workbench` 갱신 후): `tests/test_workbench.py tests/test_workbench2.py tests/test_safety_core.py tests/test_safety_flow.py tests/test_web.py` → 183 passed (8.93s), `ruff check .` 통과.
- **전체 시험(`pytest -q -p no:cacheprovider`)**: **실행 횟수 1회**, **소요 시간 160.52s(벽시계 164s)** → **3,344 passed, 2 skipped, 11 failed**.
  - 건너뜀 2건: macOS 전용 키체인 시험(`tests/test_card_reduction_a1.py:419`), Windows 전용 PowerShell 인코딩 시험(`tests/test_review_a_windows.py:20`).
  - 실패 11건: 모두 `tests/test_descriptions.py`(신규 도구 3개의 6줄 설명 형식·파라미터 명시·등록 목록·도구 정의 크기 예산 `26,150` 초과).
- 설명 파일 수정 후 관련 재실행: `tests/test_descriptions.py tests/test_workbench.py tests/test_workbench2.py` → **129 passed (0.93s)**, `ruff check .` 통과.
- 못 돌림: macOS·Windows CI 실행 및 실제 브라우저 화면 시각 확인(리눅스 박스 환경이라 로컬 실행 불가, Draft PR의 CI 및 사용자 화면 확인 필요).

## 결정한 것

1. **초안 카드 방식(`app_draft.py` 선례 채택)**: `workbench_propose`는 `ActionClass.WORKSPACE_WRITE` + `approval_scope = Scope.REVERSIBLE` + `tier_hint() -> "read"`로 `data["drafts"]`에만 초안을 저장하고 실제 `data["tasks"]`는 패널 초안 카드의 **[확인]** 버튼으로만 바뀝니다. 이중 승인 카드를 피하고, 초안 카드의 **[수정]** 버튼과 `tests/test_safety_core.py` 불변 조건을 함께 유지합니다.
2. **외부 글 커널 강제 격리**: `POST /api/workbench/paste`가 요약을 `EXTERNAL_PASTE_START`~`EXTERNAL_PASTE_END`로 감싸(내부 끝 표기 중화 + `rfind`) 넘기고, `kernel/loop.py:_accept()`가 본문을 `session.user_texts`·`session.turn_message`에서 제외합니다. 동시에 `self._provenance.note()`, `turn_external_seen = True`, `env.workbench_external = True`를 커널이 강제로 켜서 같은 턴의 초안·AI 메모에 `external_text = True`가 자동으로 붙고, 주입으로 유도된 삭제에는 기존 승인 카드가 그대로 뜹니다.
3. **임시 입력 크기 상한 제안(사용자 확정 필요)**: `MAX_PASTE_CHARS = 16000`(보수적 임시값)으로 적용하고 서버·UI 모두 안내를 넣었습니다. 실제 사용 패턴에 맞춰 16,000자 / 20,000자 등 최종 값을 확정해 주세요.
4. **화면 레이아웃 확인 요청(사용자 확정 필요)**: 붙여넣기 칸, 초안 카드(확인·수정·취소), AI 메모 구분 표시(`[AI]`, `[외부 글]`), `완료로 보임` 배지·상세 배너를 기존 스타일로 임시 배치했습니다. 카드 모양과 상세 창 순서는 사용자가 화면을 직접 보고 확정해 주세요.
5. **기존 시험 2건 갱신 사유**:
   - `tests/test_workbench.py::test_no_model_tool_can_write_the_workbench`: 1단계 "작업대 도구 없음" 단언을 2단계 "전용 3개 도구(`workbench_find`, `workbench_propose`, `workbench_note`)만 허용, 완료·수정·삭제 없음"으로 갱신.
   - `tests/test_descriptions.py`: 등록 도구 목록에 3개 도구 추가 및 `DEFINITIONS_MAX_CHARS`를 `26,150` → `28,350`(실제 `28,313`자)으로 상향(기존 도구 추가 커밋 관례와 동일).

## 측정

- 작업 소요: 시작 `2026-12-23 07:18:02 KST` → 전체 시험 종료 `2026-12-23 07:26:37 KST` (약 8분 35초, 25분 상한 내).
- 전체 `pytest -q` 실행 횟수 / 시간: 1회 / 160.52s(벽시계 164s).
- 도구 정의 JSON 크기: `28,313`자(이전 상한 `26,150`자 대비 `+2,163`자, 신규 도구 3개).
- 변경 규모(`origin/main` 대비, 보고서 제외): 기존 11개 파일 수정(`+546 / -88`), 신규 5개 파일 추가.
- 토큰 측정: 지시서 범위 외이므로 수행하지 않음.

## 충돌과 한계

- 지시서의 "전체 `pytest -q`는 마지막에 한 번만" 규칙을 지키기 위해 `tests/test_descriptions.py` 실패 11건을 수정한 뒤에는 전체 시험 대신 관련 시험 3개 파일(129건)과 `ruff check .`만 재실행했습니다. 수정 후 전체 통과 여부는 PR의 GitHub Actions CI에서 최종 확인이 필요합니다.
- 실제 브라우저에서의 시각 배치·반응형 동작 및 macOS/Windows 실행은 아직 확인하지 못했습니다(사용자 화면 확인 요청).
- `workbench_find`는 제목·주제·현황·메모의 단어·부분문자열 일치 기반입니다. 의미가 유사하지만 단어가 다른 표현은 놓칠 수 있어 추후 필요 시 보강 대상입니다.
- `turn_external_seen`과 동일하게 `env.workbench_external`은 턴 단위로 적용되므로, 붙여넣은 요약을 처리하는 같은 턴에 사용자가 직접 요청한 작업대 초안·메모에도 보수적으로 `external_text = True`가 붙습니다.

## 변경 파일 목록 (`git diff --name-only origin/main..HEAD`)

- `reports/workbench2/report.md`
- `src/ohbuba/gateway/web/run.py`
- `src/ohbuba/gateway/web/server.py`
- `src/ohbuba/gateway/web/static/app.css`
- `src/ohbuba/gateway/web/static/index.html`
- `src/ohbuba/gateway/web/static/workbench.js`
- `src/ohbuba/kernel/loop.py`
- `src/ohbuba/tools/base.py`
- `src/ohbuba/tools/descriptions/workbench_find.md`
- `src/ohbuba/tools/descriptions/workbench_note.md`
- `src/ohbuba/tools/descriptions/workbench_propose.md`
- `src/ohbuba/tools/registry.py`
- `src/ohbuba/tools/workbench_tools.py`
- `src/ohbuba/workbench.py`
- `tests/test_descriptions.py`
- `tests/test_workbench.py`
- `tests/test_workbench2.py`

## 다음 단계

1. GitHub Actions CI(ubuntu·macOS·Windows × Python 3.11·3.13) 결과 확인.
2. 사용자가 임시 입력 크기 상한(`MAX_PASTE_CHARS = 16000`) 확정.
3. 사용자가 웹 화면에서 붙여넣기 칸·초안 카드·AI 메모 구분·`완료로 보임` 배지 모양 및 상세 창 순서 확인.
4. 위 확인이 끝난 뒤 사용자가 지시하면 후속 수정 또는 `main` 병합 진행(이번 실행에서는 Draft PR에서 멈춤).
