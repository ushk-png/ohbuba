# 2F-54 PR 4 보고서: 카드·진행·알림의 대화 표시와 대화별 중지

## 한 줄 결론
카드·진행·알림이 어느 대화의 것인지 코드가 표시를 붙이도록 했다. 표시는 **대화가 둘 이상일 때만** 나오고(텔레그램 앞머리는 **일하는 대화가 둘 이상일 때만**), 한 대화뿐인 지금은 카드와 화면이 이전과 같다. 진행 이벤트에는 `conversation_id`가 들어가고, 웹은 보고 있는 대화의 진행만 본문에 보인다. 중지는 대화별이어서 한 대화의 중지가 다른 대화의 카드·대기열·실행에 영향을 주지 않는다. 기존 시험은 하나도 바꾸지 않았다. 상한 2는 여전히 켜지 않았고, 두 대화가 같이 있는 상황은 시험에서 `register_conversation`으로 직접 만들어 확인했다.

## 바꾼 것
| 위치 | 내용 |
|---|---|
| `gateway/labels.py`(새) | `conversation_label(제목, 대화 번호)`: 제목 앞 12자, 제목이 없으면 번호 앞 6자 |
| `gateway/base.py` | `ApprovalView`에 `conversation_label`, `conversation_id`(기본 빈 값) |
| `gateway/hub.py` | 대화별 작업 상태 조회(`_state_for`, `register_conversation`)와 작업 스레드가 자기 대화를 묶는 방식, `conversation_label()`(대화가 하나면 빈 값), `running_prefix()`(일하는 대화가 둘 이상일 때만), 진행 이벤트와 PROGRESS 알림에 `conversation_id`, 원격 채널의 진행·답 앞에 대화 표시, `present()`가 카드를 띄운 대화의 상태로 중지를 본다, `request_stop(conversation_id=)`가 그 대화의 상태와 대기열만 건드림 |
| `gateway/web/adapter.py` | 카드 항목에 `conversation_label`·`conversation_id`(값이 있을 때만), 다른 대화의 진행은 본문에 안 보임(`viewed_conversation`), `close_pending_cards(conversation_id=)` |
| `gateway/web/server.py` | `/stop`이 보고 있는 대화(또는 요청에 담긴 `conversation_id`)만 멈추고 멈춘 대화 이름(`stopped`)을 답한다 |
| `gateway/web/static/app.js` | 카드 맨 위에 "대화: …" 한 줄(값이 있을 때만) |
| `gateway/telegram/adapter.py`, `channel_commands.py` | 카드 글 맨 앞 `[대화: …]`(값이 있을 때만), `/stop` 답에 "(멈춘 대화: …)"(대화가 둘 이상일 때만) |
| `kernel/loop.py`, `cli.py` | `conversation_title()`, 게이트웨이가 커널의 활성 대화·대화 목록·제목을 알도록 연결 |
| `reports/concurrent-conv/preview.html` | 가짜 데이터만 든 정적 미리보기(밝은/어두운/좁은 화면, 인라인 SVG 아이콘 하나) |

카드 수·승인 단계·응답이 카드 번호로만 적용되는 방식은 바꾸지 않았다. 승인 판정 경로(`safety/decision.py`)와 `kernel/exit.py:finish()`는 건드리지 않았다.

## 통과 기준
| 기준 | 결과 | 확인 |
|---|---|---|
| 상한 1에서 기존 시험 불변(표시는 숨김) | 통과 | `pytest -q -n auto` 4273 통과·3 건너뜀, 기존 시험 수정 0개 |
| 표시 규칙(제목 앞 12자, 없으면 짧은 번호, 하나면 숨김) | 통과 | `test_label_is_the_first_12_chars_...`, `test_label_is_hidden_with_one_conversation_and_shown_with_two`, `test_card_view_has_no_label_with_one_conversation_and_web_card_omits_the_key` |
| 카드 2장 교차(서로 다른 대화의 카드 답이 섞이지 않음) | 통과 | `test_two_cards_from_two_conversations_cross_without_mixing` |
| 중지 교차(한 대화 중지가 다른 대화의 카드·대기열에 영향 없음) | 통과 | `test_stop_in_one_conversation_leaves_the_other_running_and_its_card_pending` |
| 진행에 `conversation_id`, 웹은 보고 있는 대화만 | 통과 | `test_progress_carries_conversation_id_and_web_shows_only_the_viewed_conversation`, `test_web_close_pending_cards_closes_only_that_conversations_cards` |
| 텔레그램 앞머리는 일하는 대화가 둘 이상일 때만 | 통과 | `test_remote_messages_get_a_prefix_only_when_two_or_more_conversations_are_running` |
| 정적 미리보기 | 확인 | 브라우저 창에서 밝은/어두운/좁은 화면 3개가 그려지는 것을 직접 봄 |

## 시험 결과
`ruff check .` 통과, `pytest -q -n auto` 전체 통과(새 시험 9개). **못 돌린 것**: 실제 서버를 띄운 웹 화면에서 카드의 "대화:" 줄과 `/stop` 답을 눈으로 확인(상한 1이라 표시가 숨겨져 볼 수 없고, 두 번째 대화를 실제로 만들 수 없음), 텔레그램 `/stop` 답의 이름 붙임을 직접 부르는 시험(명령 함수가 내부 함수라 `conversation_label()`만 시험했고 문장 붙임은 못 돌림), 두 대화가 서로 다른 스레드에서 실제로 일하는 경로(PR 8).

## 결정한 것·사용자 영향
- 한 대화만 있는 지금은 카드·진행·중지 답이 이전과 같다. 사용자가 할 일은 늘지 않는다.
- 지시서는 중지할 때 "무엇을 멈췄는지 대화 이름을 보인다"고 했지만, 한 대화뿐일 때 이름을 붙이면 카드와 달리 늘 보이게 돼 불필요하다. **대화가 둘 이상일 때만 이름을 붙이는 것으로 했다**(카드와 같은 규칙). 지시서와 다르게 읽을 여지가 있어 사용자 확인이 필요하다. 바꾸려면 `conversation_label()` 호출 한 줄을 바꾸면 된다.
- 진행 알림의 `conversation_id`는 웹 화면과 텔레그램 앞머리가 쓰고, 다른 어댑터가 읽는 곳은 아직 없다.
- 새 설정·저장 형식·의존성 없음.

## 충돌과 한계
- 작업 처리 스레드가 자기 대화를 묶는 방식은 `run_pending` 안에서만 쓴다. 승인 카드를 답하는 쪽(`respond`)은 카드 번호로 찾으므로 영향이 없다. 두 대화가 실제로 동시에 일하는 PR 8에서 허브의 나머지 필드(`last_*` 등)가 정말 대화별인지 다시 확인한다.
- 죽은 코드 보고: 없음.

## 다음 단계
PR 6(`feat/conv-restore`, 정지 스냅샷 복원). PR 6·PR 8 시험 목록에 worktree 생성과 정지 스냅샷 이어가기 확인을 넣어야 한다(사용자 지시). 사용자가 "다음"이라고 하면 시작한다.
