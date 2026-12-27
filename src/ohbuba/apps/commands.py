"""`/외부앱` 명령. 사용자가 이 컴퓨터에서 직접 입력한 명령으로만 상태를 바꾼다(말 명령·모델은 부르지 못한다).

- 읽기: `/외부앱`(목록), `/외부앱 보기 <앱>`. 원격에서는 이름 목록만.
- 바꾸기(이 컴퓨터에서만): 설치·업데이트 <app.yaml 경로>, 검토 <앱>, 켜기·끄기 <앱>, 삭제 <앱> 확인.
  설치는 사용자 결정으로 모델도 말 명령(`외부 앱 설치`)으로 시작할 수 있다. 그 턴이 끝난 뒤 `설치 @모델 <경로>`로 돌고,
  설치 카드에 "모델이 시작함"이 보인다. 카드 승인은 여전히 사용자만 한다.
  사용자 결정으로 Telegram에서도 설치(·업데이트)를 시작할 수 있다. 카드는 이 컴퓨터(CLI·이 컴퓨터의 웹 화면)에 뜨고
  거기서만 승인된다(Telegram에는 "이 컴퓨터에서 승인" 안내만). LAN 웹과 예약 실행에서는 시작할 수 없다.
  설치는 설치 카드와 도구 검토 카드를 거친다.
  예약·원격·자동 모드에서는 설치할 수 없다(카드가 이 컴퓨터에서만 승인되고 자동 모드도 대신하지 못한다)."""

from __future__ import annotations

import os
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from ohbuba.apps import aliases, installer
from ohbuba.apps.meta import LATEST, MODEL_LABELS, parse, with_default_model
from ohbuba.apps.names import COMMAND, LABEL, META_FILE, QUIET_PREFIX
from ohbuba.apps.review import install_card, tools_card
from ohbuba.apps.runtime import AppContext, secret_name, summarize_tool, tools_hash
from ohbuba.apps.store import text_hash
from ohbuba.errors import ToolError
from ohbuba.safety.approval import NO_ANSWER, unanswered

USAGE = (f"사용법: {COMMAND} · {COMMAND} 보기 <앱> · {COMMAND} 설치 <{META_FILE} 경로> · {COMMAND} 업데이트 <{META_FILE} 경로> · "
         f"{COMMAND} 검토 <앱> · {COMMAND} 켜기|끄기 <앱> · {COMMAND} 묻지않기 <앱> 켜기 확인|끄기 · {COMMAND} 삭제 <앱> 확인")
SUBS = ("목록", "보기", "설치", "업데이트", "검토", "켜기", "끄기", "묻지않기", "삭제")
REMOTE_REFUSED = f"{LABEL} 설치·검토·켜기·끄기·묻지 않기·삭제는 이 컴퓨터(CLI나 이 컴퓨터의 웹 화면)에서 해 주세요."
MODEL_REFUSED = f"{LABEL} 명령은 사용자가 직접 입력해야 합니다. 모델은 말 명령 '{LABEL} 설치'로 설치만 시작할 수 있습니다."
MODEL_MARK = "@모델"  # 말 명령으로 시작한 설치(카드에 표시만 바꾼다. 승인 규칙은 같다)


NEW_CHAT = "새 대화를 열면 바로 쓸 수 있어요(이 대화에서는 안 보입니다)"  # 설치·검토 승인 결과 끝. 웹은 이 글 뒤에 [새 대화]를 둔다
LEFTOVER = "앱이 따로 만든 파일은 어부바가 알 수 없어 남을 수 있습니다."
QUIET_WARNING = ("샌드박스가 없어 외부 앱은 사용자 계정 권한으로 파일을 읽고 쓰고 네트워크로 보낼 수 있습니다. "
                 "켜면 이 앱의 도구는 묻지 않고 실행됩니다.")

CARD_WHY = {"rejected": "카드를 거절했습니다", "pending": "카드에 답이 없어 만료됐습니다(기본 15분)",
            "changes": "카드에서 수정을 요청했습니다"}
RETRY_INSTALL = "이 컴퓨터에서 다시 시도하려면 대화창에 설치 요청을 다시 쓰거나 `/외부앱 설치 <app.yaml 경로>`를 입력하세요."
UNEXPECTED_TODO = "어부바를 다시 시작한 뒤 한 번 더 시도하고, 같은 일이 반복되면 이 글을 알려 주세요."


def _card_why(kernel: Any, outcome: str) -> str:
    skipped = unanswered(getattr(kernel, "_approver", None))
    if skipped and skipped != NO_ANSWER:  # 카드를 띄우지 않았다(자동 모드·상한): 만료도 거절도 아니다
        return f"카드: {skipped}"
    return CARD_WHY.get(outcome, "카드가 승인되지 않았습니다")


def blocked(stage: str, why: str, todo: str) -> str:
    """설치·검토가 어느 단계에서든 멈추면 대화창에 보일 글: 어디서, 왜, 사용자가 다음에 할 일."""
    return f"{LABEL} {stage}이(가) 막혔습니다: {why}\n할 일: {todo}"


def _tool_error(stage: str, exc: ToolError, todo: str) -> str:
    return blocked(stage, f"{exc.what}" + (f" ({exc.why})" if exc.why else ""), exc.next_step or todo)


def _state(item: dict[str, Any]) -> str:
    if item.get("status") == "mismatch":
        return "꺼짐(승인 때와 다름: " + str(item.get("mismatch_reason") or "") + ")"
    if not item.get("tools_approved_at"):
        return "설치됨(도구 검토 전)"
    return "켜짐" if item.get("enabled") else "꺼짐"


def _list(ctx: AppContext, *, remote: bool) -> str:
    items = ctx.store.entries()
    if remote:
        names = [i["name"] for i in items if i.get("enabled") and i.get("status") != "mismatch"]
        return f"켜진 {LABEL}: " + ", ".join(names) if names else f"켜진 {LABEL}이 없습니다."
    if not items:
        return f"설치한 {LABEL}이 없습니다. `{COMMAND} 설치 <{META_FILE} 경로>`로 시작합니다."
    lines = []
    for i in items:
        tools = [t["model_name"] for t in i.get("tools") or [] if t.get("enabled")]
        lines.append(f"- {i['name']} ({i.get('package')} {i.get('version')}) [{_state(i)}] 도구: {', '.join(tools) or '없음'}"
                     f" · 실행 {i.get('use_count') or 0}회(실패 {i.get('fail_count') or 0}회)"
                     + (" · 묻지 않기(앱 전체)" if i.get("quiet_all") else ""))
    return "\n".join(lines)


def _show(ctx: AppContext, name: str) -> str:
    item = ctx.store.entry(name)
    meta = ctx.store.meta(name)
    if item is None or meta is None:
        return f"`{name}`이라는 {LABEL}이 없습니다."
    lines = [f"{name} ({item.get('package')} {item.get('version')}) [{_state(item)}]", f"설명: {meta.description}",
             "MCP 실행 명령: " + " ".join(meta.command), "모델: " + MODEL_LABELS[meta.model]
             + (f" · {meta.model_name}" if meta.model_name else ""),
             *([f"별칭: {', '.join(meta.alias)}"] if meta.alias else []),
             *([f"언제 쓰는 앱: {meta.use_when}"] if meta.use_when else []),
             *(["묻지 않기(앱 전체): 켜짐"] if item.get("quiet_all") else []),
             f"설치 {item.get('installed_at', '')} · 파일 sha256 {str(item.get('file_sha256', ''))[:16]}…"]
    for t in item.get("tools") or []:
        lines.append(f"  {t['model_name']}: {t['summary']}" + (" (켜짐)" if t.get("enabled") else "") + (" (묻지 않음)" if t.get("quiet") else "")
                     + (f" (쓸 수 없음: {t['unusable']})" if t.get("unusable") else ""))
    lines += ["", f"--- {META_FILE} ---", str(item.get("meta_text") or "")]
    return "\n".join(lines)


def _read_meta_file(raw: str, cwd: Path) -> tuple[str, Path]:
    text = raw.strip().strip('"').strip("'")
    if "://" in text:
        raise ToolError("주소에서는 읽지 않음", f"{META_FILE}은(는) 이 컴퓨터의 로컬 경로에서만 읽습니다.", "파일 경로를 적으세요.")
    path = Path(os.path.expanduser(text))
    if not path.is_absolute():
        path = cwd / path
    if path.is_dir():
        path = path / META_FILE
    if not path.is_file() or path.stat().st_size > 64 * 1024:
        raise ToolError(f"{META_FILE}이(가) 없음", f"{path.name}을(를) 찾지 못했거나 64KB를 넘습니다.", "경로를 확인하세요.")
    return path.read_text(encoding="utf-8"), path


def install(kernel: Any, raw: str, *, by_model: bool = False) -> str:
    ctx: AppContext = kernel.apps()
    text, _ = _read_meta_file(raw, kernel.workspace_root())
    text = with_default_model(text)
    meta, problems = parse(text)
    if meta is None:
        return f"{META_FILE} 검사에서 멈췄습니다: " + "; ".join(problems)
    clashes = aliases.overlap_problems(meta, ctx)
    if clashes:
        return f"{META_FILE} 검사에서 멈췄습니다: " + "; ".join(clashes)
    resolved = ""
    if meta.version == LATEST:  # 최신 버전을 PyPI에서 읽어 정확한 버전으로 바꿔 적는다(카드와 기록에는 정한 버전만)
        resolved = installer.latest_version(meta.package)
        text = re.sub(r"(?m)^version:\s*['\"]?latest['\"]?\s*$", f"version: {resolved}", text, count=1)
        meta, problems = parse(text)
        if meta is None or meta.version != resolved:
            return f"{META_FILE}의 version: latest를 바꾸지 못했습니다: " + "; ".join(problems)
    old = ctx.store.entry(meta.name)
    if old is not None and old.get("package") != meta.package:
        return f"이미 다른 패키지({old.get('package')})로 설치된 이름입니다. 먼저 `{COMMAND} 삭제 {meta.name} 확인`을 하세요."
    facts = installer.pypi_facts(meta.package, meta.version)
    facts = replace(facts, warnings=facts.warnings + installer.advisories(meta.extras, facts))
    py = installer.choose_python(facts.requires_python)  # 카드보다 먼저. 맞는 파이썬이 없으면 카드를 열지 않는다.
    card = install_card(meta, facts, text, update_from=str(old.get("version")) if old else "", by_model=by_model,
                        resolved=bool(resolved), python=py)
    outcome, _ = kernel.ask_review_card(card)
    if outcome != "approved":
        return blocked(f"{meta.name} 설치", _card_why(kernel, outcome) + ". 설치하지 않았습니다.", RETRY_INSTALL)
    ctx.stop(meta.name)
    done = installer.install(ctx.store, meta, facts, python=py)
    item = {"name": meta.name, "package": meta.package, "version": meta.version, "file": facts.filename,
            "file_sha256": facts.sha256, "installed_hash": done["installed_hash"], "lock_hash": text_hash(done["lock"]),
            "meta_text": text, "meta_hash": text_hash(text), "enabled": False, "status": "installed", "tools": [],
            "installed_at": ctx.store.now(), "use_count": 0, "fail_count": 0}
    ctx.store.put(item)
    kernel.drop_app_rules([t.get("model_name", "") for t in (old or {}).get("tools") or []])
    return f"{LABEL} {meta.name}을(를) 설치했습니다. " + review(kernel, meta.name)


def review(kernel: Any, name: str) -> str:
    """MCP 서버를 띄워 도구 목록을 받고 도구 검토 카드를 연다. 승인하면 쓸 수 있는 도구를 켠다."""
    ctx: AppContext = kernel.apps()
    item = ctx.store.entry(name)
    meta = ctx.store.meta(name)
    if item is None or meta is None:
        return f"`{name}`이라는 {LABEL}이 없습니다."
    if item.get("status") == "mismatch":
        return f"{LABEL} {name}은(는) 승인 때와 달라 꺼져 있습니다({item.get('mismatch_reason')}). 다시 설치해 주세요."
    redo = f"고친 뒤 `{COMMAND} 검토 {name}`로 다시 여세요."
    try:
        srv = ctx.server(name, meta, with_model=False)  # 목록만 받는다: 모델 연결(릴레이 키 등)은 넘기지 않는다
        raw_tools = srv.list_tools()
    except ToolError as exc:
        return _tool_error(f"{name} 도구 검토", exc, "앱이 설치됐는지 확인하세요. 패키지에 PyPI 추가 기능(extras)이 필요한 앱이면 "
                           f"app.yaml에 extras를 넣어 다시 설치하세요. {redo}")
    except Exception as exc:  # noqa: BLE001 - 어떤 오류든 대화창에 사유와 할 일을 남긴다(글은 옮기지 않고 종류만)
        return blocked(f"{name} 도구 검토", f"예상하지 못한 오류({type(exc).__name__})", UNEXPECTED_TODO + " " + redo)
    finally:
        ctx.stop(name)
    digest = tools_hash(raw_tools)
    summaries = [summarize_tool(name, t) for t in raw_tools]
    if not summaries:
        return blocked(f"{name} 도구 검토", "MCP 서버가 도구를 하나도 알려 주지 않았습니다.",
                       f"앱의 안내에서 MCP 서버 실행 명령(mcp.command)과 추가 기능(extras)이 맞는지 확인하고 다시 설치하세요. {redo}")
    before = None  # 같은 도구 목록이면 앞서 고른 "묻지 않음"을 다시 보인다
    if item.get("tools_hash") == digest:
        before = {t["model_name"] for t in item.get("tools") or [] if t.get("quiet")}
    outcome, checks = kernel.ask_review_card(tools_card(meta, summaries, digest, chosen=before))
    if outcome != "approved":
        return blocked(f"{name} 도구 검토", _card_why(kernel, outcome) + ". 앱을 켜지 않았습니다.",
                       f"켜려면 이 컴퓨터에서 `{COMMAND} 검토 {name}`으로 카드를 다시 열고 승인하세요.")
    for t in summaries:
        t["enabled"] = not t["unusable"]
        t["quiet"] = t["enabled"] and meta.risk != "high" and QUIET_PREFIX + t["model_name"] in checks

    def change(i: dict[str, Any]) -> None:
        i["tools"] = summaries
        i["tools_hash"] = digest
        i["tools_approved_at"] = ctx.store.now()
        i["enabled"] = True
        i.pop("quiet_all", None)  # 검토를 새로 승인하면 앱 단위 묻지 않기는 다시 켜야 한다
    ctx.store.update(name, change)
    kernel.drop_app_rules([t["model_name"] for t in summaries])
    on = [t["model_name"] for t in summaries if t["enabled"]]
    quiet = [t["model_name"] for t in summaries if t["quiet"]]
    return (f"도구 {len(on)}개를 켰습니다: {', '.join(on) or '없음'}. 묻지 않음 {len(quiet)}개, 나머지는 부를 때마다 확인합니다. "
            f"{NEW_CHAT}")


def quiet_all(ctx: AppContext, item: dict[str, Any], rest: str) -> str:
    """`묻지않기 <앱> 켜기 확인|끄기`. 켜기는 "확인"이 있어야 하고 고위험 앱·검토 전·승인과 다름은 켜지 않는다."""
    name = str(item["name"])
    usage = f"사용법: {COMMAND} 묻지않기 {name} 켜기 확인 · {COMMAND} 묻지않기 {name} 끄기"
    words = rest.split()
    if words == ["끄기"]:
        ctx.store.update(name, lambda i: i.pop("quiet_all", None))
        return f"{LABEL} {name}의 묻지 않기를 껐습니다. 도구 검토에서 고른 선택대로 확인합니다."
    if not words or words[0] != "켜기" or len(words) > 2 or (len(words) == 2 and words[1] != "확인"):
        return usage
    meta = ctx.store.meta(name)
    if meta is None or meta.risk == "high":
        return f"고위험으로 표시된 {LABEL}은 묻지 않기를 켤 수 없습니다(risk: high)."
    if item.get("status") == "mismatch" or not item.get("tools_approved_at"):
        return f"도구 검토를 승인한 앱에서만 켤 수 있습니다(승인 때와 달라졌으면 다시 설치). `{COMMAND} 보기 {name}`"
    if len(words) == 1:
        return f"{QUIET_WARNING} 켜려면 `{COMMAND} 묻지않기 {name} 켜기 확인`을 입력하세요."
    if ctx.unattended:
        return f"{LABEL} 묻지 않기는 예약 실행에서 바꿀 수 없습니다."
    ctx.store.update(name, lambda i: i.__setitem__("quiet_all", True))
    return (f"{LABEL} {name}의 묻지 않기를 켰습니다. {QUIET_WARNING} 원격 채널에서는 지금처럼 확인하고, "
            "외부 글의 문장이 인자에 있으면 카드가 뜹니다.")


def handle(rest: str, kernel: Any, *, remote: bool, by_model: bool = False, telegram: bool = False) -> str:
    sub, _, arg = rest.strip().partition(" ")
    arg = arg.strip()
    ctx: AppContext = kernel.apps()
    if not sub or sub == "목록":
        return _list(ctx, remote=remote)
    if sub not in SUBS:
        return USAGE
    if by_model:
        return MODEL_REFUSED
    if remote and not (telegram and sub in ("설치", "업데이트")):  # Telegram은 설치 시작만(카드 승인은 이 컴퓨터에서)
        return REMOTE_REFUSED if sub != "보기" else f"{LABEL} 내용은 이 컴퓨터에서 볼 수 있습니다."
    if sub == "보기":
        return _show(ctx, arg) if arg else f"사용법: {COMMAND} 보기 <앱>"
    if not ctx.settings.enabled and (sub in ("설치", "업데이트", "검토", "켜기") or (sub == "묻지않기" and " 켜기" in arg)):
        return f"{LABEL} 기능이 꺼져 있습니다(apps.enabled). 켜는 것은 사용자가 설정에서 합니다."
    try:
        if sub in ("설치", "업데이트"):
            started_by_model = arg.startswith(MODEL_MARK + " ")
            path = arg[len(MODEL_MARK):].strip() if started_by_model else arg
            return install(kernel, path, by_model=started_by_model) if path else f"사용법: {COMMAND} {sub} <{META_FILE} 경로>"
        if sub == "검토":
            return review(kernel, arg) if arg else f"사용법: {COMMAND} 검토 <앱>"
        item = ctx.store.entry(arg.split(" ")[0]) if arg else None
        name = arg.split(" ")[0]
        if item is None:
            return f"`{name}`이라는 {LABEL}이 없습니다." if name else USAGE
        if sub == "끄기":
            ctx.store.update(name, lambda i: i.__setitem__("enabled", False))
            ctx.stop(name)
            return f"{LABEL} {name}을(를) 껐습니다. 지우지 않았고 `{COMMAND} 켜기 {name}`로 다시 켭니다(목록은 새 대화부터 바뀝니다)."
        if sub == "켜기":
            if item.get("status") == "mismatch":
                return f"승인 때와 달라 꺼진 앱은 켤 수 없습니다. 다시 설치해 주세요({item.get('mismatch_reason')})."
            if not item.get("tools_approved_at"):
                return f"도구 검토 전입니다. `{COMMAND} 검토 {name}`으로 도구 목록을 먼저 승인해 주세요."
            ctx.store.update(name, lambda i: i.__setitem__("enabled", True))
            return f"{LABEL} {name}을(를) 켰습니다. 모델의 도구 목록에는 다음 새 대화부터 보입니다."
        if sub == "묻지않기":
            return quiet_all(ctx, item, arg.partition(" ")[2])
        if sub == "삭제":
            if arg.partition(" ")[2].strip() != "확인":
                return (f"{LABEL} {name}을(를) 지울까요? 전용 가상환경과 설치 기록, 이 앱 도구의 허용 규칙, 이 앱의 xAI 키(넣었다면), "
                        f"이 앱의 설치 초안과 사용량 기록을 지웁니다(휴지통 없음). {LEFTOVER} "
                        f"지우려면 `{COMMAND} 삭제 {name} 확인`을 입력하세요.")
            ctx.stop(name)
            installer.uninstall(ctx.store, name)
            ctx.store.remove(name)
            kernel.drop_app_rules([t.get("model_name", "") for t in item.get("tools") or []])
            if (ctx.store.meta(name) or item.get("meta_text")) and "xai_key" in str(item.get("meta_text") or ""):
                ctx.secret_store().delete(secret_name(name))
            return f"{LABEL} {name}을(를) 지웠습니다. {LEFTOVER}"
    except ToolError as exc:
        if sub in ("설치", "업데이트", "검토"):
            return _tool_error(f"{LABEL} {sub}", exc, RETRY_INSTALL)
        return f"{exc.what}: {exc.why}" + (f" {exc.next_step}" if exc.next_step else "")
    except Exception as exc:  # noqa: BLE001 - 예상 못 한 오류도 대화창에 알린다(글은 옮기지 않고 종류만)
        if sub in ("설치", "업데이트", "검토"):
            return blocked(f"{LABEL} {sub}", f"예상하지 못한 오류({type(exc).__name__})", UNEXPECTED_TODO)
        raise
    return USAGE
