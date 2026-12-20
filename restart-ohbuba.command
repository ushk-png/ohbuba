#!/bin/bash
# 켜져 있는 오부바(웹)를 끄고 다시 켠다. 오부바가 아닌 프로그램이 그 포트를 쓰고 있으면 건드리지 않는다.
PORT=8765
DIR="$(cd "$(dirname "$0")" && pwd)"
URL="http://127.0.0.1:$PORT/"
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
