# OpenCode 연동 PR1: 릴레이 코딩 에이전트 모드

한 줄 결론: 릴레이에 코딩 에이전트 키 모드를 더했다(도구 정의·도구 호출·도구 결과 전달, stream은 OpenAI chunk 형식). 외부 앱 모드는 동작이 그대로이고, 새 시험 19개와 틀린 구현 6가지 확인을 통과했다. 실제 모델 호출은 0회다.

## 통과 기준

| 기준 | 결과 |
|---|---|
| 코딩 키: tools·tool_calls·tool 결과를 백엔드까지 전달, 응답 tool_calls 반환 | 통과(`test_coding_key_*`, `test_tool_result_messages_reach_the_backend`) |
| stream의 tool_calls는 `delta.tool_calls[index]`, 마지막 `finish_reason: "tool_calls"` | 통과 |
| 외부 앱 키: tools·tool 역할은 지금처럼 버림, 도구 호출 반환 없음 | 통과(`test_external_app_*`) |
| 코딩 키 폐기가 다른 앱 키와 서버를 끄지 않음 | 통과 |
| 코딩 전용 대기·크기·하루 상한, 사용량 이름 분리(`coding:<이름>`) | 통과 |
| 내장 웹 검색은 켜지 않음 | 통과(모델 요청의 `web_search` False) |
| 원격 채널에서는 열지 않음 | 통과(`AppContext.coding_key`는 `remote()`이면 거절) |
| 시범용 실행 스크립트(제품 명령·모델 도구 아님) | `reports/opencode-pilot/run_relay.py`, 가짜 모델로 시험 |

## 바꾼 것

- `apps/relay.py`: `filter_coding_messages`, `filter_tools`, `issue_coding`/`revoke_coding`/`is_coding`, 코딩 전용 처리와 응답 형식, 추론 상태 보관.
- `apps/runtime.py`: `AppContext.coding_key`/`close_coding`, `coding_backend` 필드.
- `kernel/loop.py`: `_relay_backend`의 모델 호출·비용 기록을 `_relay_complete`로 나누고, `_relay_coding_backend` 추가(외부 앱 경로는 같은 동작).
- `docs/apps.md` 릴레이 절에 "글만 전달"의 예외.
- 새 시험 `tests/test_relay_coding_mode.py`(22개), 시범 스크립트 `reports/opencode-pilot/run_relay.py`.
- 바꾼 기존 시험: 없음. 새 설정 키·저장 형식·의존성: 없음.

## 검토 지적 반영(2차)

- **하루 비용 상한**: 코딩 키 요청은 모델을 부르기 전에 오늘 환산 비용이 `budget.daily_usd` 이상이면 429로 끊는다(`DailyBudgetStop`, `loop._relay_coding_backend`). 가격표가 없으면 본체(`_daily_budget_stop`)처럼 상한을 적용하지 않는다. 시험 3개(429 변환, 상한 전 호출 차단·가격표 없음). **외부 앱 경로(`_relay_backend`)에는 같은 문제가 있다**(상한을 확인하지 않고 비용만 기록). 요청대로 바꾸지 않았고 시험에서 현재 동작을 고정했다.
- **시범 스크립트 환경**: 자식에게 허용 목록만 넘긴다(PATH, Windows는 SYSTEMROOT·WINDIR·PATHEXT·COMSPEC, 릴레이 주소·키·모델). `--pass-env 이름`으로만 더 넘긴다. HOME은 기본으로 넘기지 않는다. **시범 확인 항목**: OpenCode가 HOME 없이 시작해 설정·캐시를 만들 수 있는가(안 되면 `--pass-env HOME`과 그 이유를 기록).
- **시범 확인 항목 추가**: 추론 상태가 256개를 넘어 오래된 것이 빠진 대화를 다시 보낼 때 xAI가 받는가.

## 결정한 것

1. **추론 상태(reasoning_items): 버리지 않고 호출 id별로 메모리에 보관해 같은 id가 돌아오면 `x_reasoning`으로 붙인다.** 이유: xAI는 `store=False`라 추론 상태를 다음 호출에 되돌려 보내게 되어 있고(`models/xai.py`가 어부바 본체 루프에서 그렇게 한다), chat completions 클라이언트(OpenCode)는 그것을 돌려주지 않는다. 버려도 호출이 되는지는 코드만으로 알 수 없다(실제 확인은 시범 항목). 보관은 앱별 최대 256개, 메모리에만 두고 키 폐기·릴레이 종료 때 지운다. 요청 내용은 기록하지 않는다.
2. **코딩 키 이름은 `coding:<이름>`.** 외부 앱 이름에는 `:`를 쓸 수 없어(`NAME_RE`) 키·사용량이 겹치지 않는다. 키를 폐기해도 외부 앱 키와 서버는 그대로이고, 릴레이 서버를 닫는 것은 기존대로 `close_all`뿐이다(코딩 실행이 끝났다고 서버를 닫지 않는다. "끝나면 닫는다"는 PR2에서 정한다).
3. **임시값(시범 측정 전의 추정, 측정으로 고친다)**: 답 대기 300초(외부 앱 120초, 모델 클라이언트 읽기 상한 300초에 맞춤), 요청 크기 8MB(외부 1MB; 에이전트는 매번 대화 전체를 보냄), 하루 요청 1,000회·토큰 2,000만(외부 300회·200만의 약 3~10배; 에이전트는 도구 한 번마다 모델을 한 번 부름). 근거는 추정이며 측정값이 아니다. 설정 키로 만들지 않고 코드 상수로 두었다(새 설정 키는 묻고 하라는 규칙).
4. **알 수 없는 역할**: `developer`는 `system`으로, `function`·기타 역할과 글이 아닌 조각(이미지 등)은 버린다(`to_responses_input`이 ValueError를 내는 역할이 모델까지 가지 않게 릴레이에서 처리).
5. **`tool_choice`·`parallel_tool_calls`는 받지 않는다**: 모델 클라이언트가 `auto`로 고정한다. `max_tokens`·`temperature`는 기존대로 받아도 모델 요청에는 쓰이지 않는다(기존 동작 그대로).
6. **사용자 편의 영향**: 사용자가 해야 할 일은 늘지 않는다(이 PR은 사용자에게 보이는 화면·카드·명령을 더하지 않는다).

## 시험 결과

| 시험 | 결과 |
|---|---|
| `tests/test_relay_coding_mode.py` | 19 통과 |
| 관련 기존: `test_relay_reject_drain.py`, `test_external_apps.py` | 통과(같은 실행) |
| `ruff check .` | 통과 |
| 전체 `pytest -q` | 아래 "돌린 횟수" 참고 |

틀린 구현 6가지(새 시험 파일만 돌림, 모두 적발, 끝나고 원래대로 되돌려 `git diff`가 의도한 변경과 같음): ① stream chunk에서 `index` 빠뜨림 ② 코딩 키 폐기가 모든 키를 지움 ③ 외부 앱 키도 코딩 모드로 취급 ④ 코딩 사용량 이름이 외부 앱과 겹침 ⑤ 추론 상태를 되돌려 주지 않음 ⑥ 코딩 모드가 외부 앱 하루 상한을 씀.

## 측정과 한계

- 실제 xAI와 OpenCode로는 아무것도 확인하지 못했다(못 돌림: 실제 모델 호출 0회, OpenCode 미설치). 추론 상태를 버려도 되는지, OpenCode가 stream으로 부를 때의 chunk 호환, 임시값의 적정성은 시범 측정의 몫이다.
- 응답은 답을 다 받은 뒤 한 번에 보낸다(D3 미결정이라 스트리밍은 넣지 않음).
- 샌드박스가 없고 릴레이는 도구를 실행하지 않는다. 위험은 OpenCode의 파일·명령 권한에 있다(설계서 "남는 위험").
- 릴레이로 다른 프로그램의 모델 호출을 대신 보내는 것의 약관 적합성은 여전히 미확인(D2).
- 설계서 Rev3.0(저장소의 `docs/OhBuba-design-Rev3.0.md`)에는 릴레이 절이 없어 고치지 않았다. 반영은 `docs/apps.md`에만 했다.
- `AppContext.coding_key`를 부르는 제품 코드는 아직 없다(PR2의 `user_opencode`가 쓴다). 시범은 `run_relay.py`로 한다.

## 설계와 다르게 한 것

- 설계서는 "`user_opencode`가 실행되는 동안만 열고 끝나면 닫는다"고 했으나 이 PR은 키 발급·폐기까지만 하고 서버 닫기는 PR2로 미뤘다(이유: 위 결정 2).
- 시범 스크립트를 PR1에 둔 것은 검토 지시에 따른 설계서 공백 보완이다.

## 돌린 횟수(2차 포함)

로컬 전체 pytest 1회(PR 전; 2차는 관련 시험만: 시험 파일 3개 58개 통과, ruff 통과, 틀린 구현 3개 적발 후 원복), 수동 전체 실행(workflow_dispatch) 0회, 실제 모델 호출 0회.

## 다음 단계

사용자가 "다음"이라고 하면 시범 측정(코드 변경 없음)과 PR2 `user_opencode`를 사용자 결정(D2~D8)에 따라 진행한다.
