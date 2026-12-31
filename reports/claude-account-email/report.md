# Claude 공급자: 계정 이메일 안내

## 한 줄 결론
`claude -p`는 구독 로그인 계정의 이메일을 모델 문맥에 넣고 CLI 설정으로 끌 수 없어, 시스템 글에 "사용자의 보내는·받는 주소로 가정하지 말라"는 안내를 넣었다. 안내가 모델 행동을 바꾸는지는 실모델로 확인하지 않았다.

## 확인 방법 (모델 호출 없음)
`claude` 2.1.353. 합성 계정(임시 `CLAUDE_CONFIG_DIR`)과 가짜 토큰으로 `ANTHROPIC_BASE_URL`을 127.0.0.1에 돌려, 나가려는 요청 본문에 합성 이메일이 있는지 봤다.

| 설정 | 요청에 이메일 |
|---|---|
| 어부바가 쓰는 인자 그대로 | 있음 |
| `--settings '{"includeGitInstructions":false}'`, `--setting-sources ''` | 있음 |
| `--exclude-dynamic-system-prompt-sections`, `--system-prompt-snapshot off` | 있음 |
| `CLAUDE_CODE_DISABLE_CLAUDE_MDS`, `CLAUDE_CODE_DISABLE_ATTACHMENTS`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` | 있음 |
| `CLAUDE_CODE_SIMPLE_SYSTEM_PROMPT`, `IS_DEMO`, `CLAUDE_CODE_USER_EMAIL`(빈 값·다른 값) | 있음 |
| `--bare`, `CLAUDE_CODE_SIMPLE` | 요청이 나가지 않음(구독 로그인을 읽지 않아 쓸 수 없음) |

공식 문서(settings, env-vars, cli-reference)에서도 끄는 옵션을 찾지 못했다(일부는 요약으로만 읽음).

## 결정한 것
- 안내는 도구가 있든 없든 시스템 글에 넣는다. 사용자 조작은 늘지 않는다. 주소를 모르면 모델이 물을 수 있다.
- CLI의 날짜 줄은 이번 범위가 아니다.

## 시험
- `tests/test_claude_provider.py`: 59개 통과(새 시험 1개 포함). `ruff check .` 통과.
- 전체 시험: 로컬 1번, `pytest -q -n auto` 9003개 통과, 5개 건너뜀, 5개 xfail.
- 수동 전체 실행 0번, 실제 모델 호출 0번.

## 충돌과 한계
- 안내는 부탁일 뿐이라 모델이 이메일을 쓰지 않는다는 보장이 없다. 발송 도구는 그대로 승인 카드를 거친다.
- PR 357이 같은 파일을 고친다.
