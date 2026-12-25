#!/bin/bash
# 켜져 있는 오부바(웹)를 끈다. 안 켜져 있으면 그렇다고 알려 준다. 오부바가 아닌 프로그램이 그 포트를 쓰고 있으면 건드리지 않는다.
PORT=8765
PID=$(lsof -nP -iTCP:$PORT -sTCP:LISTEN -t 2>/dev/null | head -1)
if [ -z "$PID" ]; then
  echo "켜져 있는 오부바가 없습니다."
  read -n 1 -s -r -p "아무 키나 누르면 닫습니다."; exit 0
fi
if ! ps -p "$PID" -o command= | grep -q "ohbuba"; then
  echo "포트 $PORT를 오부바가 아닌 프로그램이 쓰고 있어 건드리지 않았습니다."; read -n 1 -s -r; exit 1
fi
echo "켜져 있는 오부바를 끕니다. (진행 중이던 작업은 중단됩니다)"
kill "$PID"
for i in 1 2 3 4 5 6 7 8 9 10; do kill -0 "$PID" 2>/dev/null || break; sleep 1; done
kill -0 "$PID" 2>/dev/null && { echo "끄지 못했습니다. 이 창을 닫고 다시 시도하세요."; read -n 1 -s -r; exit 1; }
echo "오부바를 껐습니다. 다시 켜려면 'start-ohbuba.command'를 실행하세요."
read -n 1 -s -r -p "아무 키나 누르면 닫습니다."
