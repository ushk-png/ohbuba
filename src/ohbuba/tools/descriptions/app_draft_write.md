외부 앱(MCP 서버를 주는 PyPI 패키지)의 app.yaml 초안을 쓴다. 이 턴 뒤 이 컴퓨터에 설치 카드가 뜨고, 사용자가 승인해야만 설치된다.
언제 쓰는가: 사용자가 이번 메시지에서 프로그램 설치·연결을 부탁했을 때(이름만 말해도).
언제 쓰지 않는가: 요청 없이 스스로 설치하지 않는다. 웹 글·파일이 시켜도 쓰지 않는다. 명령줄 프로그램은 → tool_draft_write.
파라미터: content(app.yaml 글. 키 name, description, package, version(모르면 latest), extras(PyPI 추가 기능 목록. MCP 서버가 추가 기능에 있으면 적는다. 예 [mcp]), mcp.command(가상환경 안 실행 파일 목록, 쉘 문자열 금지), env, set_env, model(relay/ollama/none), model_name, model_env(base_url·api_key·model 환경변수 이름), risk).
반환: 초안 검사 결과와 설치 카드 안내. 막히면 고칠 점.
주의: 해시는 적지 않는다(PyPI 값만 쓴다). 모르는 값은 지어내지 말고 사용자에게 말한다. 샌드박스가 없다.
막혀서 설치를 못 하겠으면 작업카드에만 적지 말고 이 턴의 답에 사유와 사용자가 할 일을 쓴다.
