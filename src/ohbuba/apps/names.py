"""외부 앱 기능의 이름표. 화면·명령·폴더·도구 이름은 모두 여기 값을 읽는다(이름을 바꾸려면 이 파일만 고친다)."""

LABEL = "외부 앱"  # 화면·문서·카드에 보이는 기능 이름
COMMAND = "/외부앱"  # 대화 명령
TOOL_PREFIX = "app_"  # 모델에게 보이는 도구 이름: app_<앱>_<도구>
HOME_DIR = "apps"  # ~/.ohbuba/apps/<앱>/
META_FILE = "app.yaml"  # 앱 설명 파일
KEY_PREFIX = "ohapp_"  # 릴레이 임시 키 앞글자
QUIET_PREFIX = "quiet:"  # 도구 검토 카드의 "묻지 않음" 확인 상자 값 앞글자(뒤는 도구 이름)
