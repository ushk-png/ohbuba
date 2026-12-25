#!/bin/bash
# 새 커밋이 있으면 git pull(fast-forward만) 한 뒤, 켜져 있는 오부바(웹)를 끄고 다시 켠다. 오부바가 아닌 프로그램이 그 포트를 쓰고 있으면 건드리지 않는다.
PORT=8765
DIR="$(cd "$(dirname "$0")" && pwd)"
URL="http://127.0.0.1:$PORT/"
# 이 파일이 pull로 바뀌어도 실행 중인 내용이 꼬이지 않도록, 아래 전체를 함수로 먼저 읽어 둔다.
main() {
  # 끄기 전에 최신 코드를 받는다(조건이 안 맞으면 받지 않고 이유를 알린 뒤 지금 코드로 다시 켠다). 작업을 버리는 git 명령은 쓰지 않는다.
  update_code() {
    cd "$DIR" || return
    local branch changed new
    branch=$(git rev-parse --abbrev-ref HEAD 2>/dev/null) || { echo "[코드 갱신] git 저장소가 아니라 받지 않았습니다."; return; }
    [ "$branch" = "main" ] || { echo "[코드 갱신] 현재 브랜치가 main이 아니라 받지 않았습니다. (현재: $branch)"; return; }
    [ -z "$(git status --porcelain --untracked-files=no)" ] || { echo "[코드 갱신] 커밋하지 않은 변경이 있어 받지 않았습니다."; return; }
    git fetch -q origin main 2>/dev/null || { echo "[코드 갱신] 서버에 연결하지 못해 받지 않았습니다."; return; }
    new=$(git rev-list --count HEAD..origin/main 2>/dev/null)
    [ "${new:-0}" -gt 0 ] || { echo "[코드 갱신] 새 커밋이 없습니다."; return; }
    changed=$(git diff --name-only HEAD origin/main -- pyproject.toml)
    # 새로 받을 파일과 이름·내용이 같은 추적 안 된 로컬 파일은 받는 쪽이 대신하므로 치운다(내용이 다르면 건드리지 않는다)
    git diff --name-only --diff-filter=A HEAD origin/main | while IFS= read -r f; do
      if [ -f "$f" ] && ! git ls-files --error-unmatch -- "$f" >/dev/null 2>&1 && git show "origin/main:$f" | cmp -s - "$f"; then
        rm -- "$f" && echo "[코드 갱신] 내용이 같은 로컬 파일을 받은 파일로 바꿉니다: $f"
      fi
    done
    git pull -q --ff-only origin main 2>/dev/null || { echo "[코드 갱신] 받지 못했습니다(이어 붙일 수 없거나 같은 이름의 다른 로컬 파일이 있음). 지금 코드로 켭니다."; return; }
    echo "[코드 갱신] 새 커밋 ${new}개를 받았습니다. 지금 위치: $(git rev-parse --short HEAD)"
    if [ -n "$changed" ]; then
      echo "[코드 갱신] pyproject.toml이 바뀌어 설치를 다시 합니다: .venv/bin/python -m pip install -e ."
      .venv/bin/python -m pip install -q -e . || echo "[코드 갱신] 설치에 실패했습니다. 지금 코드로 다시 켜지만 동작하지 않으면 위 명령을 직접 실행하세요."
    fi
  }
  update_code
  PID=$(lsof -nP -iTCP:$PORT -sTCP:LISTEN -t 2>/dev/null | head -1)
  if [ -n "$PID" ]; then
    if ps -p "$PID" -o command= | grep -q "ohbuba"; then
      echo "켜져 있는 오부바를 끕니다. (진행 중이던 작업은 중단됩니다)"
      kill "$PID"
      for i in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$PID" 2>/dev/null || break; sleep 1; done
      kill -0 "$PID" 2>/dev/null && { echo "끄지 못했습니다. 이 창을 닫고 다시 시도하세요."; read -n 1 -s -r; exit 1; }
    else
      echo "포트 $PORT를 오부바가 아닌 프로그램이 쓰고 있어 건드리지 않았습니다."; read -n 1 -s -r; exit 1
    fi
  fi
  cd "$DIR" || { echo "폴더를 찾을 수 없습니다: $DIR"; read -n 1 -s -r; exit 1; }
  echo "오부바를 켭니다. 크롬 주소창에 $URL 을 입력하세요. (끄려면 Ctrl+C)"
  exec .venv/bin/ohbuba web --port $PORT
}
main "$@"; exit $?
