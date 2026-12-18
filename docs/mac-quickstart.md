# 맥에서 처음부터 끝까지 따라 하기

직접 한 번 따라 해 보는 체크리스트입니다. 각 항목은 **명령 → 기대 결과** 순서이고, 결과가 다르면 그 줄에서 멈추고 알려 주세요.
준비물: Python 3.11 이상(Homebrew 등), 인터넷, xAI 계정, (3번만) Telegram 앱과 BotFather에서 만든 봇 토큰.
모두 사용자 계정 안에서만 동작하고 sudo는 필요 없습니다. 프로젝트 폴더는 `~/Project/ohbuba`라고 가정합니다.

## 1. 설치 → `ohbuba dev` → 웹 접속 → 질문 → 응답
1. `cd ~/Project/ohbuba && scripts/dev-setup.sh`
   → 마지막에 `점검 N개, 실패 0개`(점검 개수는 설정에 따라 다름), "편집 모드 확인: … 소스를 직접 씁니다".
2. `source .venv/bin/activate && ohbuba login`
   → 브라우저로 xAI 로그인, 끝나면 로그인 완료 안내(로그인 화면은 직접 입력하세요).
3. `mkdir -p ~/work/ohbuba-try && cd ~/work/ohbuba-try && ohbuba dev`
   → `[dev] 파일을 고치면 자동으로 다시 시작합니다` 다음에 `http://127.0.0.1:포트/` 주소가 나오고 브라우저가 자동으로 열린다.
4. 자동으로 열리지 않으면 그 주소를 브라우저에서 연다. 따로 입력할 것은 없다. 주소 안에 한 번 쓰는 열쇠가 들어 있어, 처음 연 브라우저만 들어간다. → 채팅 화면이 열린다.
5. "현재 폴더에 파일이 뭐 있어?"라고 묻는다. → 답이 스트리밍으로 나오고 도구 사용이 표시된다.
6. 같은 주소를 새 탭에서 다시 열어 본다. → 거부된다(열쇠는 한 번만 쓴다). 다른 브라우저는 `ohbuba service status`나 다시 시작으로 새 주소를 받는다.

## 2. 소스 한 줄 수정 → 자동 재시작 → 반영
1. `ohbuba dev`를 켜 둔 채 다른 터미널에서
   `sed -i "" 's/웹 화면이 켜졌습니다/웹 화면이 켜졌습니다(시험)/' ~/Project/ohbuba/src/ohbuba/gateway/web/run.py`
   → 1~2초 뒤 `[dev] 변경됨: … → 다시 시작합니다`와 새 문구(시험)가 출력된다.
2. 브라우저를 새로고침한다. → 다시 로그인하지 않고 이어진다(새 접속 주소는 필요 없음).
3. 되돌린다: `cd ~/Project/ohbuba && git checkout src/ohbuba/gateway/web/run.py` → 다시 한 번 자동 재시작.
4. (선택) 채팅에서 일을 시켜 두고 파일을 고친다. → 재시작 뒤 화면에 "중단되었습니다" 안내가 남는다.

## 3. 웹 [연결]에서 Telegram 연결 → 폰에서 메시지 → 응답 → 승인 카드
1. 웹 화면 오른쪽 위 **설정 → 연결**을 연다. → 웹 화면 "연결됨", Telegram "설정 필요".
2. 1단계: 봇 토큰을 칸에 붙여 넣고 **토큰 저장**. → "봇 이름"만 표시, 저장 후 토큰은 앞 4글자만 보인다. (맥 키체인 접근 허용 창이 뜨면 **항상 허용**. 허용 창의 암호는 맥 로그인 암호이고 직접 입력하세요.)
3. 2단계: **페어링 시작**. → 6자리 코드, "폰에서 열기" 링크, QR, 남은 시간(5분). 폰에서 봇을 열고 코드를 보낸다(3번 틀리면 무효).
4. 3단계: 화면에 "연결됨"과 허용 사용자가 나타난다.
5. 폰에서 "README.md 첫 줄 읽어 줘"를 보낸다. → 폰에 응답이 오고 웹 화면에도 같은 대화가 보인다.
6. 폰에서 "notes.txt 파일을 만들고 hello라고 써 줘"를 보낸다. → 폰에 **승인 카드**(허용/거부 버튼)가 오고, 허용을 누르기 전에는 파일이 없다. 허용하면 만들어진다.
7. **점검** 버튼. → 항목별 통과/경고, 비밀 값은 보이지 않는다.
8. **다시 켜기**. → "다시 시작을 요청했습니다", 잠시 뒤 화면이 다시 연결되고 Telegram은 연결됨 그대로다.

## 4. 서비스 설치 → 재시작으로 반영
`ohbuba dev`는 Ctrl+C로 끈 뒤 진행합니다.
1. `cd ~/work/ohbuba-try && ohbuba service install` → "자동 시작: 꺼짐", 키체인 안내.
2. `ohbuba service start && ohbuba service status`
   → `상태: running (pid …)`, 접속 주소(한 번 쓰는 열쇠가 든 주소, 따로 입력할 것은 없음). 열면 채팅 화면.
3. 소스를 한 줄 고친 뒤(2번의 `sed`) `ohbuba service restart`
   → 몇 초 뒤 새 pid. 새로고침해도 다시 로그인하지 않고, 변경이 반영된다.
4. 웹 설정 **다시 켜기** 버튼도 같은 효과(서비스 모드)인지 눌러 본다. → pid가 바뀐다.
5. `ohbuba service logs -n 20` → 접속 토큰은 `[비밀]`로 가려져 있다. 파일: `~/.ohbuba/logs/ohbuba.log`(5MB×3).

## 5. 연결 해제와 uninstall 뒤 깨끗한지 확인
1. 설정 → 연결 → **Telegram 연결 해제**(확인창에서 확인). → Telegram "설정 필요", 폰의 기존 대화는 더 이상 응답하지 않는다.
2. `ohbuba service stop && ohbuba service uninstall`
3. `ls ~/Library/LaunchAgents | grep ohbuba` → 아무것도 안 나온다.
4. `launchctl print gui/$(id -u)/com.ohbuba.agent` → "Could not find service".
5. `ls ~/.ohbuba` → 설정과 대화 기록은 남고, `logs/`, `web-sessions.json`, 접속 주소 파일은 없다.
6. (선택) 키체인 접근 앱에서 `ohbuba` 항목이 없다. 완전히 지우려면 `rm -r ~/.ohbuba`와 `rm -r ~/Project/ohbuba/.venv`.

막히면: `ohbuba doctor`로 점검하고, 8765번 포트가 쓰이면 화면에 누가 쓰는지 안내하며 다른 빈 포트로 켭니다(다른 프로그램을 끄지 않습니다).
