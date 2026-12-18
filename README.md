# ohbuba

OhBuba(오부바)는 리드 에이전트 하나가 도구 루프를 돌며 일하는 개인용 에이전트입니다. 모델은 다음 행동을 정하고, 도구 실행·정책 검사·한도·완료 판정은 코드가 맡습니다. 웹 화면, CLI, Telegram으로 말을 걸 수 있고, 파일 작업·예약 실행·기억·대화 기록을 씁니다. 파이썬 3.11 이상이 필요하고, 모델(xAI)은 `ohbuba login`으로 한 번 로그인해서 씁니다(API 키를 따로 넣지 않습니다).

```bash
pip install -e ".[dev]"
ohbuba login                  # xAI 로그인(처음 한 번)
ohbuba doctor                 # 설정과 기록 파일 점검
ohbuba run "README.md를 읽고 한 줄로 요약해 줘"
```

채팅에서 `/도움말`을 치면 쓸 수 있는 명령 목록이 나옵니다. 설치한 버전은 `ohbuba --version`으로 봅니다.

지금은 이 저장소에서 설치합니다. PyPI의 `ohbuba`(0.0.1)는 이름만 잡아 둔 자리표시 패키지라 `pip install ohbuba`로는 쓸 수 없습니다.

## 맥에서 바로 쓰기(설치, 개발 실행, 서비스)

```bash
scripts/dev-setup.sh          # 가상환경(.venv) 만들기 + 편집 모드 설치 + 점검(sudo 없음, 여러 번 실행해도 안전)
source .venv/bin/activate
ohbuba login                  # xAI 로그인(처음 한 번)
ohbuba dev                    # 웹+Telegram 실행. 소스를 고치면 1초 안에 묶어서 자동 재시작
ohbuba run                    # 자동 재시작 없이 실행(평소용). `ohbuba run "메시지"`는 한 번 처리하고 끝
ohbuba service install        # 백그라운드 서비스(LaunchAgent). start | stop | restart | status | logs | uninstall
```

편집 모드 확인(한 줄): `python -c "import ohbuba; print(ohbuba.__file__)"`가 이 저장소의 `src/ohbuba/…`를 가리키면 소스를 고친 뒤 재설치 없이 다음 실행부터 반영됩니다. 서비스로 쓸 때는 `ohbuba service restart`가 반영하는 가장 쉬운 방법입니다.

## 데이터는 어디에 있나

설정, 기록, 기억, 승인 규칙, 로그인 정보는 모두 `~/.ohbuba` 폴더에 있습니다(환경변수 `OHBUBA_HOME`으로 바꿀 수 있습니다). 대화 기록은 그 안의 `state.db`입니다.

- 백업: OhBuba를 모두 끈 뒤 `~/.ohbuba` 폴더를 통째로 복사합니다. 켜 둔 채 `state.db`만 복사하면 비어 있을 수 있습니다. 자세한 방법은 `docs/history.md`의 "백업"에 있습니다.
- 지우기: 서비스로 썼다면 `ohbuba service uninstall`을 먼저 하고, `~/.ohbuba` 폴더를 지웁니다. 로그인 정보도 함께 지워집니다.

## 문서

- 사용 안내: `docs/mac-quickstart.md`(맥 설치), `docs/history.md`(대화 기록, 삭제, 백업), `docs/approvals.md`(승인과 한도), `docs/skills.md`(스킬), `docs/tools.md`(사용자 도구)
- 설계와 구현 지시서: `docs/OhBuba-design-*.md`, `docs/OhBuba-channels-*.md`, `docs/OhBuba-impl-*.md`
- 백그라운드 서비스(`ohbuba service`)는 지금 macOS에서만 됩니다.
