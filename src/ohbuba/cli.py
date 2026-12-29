"""CLI(gateway): `ohbuba`(대화형), `ohbuba run "메시지"`, `ohbuba login|logout`."""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from ohbuba import auth, folders, provider_select
from ohbuba import logs as logs_mod
from ohbuba import service as service_mod
from ohbuba.checks.replay import load_cases, run_cases
from ohbuba.checks.runtime import BoundChecks
from ohbuba.clock import Clock
from ohbuba.commands import handle_command
from ohbuba.config import Config, load_config, ohbuba_home
from ohbuba.devrun import run_dev
from ohbuba.errors import ConfigError, OhbubaError
from ohbuba.gateway.cli import CLI_CAPABILITIES, CLI_SECURITY, CliAdapter
from ohbuba.gateway.events import USER_MESSAGE, Event
from ohbuba.gateway.hub import Gateway
from ohbuba.kernel.loop import Kernel
from ohbuba.kernel.session import new_session
from ohbuba.ledger import Ledger
from ohbuba.models.base import Model
from ohbuba.models.provider import PROVIDERS
from ohbuba.observe import Observer
from ohbuba.safety import secrets
from ohbuba.safety.audit import AuditLog
from ohbuba.setup_commands import LOCAL_COMMANDS, SetupContext, run_local_command
from ohbuba.tools.registry import default_registry
from ohbuba.tools.shell_run import is_secret_name
from ohbuba.tools.workspace import Workspace, refuse_unsafe_root
from ohbuba.update import current_version

ModelFactory = Callable[[Config], Model]
EXIT_WORDS = {"/exit", "/quit", "/종료"}


def default_model_factory(config: Config, *, require_login: bool = True) -> Model:
    """설정한 공급자를 바로 만들고(로그인이 없으면 여기서 알린다), 다른 공급자는 처음 쓸 때 만든다."""
    if config.provider not in PROVIDERS.names():
        raise ConfigError(
            f"지원하지 않는 모델 제공자: {config.provider}",
            f"지원하는 것은 {', '.join(PROVIDERS.names())}입니다.",
            "config.yaml의 model.provider를 고치세요.",
        )
    from ohbuba.models.claude_cli import ClaudeCliModel, not_usable_error
    from ohbuba.models.claude_cli import status as claude_status
    from ohbuba.models.router import ProviderRouter
    from ohbuba.models.xai import XaiModel

    selected = config.provider
    router = ProviderRouter(
        {"xai": lambda: XaiModel.from_oauth(require_login=require_login and selected == "xai"),
         "claude-cli": ClaudeCliModel},
        default=lambda: config.provider)
    router.get(selected)
    if require_login and selected == "claude-cli" and not (state := claude_status()).usable:
        raise not_usable_error(state)
    return router


def _add_common(parser: argparse.ArgumentParser, suffix: str = "") -> None:
    parser.add_argument("--workspace", type=Path, dest=f"workspace{suffix}", default=None,
                        help="작업 폴더: 읽고 고칠 수 있는 범위(기본: 현재 폴더)")
    parser.add_argument("--config", type=Path, dest=f"config{suffix}", default=None,
                        help="설정 파일 경로(기본: ~/.ohbuba/config.yaml)")
    parser.add_argument("--profile", dest=f"profile{suffix}", choices=("coder", "general"), default=None,
                        help="일하는 방식(coder: 코드 작업, general: 일반 질문. 기본: coder)")


def build_parser() -> argparse.ArgumentParser:
    # 옵션은 하위 명령 앞뒤 어디에 써도 된다. argparse가 같은 dest의 앞쪽 값을 하위 명령의
    # 기본값으로 덮어쓰므로, 하위 명령용은 다른 dest(_sub)로 받아 main()에서 합친다.
    parser = argparse.ArgumentParser(prog="ohbuba", description="OhBuba: 도구를 써서 일하는 개인용 에이전트. 처음이면 `ohbuba login` 다음 `ohbuba run`.")
    _add_common(parser)
    parser.add_argument("--version", action="version", version=f"ohbuba {current_version()}")
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", help="메시지 하나를 처리하고 끝냅니다")
    _add_common(run, "_sub")
    run.add_argument("message", nargs="?", default=None,
                     help="처리할 메시지. 없으면 웹 화면을 켭니다(`ohbuba web`과 같음, 자동 재시작 없음)")
    run.add_argument("--port", type=int, default=None)
    run.add_argument("--lan", action="store_true")
    run.add_argument("--log-file", type=Path, default=None, help=argparse.SUPPRESS)
    web = sub.add_parser("web", help="웹 채팅 화면을 켭니다(기본 127.0.0.1:8765)")
    _add_common(web, "_sub")
    web.add_argument("--port", type=int, default=None, help="포트(기본 설정의 channels.web.port, 이미 쓰이면 다음 빈 포트)")
    web.add_argument("--lan", action="store_true", help="같은 네트워크의 다른 기기에서 접속(http는 암호화되지 않음)")
    web.add_argument("--log-file", type=Path, default=None, help=argparse.SUPPRESS)  # 서비스가 쓴다: 가려서 돌려 쓰는 로그
    dev = sub.add_parser("dev", help="웹과 Telegram을 켜고 파일이 바뀌면 자동으로 다시 시작합니다(개발용)")
    dev.add_argument("--port", type=int, default=None)
    dev.add_argument("--lan", action="store_true")
    service = sub.add_parser("service", help="macOS 백그라운드 서비스(LaunchAgent) 관리")
    service_mod.add_arguments(service)
    for name, help_text in (("login", "모델에 로그인합니다(기본 Grok, `login claude`는 Claude 구독)"),
                            ("logout", "로그인을 해제합니다(기본 Grok, `logout claude`는 어부바에서만)")):
        account = sub.add_parser(name, help=help_text)
        account.add_argument("account", nargs="?", choices=("grok", "claude"), default="grok")
        account.add_argument("--config", type=Path, dest="config_sub", default=None,
                             help="설정 파일 경로(기본: ~/.ohbuba/config.yaml)")
    sub.add_parser("replay", help="예전에 실패했던 사례를 다시 돌려 지금은 통과하는지 봅니다")
    sub.add_parser("update", help="새 버전이 있으면 확인을 받고 설치합니다(터미널에서 직접 실행)")
    for entry in LOCAL_COMMANDS.entries():  # 설정 명령은 명령 등록부에서 만든다(C4)
        command = sub.add_parser(entry.name, help=entry.obj.help)
        command.add_argument("--config", type=Path, dest="config_sub", default=None,
                             help="설정 파일 경로(기본: ~/.ohbuba/config.yaml)")
        entry.obj.add_arguments(command)
    return parser


def _login(out: TextIO, stdin: TextIO) -> int:
    def prompt(text: str) -> str:
        out.write(f"{text}: ")
        out.flush()
        return stdin.readline()

    def say(text: str) -> None:  # 파이프나 파일로 받아도 안내 주소가 바로 보이게 줄마다 내보낸다
        out.write(text + "\n")
        out.flush()

    auth.login(print_fn=say, prompt_fn=prompt)
    out.write("로그인 완료. 토큰은 ohbuba 전용 파일에 저장했습니다.\n")  # 계정 식별자는 출력에 남기지 않는다
    return 0


def main(
    argv: list[str] | None = None,
    *,
    model_factory: ModelFactory | None = None,
    clock: Clock | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    for stream in (sys.stdout, sys.stderr, sys.stdin):  # Windows의 비UTF-8 기본 인코딩 방지
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    out = stdout or sys.stdout
    err = stderr or sys.stderr
    inp = stdin or sys.stdin
    args = build_parser().parse_args(argv)
    if getattr(args, "log_file", None):  # 서비스: 출력을 가려서 돌려 쓰는 로그 파일로 보낸다
        out = err = logs_mod.LogStream(args.log_file)
    workspace_arg = getattr(args, "workspace_sub", None) or args.workspace
    config_arg = getattr(args, "config_sub", None) or args.config

    try:
        if args.command == "login":
            if args.account == "claude":
                return provider_select.login_claude(out, config_arg)
            code = _login(out, inp)
            if code == 0 and load_config(config_arg).provider != "xai":
                provider_select.save_provider("xai", config_arg)
                out.write("새 대화부터는 Grok을 씁니다.\n")
            return code
        if args.command == "logout":
            if args.account == "claude":
                return provider_select.logout_claude(out, config_arg)
            removed = auth.remove_token()
            out.write("저장된 로그인 토큰을 지웠습니다.\n" if removed else "저장된 토큰이 없습니다.\n")
            return 0
        if args.command == "replay":
            return _replay(out, workspace_arg)
        if args.command == "service":
            return service_mod.run_service(args, out)
        if args.command == "update":  # 2F-6a H1: 터미널(TTY)에서 사용자가 직접 실행할 때만 설치한다
            from ohbuba.update import run_update

            return run_update(out, inp)
        if args.command == "dev":
            top = [t for opt, val in (("--workspace", workspace_arg), ("--config", config_arg),
                                      ("--profile", getattr(args, "profile_sub", None) or args.profile)) if val
                   for t in (opt, str(val))]
            rest = (["--port", str(args.port)] if args.port is not None else []) + (["--lan"] if args.lan else [])
            return run_dev(rest, top, out, config_arg)
        if args.command == "run" and args.message is None:  # 메시지 없이 `ohbuba run`: 평소용 실행(웹 화면, 자동 재시작 없음)
            args.command = "web"
        if args.command in LOCAL_COMMANDS.names():
            return run_local_command(args.command, args, SetupContext(out=out, inp=inp, config_path=config_arg))

        config = load_config(config_arg)
        folders.load(config)  # 설정의 접근 폴더
        root = (workspace_arg or Path.cwd()).resolve()
        refuse_unsafe_root(root)
        workspace = Workspace([root])
        if model_factory is not None:
            model = model_factory(config)
        else:  # 웹은 로그인 전에도 켠다: 첫 실행 안내가 로그인 방법을 보여 주고, 질문하면 로그인 안내 오류가 답으로 간다
            model = default_model_factory(config, require_login=args.command != "web")
        observer = Observer(ohbuba_home() / "state.db", clock)
        observer.log = err  # 사용량 기록 실패는 가려서 이 출력에 남긴다(2F-1 A6)
    except OhbubaError as exc:
        err.write(exc.format() + "\n")
        return 2
    except sqlite3.DatabaseError as exc:  # 깨진 기록 파일: 트레이스백 대신 할 일을 알린다(점검 B S5)
        err.write(OhbubaError("기록 파일(state.db)을 열 수 없음", f"파일이 손상되었거나 데이터베이스가 아닙니다({exc}).",
                              "OhBuba를 모두 끄고 state.db를 다른 이름으로 옮긴 뒤 다시 켜면 새로 만듭니다. "
                              "옮긴 파일은 지우지 마세요. `ohbuba doctor`로 점검할 수 있습니다.").format() + "\n")
        return 2

    _register_known_secrets()
    profile = getattr(args, "profile_sub", None) or args.profile or "coder"
    session = new_session(workspace, profile)
    session.bind_model(config.provider, config.model_name)
    gateway = Gateway(clock=clock, policy=config.approval_policy(), max_waiting=config.queue_max_waiting,
                      max_concurrent=config.max_concurrent_conversations,
                      session_id=session.session_id, midrun_apply=config.queue_midrun_apply)
    gateway.log = err  # 작업 처리 중 내부 오류를 가려서 남기는 곳(2F-1 A2)
    from ohbuba.safety.modes import resolve_mode
    start_mode, moved = resolve_mode(config.raw)  # 옛 승인 수준은 읽기만 하고 지우지 않는다
    gateway.approval_default = gateway.approval_mode = start_mode
    if args.command != "web":
        gateway.connect("cli", CliAdapter(inp, out), security=CLI_SECURITY, capabilities=CLI_CAPABILITIES)
        if moved:
            err.write(moved + "\n")
    for warning in (*config.warnings, *gateway.channels.warnings):
        err.write(f"설정 경고: {warning}\n")
    ledger = Ledger(ohbuba_home() / "state.db", session.session_id, clock)
    audit = AuditLog(ohbuba_home() / "state.db", session.session_id, clock)
    gateway.bind_mode_audit(audit)  # 2F-35: 승인 모드의 바뀜·거절과 시작 모드를 감사 기록에 남긴다
    try:
        kernel = Kernel(
            config=config,
            model=model,
            tools=default_registry(),
            observer=observer,
            ledger=ledger,
            audit=audit,
            approver=gateway,
            sink=gateway,
            session=session,
            clock=clock,
        )
        gateway.conversation_fn = lambda: kernel.conversation_id  # 카드·진행·중지가 어느 대화의 것인지(2F-54 PR 4)
        gateway.conversations_fn = lambda: [c.session.conversation_id for c in kernel.contexts if c.session is not None]
        gateway.title_fn = kernel.conversation_title
        gateway.local_conversations_fn = lambda: len(kernel.own_contexts)
        gateway.config_fn = lambda: kernel.config
        kernel.completion_checks = BoundChecks(ledger, config.limit("check_timeout_sec"), gateway).as_list()
        if args.command != "web":  # 웹은 화면을 켠 뒤에 묻는다(카드를 볼 곳이 있어야 한다)
            for note in kernel.recover_pending():  # 완료 표시 없는 이전 외부 행동은 묻고 나서만 다시 한다
                out.write(note + "\n")
        if args.command == "web":
            from ohbuba.gateway.web.run import run_web

            return run_web(args, config, gateway, kernel, observer, audit, session, out, err, model=model, clock=clock)
        if args.command == "run":
            try:
                _dispatch(gateway, kernel, args.message)
            except KeyboardInterrupt:
                err.write("중단했습니다.\n")
                return 130
            return 0
        out.write("OhBuba 대화형 모드입니다. 끝내려면 /종료\n")
        while True:
            out.write("> ")
            out.flush()
            line = inp.readline()
            if not line:
                return 0
            line = line.strip()
            if not line:
                continue
            if line in EXIT_WORDS:
                return 0
            notice = handle_command(line, kernel, observer)
            if notice is not None:
                if notice:
                    out.write(notice + "\n")
                continue
            try:
                _dispatch(gateway, kernel, line)
            except KeyboardInterrupt:
                out.write("\n중단했습니다.\n")
    finally:
        audit.close()
        ledger.close()
        observer.close()


def _dispatch(gateway: Gateway, kernel: Kernel, text: str) -> None:
    """메시지를 게이트웨이 큐에 넣고 처리한다. 응답은 요청이 온 채널(CLI)로 간다."""
    gateway.submit(Event(USER_MESSAGE, gateway.session_id, "cli", user_id="local", payload={"text": text}))
    gateway.run_pending(lambda task: kernel.handle(task.text))


def _replay(out: TextIO, workspace: Path | None) -> int:
    root = (workspace or Path.cwd()).resolve()
    refuse_unsafe_root(root)
    report = run_cases(load_cases(ohbuba_home() / "state.db"), root, timeout_sec=120)
    out.write(report.text + "\n")
    return 0 if report.ok else 1


def _register_known_secrets() -> None:
    """저장된 로그인 토큰 값을 가림 대상으로 등록한다(로그, 감사 기록, 화면, 모델 입력에서 빠짐)."""
    token = auth.load_token()
    if token is not None:
        secrets.add_known(token.access)
        secrets.add_known(token.refresh)
    for name, value in os.environ.items():  # 이름이 비밀처럼 생긴 환경변수의 값(셸에는 이미 안 넘김)
        if is_secret_name(name):
            secrets.add_known(value)


if __name__ == "__main__":
    sys.exit(main())
