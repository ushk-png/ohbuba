#!/usr/bin/env bash
# OhBuba 맥 개발 환경 설치(사용자 폴더 안에서만 동작, sudo 없음, 여러 번 실행해도 안전).
#   1) Python 3.11 이상 찾기  2) 저장소 안에 가상환경(.venv) 만들기  3) 편집 모드로 설치  4) ohbuba doctor 점검
# 쓰는 법:  scripts/dev-setup.sh
set -euo pipefail

if [ "$(id -u)" = "0" ]; then
  echo "관리자(root)로 실행하지 마세요. 일반 사용자 계정으로 실행합니다." >&2
  exit 1
fi
if [ "$(uname -s)" != "Darwin" ]; then
  echo "안내: 이 스크립트는 macOS용으로 만들었습니다. 다른 OS에서는 저장소 폴더에서 아래 두 줄을 실행하세요." >&2
  echo "  python3 -m venv .venv" >&2
  echo "  .venv/bin/python -m pip install -e '.[channels,attachments]'   (Windows: .venv\\Scripts\\python -m pip ...)" >&2
  echo "  channels = OS 보안 저장소에 봇 토큰 저장·QR, attachments = PDF 글자 추출. 빼도 되지만 그 기능이 빠집니다." >&2
  exit 1
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
VENV="${OHBUBA_VENV:-$ROOT/.venv}"

# 1) Python 3.11+ 찾기(Homebrew, python.org, 시스템 순서). 맥 기본 python3는 오래된 버전일 수 있다.
PY=""
for cand in python3.13 python3.12 python3.11 python3; do
  if command -v "$cand" >/dev/null 2>&1; then
    if "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      PY="$(command -v "$cand")"
      break
    fi
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.11 이상을 찾지 못했습니다. 'brew install python@3.13' 등으로 설치한 뒤 다시 실행하세요." >&2
  exit 1
fi
echo "Python: $("$PY" --version) ($PY)  · $(uname -m)"

# 2) 가상환경(이미 있으면 그대로 쓴다)
if command -v uv >/dev/null 2>&1; then
  [ -x "$VENV/bin/python" ] || uv venv --python "$PY" "$VENV"
  INSTALL=(uv pip install --python "$VENV/bin/python")
else
  [ -x "$VENV/bin/python" ] || "$PY" -m venv "$VENV"
  "$VENV/bin/python" -m pip install --quiet --upgrade pip
  INSTALL=("$VENV/bin/python" -m pip install --quiet)
fi

# 3) 편집 모드 설치: 소스를 고치면 재설치 없이 다음 실행부터 반영된다.
#    channels = 키체인 저장·QR, attachments = PDF 글자 추출
"${INSTALL[@]}" -e ".[channels,attachments]"

# 4) 점검(처음에는 로그인·연결이 안 되어 있어 경고가 나올 수 있다)
echo
echo "== 점검 =="
"$VENV/bin/ohbuba" doctor --offline || echo "(경고나 실패는 위 안내대로 고치면 됩니다. 설치 자체는 끝났습니다.)"

SRC="$("$VENV/bin/python" -c 'import ohbuba, sys; print(ohbuba.__file__)')"
case "$SRC" in
  "$ROOT"/*) echo; echo "편집 모드 확인: ohbuba가 저장소의 소스를 직접 씁니다 → 소스를 고치면 재설치 없이 반영됩니다." ;;
  *) echo; echo "주의: ohbuba가 저장소 밖($SRC)을 가리킵니다. 편집 모드가 아닙니다. 위 설치 로그를 확인하세요." >&2 ;;
esac

cat <<MSG

다음 순서로 쓰세요(터미널을 새로 열었다면 먼저 한 줄):
  source "$VENV/bin/activate"
  ohbuba login           # xAI 로그인(처음 한 번)
  ohbuba dev             # 웹+Telegram을 켜고, 소스를 고치면 자동으로 다시 시작
  ohbuba run             # 자동 재시작 없이 평소처럼 실행
  ohbuba service install # 백그라운드 서비스로 쓰려면(로그인 때 자동 시작은 꺼짐)
처음 키체인 접근 허용을 묻는 창이 뜰 수 있습니다. 봇 토큰을 안전하게 저장하려는 것이니 '항상 허용'을 고르세요.
MSG
