"""시범 측정용 실행 스크립트(제품 명령도 모델 도구도 아니다). 릴레이를 코딩 에이전트 모드로 열고,
임시 키를 자식 프로세스의 환경 변수로만 넘기고, 자식이 끝나면 키를 폐기한다.

사용: python reports/opencode-pilot/run_relay.py --workdir <폴더> --cost-limit <달러> [--timeout 1500] -- <실행할 명령...>
자식 프로세스 환경은 허용 목록뿐이다: PATH(Windows는 SYSTEMROOT 등 4개), OHBUBA_RELAY_URL·KEY·MODEL, 그리고 `--pass-env 이름`으로
고른 것. 키는 화면에 찍지 않는다. HOME은 기본으로 넘기지 않는다: OpenCode가 설정·캐시를 홈에서 찾는지는 시범 확인 항목이고,
필요하면 `--pass-env HOME`으로 넘기고 그 이유를 보고서에 적는다.
- 상태는 임시 OHBUBA_HOME에 둔다. 사용자의 실제 홈은 로그인 토큰을 읽는 데만 쓴다(evals/phase1/harness.py와 같음).
- 모델 비용 상한(--cost-limit)에 닿으면 릴레이가 502로 끊는다. 시범은 사용자가 실행을 승인한 뒤에만 한다.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evals" / "phase1"))

import harness as h  # noqa: E402  (REAL_HOME을 환경 변수를 바꾸기 전에 잡는다)

NAME = "pilot"
ALLOWED_ENV = ("PATH",) + (("SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC") if os.name == "nt" else ())


def _stop(proc: subprocess.Popen) -> None:
    """이 스크립트가 띄운 자식만 끝낸다."""
    if proc.poll() is not None:
        return
    if os.name == "posix":
        os.killpg(proc.pid, signal.SIGTERM)
    else:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()


def run(argv: list[str], model=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--cost-limit", type=float, required=True)
    parser.add_argument("--timeout", type=float, default=1500.0)
    parser.add_argument("--pass-env", action="append", default=[], metavar="이름", help="자식에게 더 넘길 환경 변수 이름(여러 번 가능)")
    parser.add_argument("--port", type=int, default=0, help="릴레이 포트(0이면 설정 기본값)")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("-- 뒤에 실행할 명령이 필요합니다")
    with tempfile.TemporaryDirectory(prefix="ohbuba-pilot-") as base:
        extra = f"apps:\n  relay_port: {args.port}\n" if args.port else ""
        env = h.Env(base=Path(base), workspace=Path(args.workdir).resolve(), model=model, cost_limit=args.cost_limit,
                    total_limit=args.cost_limit, config_extra=extra)
        code = 1
        try:
            url, key = env.kernel._apps.coding_key(NAME)
            child_env = {k: os.environ[k] for k in (*ALLOWED_ENV, *args.pass_env) if k in os.environ and k != "OHBUBA_HOME"}
            child_env.update(OHBUBA_RELAY_URL=url, OHBUBA_RELAY_KEY=key, OHBUBA_RELAY_MODEL=env.config.model_name)
            proc = subprocess.Popen(command, cwd=args.workdir, env=child_env, start_new_session=os.name == "posix")
            try:
                code = proc.wait(timeout=args.timeout)
            except subprocess.TimeoutExpired:
                print(f"시간 초과({int(args.timeout)}초): 시작한 프로세스를 끝냅니다", file=sys.stderr)
                code = 124
            finally:
                _stop(proc)
        finally:
            env.kernel._apps.close_coding(NAME)
            used = env.kernel._apps.store.usage_today("coding:" + NAME)
            print(f"자식 종료 코드 {code} · 릴레이 요청 {used['requests']}회 · 토큰 {used['tokens']} · 환산 비용 ${env.spent():.4f}")
            env.kernel._apps.close_all()
            env.close()
    return code


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
