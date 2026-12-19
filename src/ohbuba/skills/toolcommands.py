"""`/도구` 명령(2E-4t). 사용자가 직접 입력한 명령으로만 상태를 바꾼다.

- 읽기(R0): `/도구`(목록), `/도구 보기 <이름>`. 원격(Telegram, LAN 웹)에서는 이름 목록만 보여 준다.
- 바꾸기(사용자 입력만): 만들기, 검토, 끄기, 켜기, 되돌리기, 삭제, 가져오기. 원격에서는 모두 거부한다.
  말 명령은 목록·보기·끄기와 초안 만들기를 부를 수 있다. 승인·켜기는 사용자가 로컬 검토 카드에서만 한다.
- `skills.tools_enabled`가 꺼져 있으면 목록 대신 켜는 방법을 알려 준다(켜기는 이 컴퓨터의 설정 화면에서 경고를 읽고 한다).
"""

from __future__ import annotations

from typing import Any

from ohbuba.errors import ToolError
from ohbuba.skills.commands import state_of
from ohbuba.skills.review import schedule_remote_text
from ohbuba.skills.toolmeta import ACCESS_LABELS, RISK_LABELS

REMOTE_REFUSED = "도구 만들기·검토·켜기·끄기·되돌리기·삭제·가져오기는 이 컴퓨터(CLI나 이 컴퓨터의 웹 화면)에서 해 주세요."
MODEL_REFUSED = "이 도구 명령은 사용자가 직접 입력해야 합니다. 모델은 도구를 만들거나 켜거나 바꿀 수 없습니다."
USAGE = ("사용법: /도구 · /도구 보기 <이름> · /도구 만들기 <설명> · /도구 검토 [초안ID|이름] · /도구 끄기|켜기 <이름> · "
         "/도구 되돌리기 <이름> [버전] · /도구 삭제 <이름> 확인 · /도구 가져오기 <로컬 경로>")
SUBS = ("목록", "보기", "만들기", "검토", "끄기", "켜기", "되돌리기", "삭제", "가져오기")
DISABLED_HELP = ("사용자 도구가 꺼져 있습니다(skills.tools_enabled). 켜려면 이 컴퓨터의 웹 설정 화면 '스킬과 도구'에서 "
                 "'사용자 도구'를 켜거나(경고를 보여 준 뒤 켭니다) 설정 파일의 skills.tools_enabled를 true로 바꿉니다. "
                 "켜기 전에 경고를 읽어 주세요: 도구는 사용자 계정 권한으로 코드를 실행하며 샌드박스가 없어 "
                 "파일·네트워크를 실제로 막지 못합니다. 이 설정은 모델이 바꿀 수 없습니다.")


def _risk(item: dict[str, Any]) -> str:
    risk = item.get("risk") or "medium"
    return RISK_LABELS.get(risk, risk)


def _list(kernel: Any, *, remote: bool) -> str:
    store = kernel.user_tools().store
    if not store.settings.tools_enabled:
        return "사용자 도구가 꺼져 있습니다. 켜는 것은 이 컴퓨터에서 합니다." if remote else DISABLED_HELP
    items = sorted(store.entries(), key=lambda i: i["name"])
    if remote:  # 원격에서는 이름만(설명·코드는 이 컴퓨터에서)
        names = [i["name"] for i in items if i.get("enabled") and i.get("status") != "mismatch"]
        return ("승인된 도구: " + ", ".join(names)) if names else "승인된 도구가 없습니다."
    lines = []
    for item in items:
        meta = store.read_meta(item["name"])
        desc = meta.description if meta else "(읽을 수 없음)"
        used = f", 실행 {item.get('use_count') or 0}회(그중 실패 {item.get('fail_count') or 0}회)"
        if item.get("last_used"):
            used += f"(마지막 {item['last_used']})"
        lines.append(f"- {item['name']} v{item.get('version')} [{state_of(item)}, 위험 {_risk(item)}]: {desc}{used}")
    drafts = store.drafts()
    if drafts:
        lines.append(f"검토 대기 초안 {len(drafts)}개: " + ", ".join(f"{d.id}({d.meta.get('name') or '?'})" for d in drafts)
                     + " → /도구 검토 <초안ID>")
    if not lines:
        return "승인된 도구가 없습니다. `/도구 만들기 <설명>`으로 시작할 수 있습니다."
    return "\n".join(lines)


def _show(kernel: Any, name: str, *, remote: bool) -> str:
    if remote:
        return "도구 내용은 이 컴퓨터에서 볼 수 있습니다. 원격에서는 `/도구`로 이름 목록만 봅니다."
    store = kernel.user_tools().store
    item = store.entry(name)
    if item is None:
        return f"`{name}`이라는 도구가 없습니다. /도구 로 목록을 보세요."
    meta = store.read_meta(name)
    files = store.active_files(name)
    head = [f"{name} v{item.get('version')} [{state_of(item)}] 승인 {item.get('approved_at', '')}",
            f"실효 위험: {_risk(item)} (선언 {RISK_LABELS.get(item.get('declared_risk') or '', item.get('declared_risk') or '?')}"
            + (", 읽기 확인함" if item.get("read_confirmed") else "") + ")"]
    if meta is not None:
        head += [f"모델에게 보이는 이름: user_{meta.name}", f"설명: {meta.description}", f"쓰지 말 것: {meta.not_for}",
                 "명령: " + " ".join(meta.command),
                 f"선언: 예약 허용 {'예' if meta.schedule_ok else '아니오'} · 원격 허용 {'예' if meta.remote_ok else '아니오'} · "
                 f"시간 제한 {meta.timeout_sec}초", "지금 설정: " + schedule_remote_text(meta, store.settings)]
        for p in meta.params:
            access = f", {ACCESS_LABELS.get(p.access, p.access)}" if p.access else ""
            head.append(f"  입력 {p.name}({p.type}{access}{'' if p.required else ', 선택'}): {p.description}")
    versions = ", ".join(f"v{h.get('version')}" for h in item.get("history") or [])
    if versions:
        head.append(f"보관한 이전 버전: {versions}")
    body = "\n\n".join(f"--- {rel} ---\n{text}" for rel, text in sorted(files.items()))
    return "\n".join(head) + "\n\n" + body


def handle(rest: str, kernel: Any, *, remote: bool, by_model: bool = False) -> str:
    sub, _, arg = rest.strip().partition(" ")
    arg = arg.strip()
    if not sub or sub == "목록":
        return _list(kernel, remote=remote)
    if sub == "보기":
        return _show(kernel, arg, remote=remote) if arg else "사용법: /도구 보기 <이름>"
    if sub not in SUBS:
        return USAGE
    if by_model and sub != "끄기":
        return MODEL_REFUSED
    if remote:
        return REMOTE_REFUSED
    store = kernel.user_tools().store
    if sub in ("만들기", "검토", "켜기", "가져오기") and not store.settings.tools_enabled:
        return DISABLED_HELP
    try:
        if sub == "만들기":
            if not arg:
                return "사용법: /도구 만들기 <어떤 일을 하는 도구인지 설명>"
            return kernel.start_tool_create(arg)
        if sub == "검토":
            return kernel.review_tool(arg)
        if sub == "끄기":
            store.set_enabled(arg, False, by="model" if by_model else "user")
            return f"도구 `{arg}`을(를) 껐습니다. 지우지 않았고 `/도구 켜기 {arg}`로 다시 켤 수 있습니다(목록은 새 대화부터 바뀝니다)."
        if sub == "켜기":
            store.set_enabled(arg, True, by="user")
            return f"도구 `{arg}`을(를) 켰습니다. 모델의 도구 목록에는 다음 새 대화부터 보입니다."
        if sub == "되돌리기":
            name, _, ver = arg.partition(" ")
            version = int(ver.strip().lstrip("vV")) if ver.strip() else None
            item = store.rollback(name, version)
            return (f"도구 `{name}`을(를) 이미 승인했던 v{item['version']}(으)로 되돌렸습니다(보관한 해시를 다시 대조함). "
                    "읽기 확인과 이 도구의 허용 규칙은 다시 받아야 합니다.")
        if sub == "삭제":
            name, _, confirm = arg.partition(" ")
            if not name:
                return "사용법: /도구 삭제 <이름> 확인"
            if store.entry(name) is None:
                return f"`{name}`이라는 도구가 없습니다."
            if confirm.strip() != "확인":
                return (f"도구 `{name}`을(를) 지울까요? 휴지통에 {store.settings.trash_days}일 보관한 뒤 영구 삭제하고, "
                        f"이 도구의 허용 규칙도 지웁니다. 지우려면 `/도구 삭제 {name} 확인`을 입력하세요.")
            store.delete(name)
            kernel.drop_tool_rules(name)
            return f"도구 `{name}`을(를) 휴지통으로 보냈습니다({store.settings.trash_days}일 뒤 영구 삭제)."
        if sub == "가져오기":
            if not arg:
                return "사용법: /도구 가져오기 <로컬 경로>(URL은 받지 않습니다)"
            draft = store.import_path(arg, cwd=kernel.workspace_root())
            return kernel.review_tool(draft.id)
    except (ToolError, ValueError) as exc:
        if isinstance(exc, ToolError):
            return f"{exc.what}: {exc.why}" + (f" {exc.next_step}" if exc.next_step else "")
        return USAGE
    return USAGE
