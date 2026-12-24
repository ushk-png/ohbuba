# 2F-50 PR-3 보고서: 기본 설정 화면 8개와 고급 검색 (Rev 2.73)

## 한 줄 결론
첫 설정 화면은 8개만 보이고, 나머지 설정은 접힌 "고급 설정"과 검색(이름·설명·키)으로 모두 찾을 수 있다. 지운 설정은 0개이고, 보안 성격 설정은 확인 카드 한 장을 거쳐야 바뀌고, 한도류는 바로 바뀌며 [원래대로]가 있다.

## 통과 기준
| 기준 | 결과 | 확인한 시험 |
|---|---|---|
| 기본 화면 정확히 8개, 이름과 뜻 한 줄 | 통과 | `test_first_screen_lists_exactly_the_eight_basic_items`, `test_meaning_sentences_for_the_basic_items` |
| 숨은 설정 전부 고급에서 검색됨(개수 일치) | 통과(화면 코드 기준) | `test_advanced_section_lists_every_other_setting_once_in_groups`(기본 8 + 화면에서 뺀 3 + 고급 170 = 181) |
| 지운 설정 0개 | 통과 | `test_classification_matches_the_inventory_table_and_loses_no_setting`(스키마 181개 = 표 181개) |
| 고정 항목은 값 변경 요청을 거절 | 통과 | `test_fixed_setting_change_is_refused_even_with_a_valid_value`, HTTP 시험 |
| 보안 성격은 확인 카드 없이 안 바뀜, 확인 뒤 바뀜, 감사 기록 | 통과 | `test_security_setting_needs_the_confirm_card_*`, `test_fixed_security_and_limit_over_http_with_audit_rows` |
| 한도류는 바로 바뀌고 되돌리기 가능(시간 제한 없음) | 통과 | `test_limit_setting_changes_immediately_*` |
| 지금 바꿀 수 있던 것이 못 바뀌게 되지 않음 | 통과 | `test_every_setting_that_was_changeable_on_the_old_screen_is_still_changeable`(ui.*는 브라우저 저장이라 제외) |
| 키보드 접근, 움직임 없음, 200개 검색 | 부분 | 확인 카드에 `role=group`·초점 이동, 새 CSS에 animation 없음, 200개 검색 시험 통과. **실제 브라우저에서 Tab 이동은 못 해 봄** |

## 시험 결과
`tests/test_settings_basic_screen.py` 33개 통과. 전체: `ruff check .` 통과, `pytest -q -n auto` 4087 통과·3 건너뜀(Windows 전용 등), 실패 0. 지시서가 말한 "첫 화면 7개 빠짐"이 아니라 실제 빠진 항목은 위 "바뀐 동작"에 적었다.

## 결정한 것
- **분류의 근거**: 2F-48 표 A의 "제안" 열(기본 8 / 한도류 23 / 일반 고급 46 / 보안 104). 시험이 표와 `settings_view.py` 목록이 같은지 비교한다. 표에 없는 새 설정은 보안으로 다룬다.
- **고정 4개**(코드에서 읽는 곳을 못 찾은 것, 지우지 않고 기본값 표시): `approvals.auto.keep_across_restart`, `approvals.auto.confirm_by_speech`, `approvals.wait_counts_toward_run_limit`, `memory.index_tool_output`. 이전 화면에서 바꿀 수 있던 항목은 없다(전부 고급 접힘 안에 있었음). 보고서의 "죽어 보임" 10개 중 나머지 6개는 스키마에 없고 코드 기본값에만 있어 화면에 나오지 않는다.
- **기본 8개**: 승인 방식, 하루 예산, 한 번 작업 최대 시간, 한 번 작업 비용 한도, 한도에 닿을 때, 기억 저장, 화면 색, Telegram 연결(값 줄 7개 + 연결 카드 1개).
- **이름이 없는 고급 항목**: 화면 이름이 없으면 코드의 한 줄 설명(스키마 description)과 키 이름을 보인다. 이름 사전에 없는 항목 수는 실제 화면 실행으로 세지 못했다(못 셈).
- **확인 카드**: 서버가 값 검증 후 바꾸기 전·후를 계산해 카드를 만들고, 화면은 카드 번호만 보낸다(`/api/config/confirm`). 카드는 10분 뒤 사라지고, 그 사이 값이 바뀌었으면 적용하지 않는다. 보안 변경은 [원래대로]가 없다(다시 바꾸려면 카드를 거침).
- **함께 보낸 변경**: 보안 항목이 섞여 있으면 전부 카드 뒤로 미룬다(일부만 적용되는 일 없음).
- **새 쓰기 길**: `/api/config/confirm`, `/api/config/cancel`, `/api/config/undo`는 이 컴퓨터 + 세션 + CSRF 확인(`CSRF_POST_PATHS`)을 거친다. 모델·도구는 이 길을 쓰지 않는다.
- **새 감사 종류**: `setting_change`(상세: `키: 전 -> 후 | 채널: web | 누른 사람: 사용자 단추 / 사용자 확인 카드 / 되돌리기`). 저장 형식(state.db, config 파일, 키 이름) 변경은 없다.
- **기존 시험 수정(약화 아님)**: `test_plan_check_setting_paths`는 `supervisor.plan_check.enabled`가 보안 항목이 되어 "카드만 오고 안 바뀜 → 확인 → 바뀜"을 확인하도록 바꿨고, `test_beginner_web`의 개수 범위(10~16)는 정확히 8로 바꿨다. 검색창 CSS는 `.tv .tv-input` 규칙을 건드리지 않고 같은 값을 `.set-search`에 복사했다.
- **사용자 편의 영향**: 첫 화면에서 볼 것은 15개 → 8개로 줄었다. 보안 성격 항목에만 확인 한 번이 늘었고(이전엔 확인 없이 저장), 한도류는 확인 없이 [원래대로]로 되돌린다.
- **바뀐 동작**: 첫 화면에서 빠진 항목(`memory.enabled`, `attachments.enabled`, `skills.enabled`, `skills.tools_enabled`, `apps.enabled`, `schedule.enabled`, `ui.font_size`, `ui.enter_to_send`)은 고급 설정 안의 묶음에서 그대로 바꿀 수 있다(`ui.*` 제외 서버 길 시험 통과). 이 중 `skills.enabled`, `schedule.enabled` 등 보안 항목은 확인 카드를 거친다.

## 측정
- 검색 200개 항목 × 50회: 시험 기준 1초 이내(시험에서 7ms).
- 전체 시험 실행 약 50초(25분 한도 이내).

## 충돌과 한계
- 실제 브라우저에서 화면을 직접 눌러 보지 못했다. 미리보기(`reports/settings-simplify/preview.html`, 가짜 자료, 밝게/어둡게/좁게)는 브라우저 창에서 밝은 화면만 눈으로 확인했다. 어두운 화면·좁은 화면은 CSS 변수와 같은 규칙을 쓰지만 눈으로 못 봤다.
- 화면 코드의 개수 시험은 가짜 DOM에서 `appendAdvanced`를 돌린 것이다. 실제 `renderSettings` 전체는 돌리지 못했다.
- 최근 변경(되돌리기 목록)은 서버 메모리에만 있다. 서버를 다시 켜면 [원래대로] 목록이 사라진다(저장 형식을 바꾸지 않기 위함). 감사 기록은 남는다.
- 화면 모양(`ui.*`)은 이 브라우저에만 저장되어 서버 감사 기록과 [원래대로] 대상이 아니다.
- 기본값으로 가는 [기본값으로] 단추는 보안 항목이면 확인 카드를 거친다.
- 다음 지시: "말로 조정"(한도류를 대화로 조정)은 이 PR 범위 밖이다.

## 다음 단계
2F-50 PR 3개가 끝났다. 병합은 사용자가 한다. "말로 조정" 지시서를 기다린다.
