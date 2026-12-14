# ohbuba

OhBuba(오부바)는 리드 에이전트 하나가 도구 루프를 돌며 일하는 개인용 에이전트입니다. 모델은 다음 행동을 정하고, 도구 실행·정책 검사·한도·완료 판정은 코드가 맡습니다. 현재는 1단계("혼자 일하는 리드")를 단계별로 구현하는 중이며, 설계와 구현 지시서는 `docs/`에 있습니다. 파이썬 3.11 이상이 필요하고 API 키는 환경변수 `XAI_API_KEY`로만 받습니다.

```bash
pip install -e ".[dev]"
ohbuba run "README.md를 읽고 한 줄로 요약해 줘"
```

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
