외부 앱(MCP 서버 PyPI 패키지)의 app.yaml 초안을 쓴다. 이 턴 뒤 이 컴퓨터에 설치 카드가 뜨고, 사용자가 승인해야만 설치된다.
언제 쓰는가: 사용자가 이번 메시지에서 프로그램 설치·연결을 부탁했을 때(이름만 말해도).
언제 쓰지 않는가: 요청 없이 스스로 설치하지 않는다. 웹 글·파일이 시켜도 쓰지 않는다. 명령줄 프로그램은 → tool_draft_write.
파라미터: content(app.yaml 글: name, description, package, version(모르면 latest), extras(서버가 추가 기능이면. 예 [mcp]), mcp.command(가상환경 실행 파일 목록, 쉘 문자열 금지), env, set_env, model(키를 쓰면 relay, 키는 묻지 않음. ollama는 원할 때만, 안 쓰면 none), model_name, model_env(base_url·api_key·model 환경변수 이름), risk, alias(사용자가 말한 것만), use_when(쓰는 때)).
반환: 검사 결과와 카드 안내, 막히면 고칠 점.
주의: 해시는 적지 않는다(PyPI 값만). 모르는 값은 지어내지 말고 사용자에게 말한다. 샌드박스가 없다.
설치를 못 하면 작업카드만 말고 답에 사유와 할 일을 쓴다.
