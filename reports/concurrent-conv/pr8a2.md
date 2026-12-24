# 2F-54 PR 8a-2 보고서: 나머지 공유 값과 대화별 분리 3건

## 한 줄 결론
상한은 계속 1이다. 순수 이동 커밋 1개(기존 시험 불변)와 상한 1에서도 동작이 바뀌는 분리 커밋 3개(장부 → 작업 범위 → 버튼 이름)로 나눴다. 실제 모델 호출 0회. `ruff check .` 통과, `pytest -q -n auto` 4483 통과·3 건너뜀(윈도 전용 1, 라이브러리 미설치 2)·xfail 0.

## 시작 전 확인
#190(8a-1) 병합 확인, 열린 PR은 #189(`reports/ci-windows/…`)뿐이라 파일이 겹치지 않았다.

## 커밋
1. **순수 이동** — 허브 `progress_steps`·`progress_started`·`_last_work`·`_origin`을 `TaskState`로(`run_pending`은 대화 묶음을 건 뒤 `_origin`을 쓰도록 두 줄 순서만 바꿈). 커널 `last_run_id`·`last_run_status`·`last_stop`·`_last_run_warnings`·`_passed_checks`·`_model_note`·`_last_patch_hash`·`_exec_sec`·`_batch_wait`·`_deferred`·`_plan_token_mark`·`_cloned_dirs`·`_memory_block`·`_skill_notes`·`_tools`·`_tool_defs`·`_hidden_tools`를 `ConversationContext`로(같은 이름 속성으로 이어서 나머지 코드는 그대로). `/기록` 목록 번호 `_history_index`를 채널별로(`{채널: [대화 id]}`, 채널을 안 주면 `cli`). 토큰 잠금 대기를 상수 `auth.LOCK_WAIT_S = 20.0`으로(HTTP 15초보다 길게). 허브·커널의 스레드 묶음을 한 곳에서 거는 도우미 `kernel.context.bind_conversation(허브, 커널, 컨텍스트)`(허브에 `use_state` 추가, 쓰는 곳은 8b). 기억 저장 거부 문구를 "이 **대화**에서는 저장하지 않기로 함"으로.
   - **기존 시험 변경: 이 커밋에서는 `xfail` 표시 한 줄 삭제뿐**이다(`tests/test_conversation_limit_check.py`의 진행 단계 시험이 이제 통과하므로 8a-1 보고서에서 약속한 대로 표시를 지움. strict라서 표시를 남기면 실패한다). 독스트링도 그에 맞춰 두 줄 고침. 그 밖의 기존 시험은 한 줄도 바뀌지 않았다.
2. **장부(지시·결정)를 대화별로** — `Ledger.session_id_fn`(커널이 `conversation_id`를 넣음). 저장 형식 그대로(같은 `session_id` 열에 그 대화의 번호를 쓴다).
3. **작업 범위(`scope_preset`·`scope_test_command`)를 대화별로, 새 대화는 비움** — 허브가 대화 번호별로 저장(메모리에만). 게이트가 읽는 자리(`approver.scope_preset`)는 스레드가 묶인 대화의 값을 본다. 기본 승인 모드는 프로세스 하나로 두었다(시험으로 확인).
4. **버튼 이름** — `BTN_FOLDER_READ_SESSION`을 "이 폴더 읽기를 이번 **대화** 허용"으로(글자만).

## 통과 기준
| 기준 | 결과 | 확인 |
|---|---|---|
| 순수 이동에서 기존 시험 불변 | 통과 | 이동 커밋 시점 `pytest` 4477 통과, 변경은 `xfail` 표시 삭제 한 건 |
| 진행 단계가 다른 대화의 새 작업에 지워지지 않음 | 통과 | `test_hub_progress_steps_survive_...`(8a-1의 `xfail`을 통과로) |
| 대화 둘에 값이 섞이지 않음(커널 17개) | 통과 | `test_values_left_after_a_run_belong_to_their_own_conversation` |
| 기록 번호가 채널별 | 통과 | `test_history_numbers_are_kept_per_channel` |
| 허브·커널을 한 도우미로 함께 묶고 풀기 | 통과 | `test_hub_and_kernel_are_bound_together_by_one_helper` |
| 토큰 잠금 대기 > HTTP 제한 | 통과 | `test_token_lock_waits_longer_than_one_refresh_request` |
| 장부가 대화별, 저장 형식 불변 | 통과 | `test_ledger_entries_are_kept_per_conversation_...`, `test_a_new_conversation_starts_without_...` |
| 작업 범위가 대화별, 새 대화는 비움, 승인 모드는 하나 | 통과 | `test_a_new_conversation_starts_without_the_chosen_work_scope`, `test_work_scope_of_two_conversations_do_not_mix`, `test_the_default_approval_mode_stays_one_per_process` |
| 버튼 이름이 바뀌어도 판정은 같음 | 통과 | 판정 비교 시험(`test_conversation_limit_check.py`의 `_approved_kinds` 판정 비교)과 카드 시험 20개 재실행 |
| `ruff check .` | 통과 | |

## 분리 커밋에서 바뀐 기존 시험(줄 단위)
- `tests/test_card_reduction_a1.py:416` 1줄: 버튼 글자 단언 "이번 세션" → "이번 대화". **이유**: 버튼 이름 변경 자체.
- `tests/test_step4.py`는 처음에 2줄 바꿨다가 추가 커밋에서 **원래대로 되돌렸다**(최종 변경 없음: `git diff origin/main -- tests/test_step4.py`가 비어 있다).
그 밖의 기존 시험은 바뀌지 않았다(진행 단계 `xfail` 표시 삭제 1건 제외).

## 사용자에게 보이는 변화(상한 1에서도, 추가 커밋 반영)
1. **장부**: [새 대화]와 이어가기에서는 앞 대화의 지시·결정이 비어 있다. **`/정리`만** 앞 대화의 장부를 이어받는다(설계서대로, `/정리` 응답·명령 설명 문구는 원래대로). 이어가기로 연 대화는 그 대화의 번호로 남긴 지시·결정만 본다. 계획과 산출물은 이전처럼 남는다.
2. **작업 범위**: `/정리`를 포함해 새 대화에서는 선택이 해제돼 다시 골라야 한다(권한이라 비우는 쪽 유지).
3. **버튼 이름**: "이 폴더 읽기를 이번 대화 허용". 동작은 같다.
사용자가 할 일: [새 대화]·이어가기 뒤 지시 다시 말하기, 새 대화마다 작업 범위 다시 고르기가 늘 수 있다. `/정리`로는 늘지 않는다.

## 추가 커밋(결정 1 반영)
- 장부 번호를 컨텍스트의 `ledger_key`로 두고(없으면 대화 번호), `_switch_conversation`이 새 대화·이어가기에서 비우며, `tidy()`만 호출 전의 장부 번호를 새 대화에 다시 넣는다. 저장 형식은 그대로. 시험 `test_only_tidy_carries_the_ledger_to_the_new_conversation`: `/정리`는 이어받고 두 번 이어도 유지, [새 대화]는 비움, 비운 뒤의 `/정리`는 새 줄기만 이어받음.
- 한계: `/정리`로 이어진 줄기는 같은 장부 번호를 쓴다. 한 줄기 안에서 동시에 도는 대화는 없으므로(`/정리`는 한 대화 안의 일) 문제 없다.

## `_context_cap`이 이동 목록에 없는 이유(코드 확인, 고치지 않음)
- 시작값은 `config.context_max_tokens`(설정 `context.working_set_max_tokens`, `config.py:138`)로 **프로세스 하나의 값이고 모델별 표가 없다**. 모델이 달라도 A의 검사가 B의 설정 값을 쓰는 일은 없다(둘 다 같은 값).
- 검사의 `size`는 **그 대화 세션의** `last_input_tokens`(`loop.py:1934~1937`)라 대화마다 따로 잰다.
- 공유되는 것은 **올린 값**이다. 한 대화에서 상한 올리기 카드를 승인하면 `_context_cap = new_cap`(`loop.py:2003`)이 프로세스 값이 되어 다른 대화의 검사도 높아진 값을 쓴다(그 대화의 승인 없이 한도가 느슨해짐). 웹 설정 저장도 같은 값을 덮는다(`web/run.py:326`). 안전 판정이 아니라 맥락 크기·비용 한도라 옮기지 않았다. 대화별로 하려면 컨텍스트에 값을 두고 시작값만 설정에서 가져오면 된다(작은 변경, 8b 전 선택).

## `_provenance`·`_leak`: 옮기지 않음, 오래된 것을 밀어내는가(코드 확인)
- 읽은 글을 기억하는 창(`safety/provenance.py`)에는 **개수 제한이 없다**. 출처 이름마다 ① 겹침 조각 해시 집합 `_grams`(줄이지 않음) ② 원문 `_texts[source]`를 두고, 원문은 **출처 하나당 200,000자(`MAX_STORED_CHARS`)** 를 넘으면 앞쪽부터 잘린다(62행). 도구 결과 한 건도 앞 200,000자만 기억한다.
- 판정은 `hash(piece) in grams` 뒤에 `piece in _texts[source]`도 보므로(81행) **잘려 나간 오래된 글은 해시가 남아도 겹침으로 잡히지 않는다.** 한 출처에서 200,000자를 넘기면 오래된 부분의 유출 감시가 풀린다. 출처 종류 수는 제한이 없어 프로세스 수명 동안 메모리가 늘 수 있다.
- 두 대화가 같은 `Provenance`를 쓰면 같은 출처 이름일 때 한 대화의 읽기가 다른 대화의 오래된 글을 더 빨리 밀어낼 수 있다. 8b 전에 대화별 분리를 권한다.

## 하지 않은 것·못 돌림
- **`_provenance`·`_leak`을 옮기지 않음(사용자 결정, 작지도 않다)**: 두 객체가 `SafetyGate`의 URL 유출 판정(`url_leak`)에 직접 들어가 있어 안전 판정 코드를 바꿔야 한다. 섞이면 다른 대화에서 읽은 내용도 유출 감시 대상이 되는 쪽(더 보수적)이라 위험 방향은 안전하다. 8b 전에 하려면 별도 PR을 권한다.
- **`_approved_kinds` 등 안내 횟수 값은 옮기지 않음**(지시대로).
- 아직 공유인 값: `_context_cap`(위 절), `_written_hashes`, 안전 게이트의 `_provenance`·`_leak`, 영구 규칙·예산·감사·기억·작업카드 저장소.
- **못 돌림**: 두 대화의 실제 동시 실행(8b), 실제 모델 호출, 웹 화면 직접 확인(새 대화 뒤 작업 범위 표시), 새 컨텍스트를 만드는 경로(지금은 컨텍스트가 하나뿐이라 새 컨텍스트의 초기값 조립은 8b에서 만든다).
- 기억 저장 거부 문구: 요청하신 "문서의 '이 세션에서는 저장하지 않는다'"는 `docs/`에서 찾지 못했고(검색: `저장하지`, `blocked`), 같은 문구는 코드의 오류 문구 하나뿐이어서 그것을 "이 대화에서는"으로 고쳤다.

## 충돌과 한계
- **계획 검토의 늦은 지적이 오래 남을 수 있다**(8a-1에서 대화별 사전 `_late`로 바꾼 결과, 고치지 않음): 그 대화가 다음 실행을 시작할 때에만 꺼내 붙이므로, 사용자가 그 대화로 한참 뒤에 돌아오면 오래된 지적이 붙을 수 있고, 돌아오지 않는 대화(지운 대화 포함)의 항목은 프로세스가 끝날 때까지 메모리에 남는다. 개수는 대화당 하나(덮어씀)다.
- 허브에서 작업 범위는 `conversation_fn`(활성 대화)을 따르므로, 웹 화면에서 다른 대화를 "보고" 있어도 선택은 활성 대화에 걸린다(상한 1에서는 같음).
- 토큰 잠금 20초는 가짜 공급자로 값만 확인했다. 실제 갱신 경쟁은 못 돌림(8b 전 실제 호출 확인 제안은 PR 7 보고서 7절 그대로).

## 다음 단계
"다음"이라고 하시면 **8b**(상한 2를 켜는 PR: `ENABLED_MAX_CONCURRENT`, 새 컨텍스트 조립, 작업 시작 때 `bind_conversation` 사용)를 시작한다. 8b는 시작하지 않았다.
