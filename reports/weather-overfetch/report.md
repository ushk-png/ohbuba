# 날씨 질문 과다 열람·기억 알림 줄 정렬 보고서

브랜치 `fix/weather-overfetch-and-memnote`(최신 main 기준, PR #205 포함). 커밋은 [가]~[라]로 나눴다.

## [가] 기억 저장 알림 줄 정렬
- `gateway/web/static/app.css`의 `.mem-detail`에 `vertical-align:top` 한 줄을 더했다. 다른 규칙은 그대로.
- 접힘·펼침(넓은 화면·좁은 화면) 모양: `reports/weather-memnote/preview.html`(만드는 스크립트 `scripts/make_memnote_preview.py`). 브라우저로 열어 확인했다: 펼쳐 여러 줄이 되어도 "기억 저장됨 · 취소"가 첫 줄에 붙어 있다.
- 시험(`tests/test_memnote_detail_align.py`, 2건): 규칙이 CSS에 있는지, 미리보기가 최신인지.
- `app.css`를 그대로 끼우는 기존 미리보기 3개(`session-step1`, `settings-simplify`, `tools-screen`)는 시험이 최신 여부를 확인하므로 스크립트로 다시 만들었다(CSS 한 줄 차이뿐).

## [나] 조사
`reports/weather-overfetch/investigation.md`. 요약: 기록을 찾았다. 웹 페이지 6번(실패 1번 포함). kma.go.kr 2번은 서로 다른 주소(하나는 403), korea247.kr 2번은 실패 재시도가 아니라 **인용 검사에 걸린 첫 초안**(표 한 줄 인용)을 고치려고 다시 연 것이다. 전체 0.3515 USD(가격표 환산), 그중 약 53%가 거절된 초안과 다시 쓰기.

## [다] 지침
`src/ohbuba/prompts/system.md`에 요청하신 문장 한 줄만 더했다(1줄 추가, 다른 줄 변경 없음).

## [라] 시험
- 핵심 세트에 `F1 날씨 한 가지 질문`을 더했다(`questions_phase1_v2.yaml`, `cases.py::case_f1`, `judge.py::one_fact_verdict`). 판정은 감사 기록의 `web_fetch` **호출 수 ≤ 3**(실패한 호출도 셈)과 답 안의 `「인용: …」` **표기 수 ≤ 2**(형식이 틀린 표기도 셈).
- 새 시험 `tests/test_eval_weather_case.py`(6건, 가짜 모델·가짜 웹): 맞은 쪽(1번·인용 1개) 통과, **틀린 쪽(웹 6번, 인용 5개)은 두 검사 모두 적발**, 각 검사가 자기 초과만 잡는지.
- 틀린 구현 5가지(열람 상한 6, 인용 상한 5, 형식 맞는 인용만 셈, web_search를 셈, 인용 수 무시)를 넣어 보니 모두 시험이 적발했다. 되돌린 뒤 `git status`는 의도한 변경만 남음.
- **바꾼 기존 시험 1곳**: `tests/test_eval_core_set.py::test_core_set_leaves_the_long_cases_to_the_monthly_run`의 `len(core) == 13`을 `14`로. 이유: 핵심 세트가 13건에서 14건이 됨. 같은 이유로 `evals/phase1/README.md`의 "13건→14건", "15건→16건"(문서)을 고쳤다.
- **실제 모델·실제 웹은 호출하지 않았다.** F1을 실제 모델로 돌리는 것은 사용자가 "실행해"라고 하고 비용 상한을 줄 때까지 하지 않는다(예상 비용은 건당 약 0.2 USD 추정값이며 확정 수치가 아님).

- **바꾼 기존 시험 2곳(지침 길이 상한)**: `tests/test_research_rules.py::test_system_prompt_stays_small`, `tests/test_2f24_run_efficiency.py::test_system_prompt_length_within_limit_and_has_new_rules`의 상한 4,700자를 4,900자로. 이유: 지시하신 문장 한 줄(약 175자)을 더하자 4,794자가 되어 상한을 넘음. 이 지침은 매 호출에 실리므로 호출마다 입력이 약 60토큰 늘어난다(대략 추정, 캐시되면 더 싸다). 상한 값만 바꿨고 다른 단언은 그대로.

## 사용자 편의 영향
- 지침 한 줄은 모든 대화에 들어가는 시스템 지침이므로, 날씨·시세 같은 질문에서 웹을 덜 열어 빠르고 싸지는 쪽으로 바뀐다. 사용자가 비교를 원하면 더 연다. 실제 효과(웹 열람 수·인용 수 감소)는 아직 **측정하지 못했다**: 가짜 모델 시험은 판정 코드만 확인한다.
- 핵심 세트가 한 건 늘어 실모델 평가를 돌릴 때 건당 비용 추정만큼 늘어난다.

## 시험을 돌린 횟수
로컬 전체 시험 1번(올리기 전: 4634 통과, 지침 길이 상한 시험 2건 실패 → 상한을 고치고 그 두 파일만 다시 돌려 23건 통과), 관련 시험만 여러 번, 틀린 구현 확인은 새로 만든 판정 코드에만(5가지), 수동 전체 실행(workflow_dispatch) 0번, 실제 모델 호출 0번.
