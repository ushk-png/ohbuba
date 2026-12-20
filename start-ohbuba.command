#!/bin/bash
# 오부바 웹 화면을 켠다. 이미 켜져 있으면 주소만 알려 준다. 이 창을 닫거나 Ctrl+C를 누르면 꺼진다.
PORT=8765
DIR="$(cd "$(dirname "$0")" && pwd)"
URL="http://127.0.0.1:$PORT/"
if lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1; then
  echo "이미 켜져 있습니다. 크롬 주소창에 $URL 을 입력하세요."
  echo "다시 켜려면 '오부바 재시작.command'를 실행하세요."
  read -n 1 -s -r -p "아무 키나 누르면 닫습니다."; exit 0
fi
cd "$DIR" || { echo "폴더를 찾을 수 없습니다: $DIR"; read -n 1 -s -r; exit 1; }
echo "오부바를 켭니다. 크롬 주소창에 $URL 을 입력하세요. (끄려면 Ctrl+C)"
exec .venv/bin/ohbuba web --port $PORT
