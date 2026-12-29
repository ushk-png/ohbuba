"""`ohbuba web`: 웹 어댑터와 서버를 켜고, 작업 스레드가 게이트웨이 큐를 처리한다."""

from __future__ import annotations

import os
import signal
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from ohbuba import auth, interrupt, provider_select, workbench
from ohbuba.attachments.intake import Intake
from ohbuba.attachments.store import cleanup
from ohbuba.channel_commands import attach_telegram, register_channel_commands
from ohbuba.commands import handle_command
from ohbuba.compare import runner as compare_runner
from ohbuba.compare import web as compare_web
from ohbuba.config import ohbuba_home
from ohbuba.errors import ToolError
from ohbuba.gateway.labels import distinct_titles
from ohbuba.gateway.telegram.api import TelegramError
from ohbuba.gateway.web.adapter import WEB_CAPABILITIES, WEB_SECURITY, WebAdapter
from ohbuba.gateway.web.markdown import to_html
from ohbuba.gateway.web.server import WebServer
from ohbuba.kernel import (
    improve_flow,
    intent_hooks,
    knowhow_box,
    knowhow_effect,
    knowhow_link,
    prohibit_hooks,
)
from ohbuba.kernel.context import bind_conversation
from ohbuba.kernel.exit import uncounted_note
from ohbuba.models import claude_cli
from ohbuba.portinfo import explain_busy
from ohbuba.safety.secrets import redact
from ohbuba.supervisor import cases

REMOTE_CHARS = 80


def memory_api(kernel: Any, data: dict[str, Any], remote: bool) -> dict[str, Any]:
    """웹 '기억' 탭의 목록·검색과 수정·삭제·되돌리기. 동작은 `/기억` 명령과 같은 처리부를 거친다."""
    manager = kernel._memory
    op = data.get("op")
    knowhow = kernel._knowhow.store
    if op in knowhow_box.OPS:
        return knowhow_box.act(kernel, str(op), data, remote)
    if op == "knowhow_delete":
        found = knowhow.remove(str(data.get("id", "")))
        return {"message": "노하우를 삭제했습니다(다음 새 대화부터 반영)." if found else "없는 노하우입니다."}
    if op != "list":
        line = {"delete": f"삭제 {data.get('id', '')}", "undo": "되돌리기", "refresh": "새로고침",
                "update": f"수정 {data.get('id', '')} {data.get('text', '')}",
                "mode": f"모드 {data.get('mode', '')}"}[str(op)]
        return {"message": kernel.memory_command(line, remote=remote)}
    if remote and not manager.settings.remote_view:
        return {"items": [], "mode": manager.settings.save_mode, "note": "원격에서는 기억을 보여 주지 않도록 설정되어 있습니다."}
    q, kind = str(data.get("q", "")).strip(), str(data.get("kind", ""))
    entries = manager.search(q) if q else manager.store.active()
    if kind:
        entries = [e for e in entries if e.kind == kind]
    if remote and q:
        entries = entries[:5]
    items = [{"id": e.id, "kind": e.kind, "ts": e.ts, "scope": e.scope,
              "text": e.text[:REMOTE_CHARS] + "…" if remote and len(e.text) > REMOTE_CHARS else e.text} for e in entries]
    tips = [{"id": i.id, "ts": i.ts, "scope": i.scope, "tool": i.tool, "program": i.program, "code": i.code,
             "text": i.text[:REMOTE_CHARS] + "…" if remote and len(i.text) > REMOTE_CHARS else i.text}
            for i in reversed(knowhow.items()) if not q or q.lower() in i.text.lower()]
    box = {}
    if knowhow_link.setting(kernel) and not remote and not q:
        badges = knowhow_link.badges(kernel)
        tips = [{**t, "note": badges.get(t["id"], ""), "when": "" if t["tool"] else "요청에 맞을 때"} for t in tips]
        box = {"box": knowhow_box.view(kernel)}
    return {**box, "knowhow": tips[:5] if remote and q else tips,
            "items": items, "mode": manager.settings.save_mode, "problems": list(manager.store.problems), "editable": not remote}


def notice_api(kernel: Any, adapter: Any, op: str, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """알림 집계와 카드의 [무관함]·[실제 문제였음](하네스 묶음 3). 화면은 번호와 고른 값만 보내고, 사례 내용은 기록에서 만든다."""
    observer = kernel._observer
    if op == "stats":
        return 200, {"kinds": observer.notice_stats()}
    notice_id, mark = data.get("id"), data.get("mark")
    card = observer.notice_card(notice_id) if type(notice_id) is int else None
    if card is None or mark not in card["buttons"]:
        return 400, {"error": "알 수 없는 알림입니다"}
    case = None
    if mark == cases.REAL:
        date = datetime.fromtimestamp(card["ts"]).strftime("%Y-%m-%d")
        case = cases.build(date, card["run_id"], notice_id, card["kind"], card["signals"])
    try:
        cases.save(cases.path_in(ohbuba_home()), card["run_id"], notice_id, case)
    except (OSError, ValueError) as exc:
        return 500, {"error": f"사례를 저장하지 못했습니다({type(exc).__name__})"}
    observer.set_notice_mark(notice_id, card["run_id"], card["kind"], mark)
    adapter.update_notice_card(notice_id, mark)
    return 200, {"ok": True, "mark": mark}


def improve_api(kernel: Any, op: str, data: dict[str, Any], config_path: Path | None = None) -> tuple[int, dict[str, Any]]:
    """감독관 개선 후보·제안·장부(11-1~11-4). 단추는 server.py가 이 컴퓨터와 CSRF를 확인한 뒤에만 온다."""
    if op == "list":
        return 200, improve_flow.view(kernel)
    return improve_flow.act(kernel, op, data, config_path)


def approvals_api(kernel: Any, op: str, data: dict[str, Any], local: bool) -> tuple[int, dict[str, Any]]:
    """설정 화면의 승인 규칙 목록·삭제·초기화와 승인 기록 보기(2-C)."""
    from ohbuba.config import ohbuba_home
    from ohbuba.safety.approvallog import ApprovalLog

    rules = getattr(kernel, "_rules", None)
    if op == "log":
        count = data.get("count")
        n = int(count) if isinstance(count, str) and count.isdigit() and 1 <= int(count) <= 200 else 20
        return 200, {"rows": ApprovalLog(ohbuba_home(), enabled=False).recent(n)}
    if rules is None:
        return 404, {"error": "허용 규칙을 쓸 수 없습니다"}
    if op == "rules":
        now = rules.now()
        return 200, {"rules": [{**r.to_dict(), "text": r.describe(now)} for r in rules.all()], "warnings": list(rules.warnings),
                     "max": rules.cfg.max_rules}
    if not local:
        return 403, {"error": "이 컴퓨터에서 변경하세요"}
    if op == "delete":
        rid = data.get("id")
        return (200, {"deleted": rules.delete(rid)}) if isinstance(rid, int) and not isinstance(rid, bool) else (400, {"error": "번호가 필요합니다"})
    if op == "clear":
        if data.get("count") != rules.count():  # 화면에 보여 준 개수와 같을 때만 지운다(그사이 바뀌었으면 다시 확인)
            return 409, {"error": "규칙 개수가 바뀌었습니다. 목록을 다시 보고 지우세요.", "count": rules.count()}
        return 200, {"cleared": rules.clear()}
    return 400, {"error": "알 수 없는 요청입니다"}


def skills_api(kernel: Any, op: str, data: dict[str, Any], local: bool) -> tuple[int, dict[str, Any]]:
    """설정 화면의 "스킬" 묶음(2-E). 목록은 읽기. 바꾸는 일은 서버가 슬래시 명령으로 바꿔 작업 순서에 넣는다(이 컴퓨터에서만)."""
    from ohbuba.skills.commands import state_of
    from ohbuba.skills.meta import AUTO_SUMMARY, NAMES_ONLY_NOTICE

    store = kernel.skills_store()
    if op == "list":
        rows = []
        for item in sorted(store.entries(), key=lambda i: i["name"]):
            meta = store.read_meta(item["name"])
            rows.append({"name": item["name"], "description": meta.description if meta and local else "",
                         "summary": (meta.summary or AUTO_SUMMARY) if meta and local else "",
                         "version": item.get("version"), "state": state_of(item), "enabled": bool(item.get("enabled")),
                         "mismatch": item.get("status") == "mismatch", "last_used": item.get("last_used", ""),
                         "use_count": int(item.get("use_count") or 0), "approved_at": item.get("approved_at", ""),
                         "versions": [h.get("version") for h in item.get("history") or []],
                         "origin": "가져옴" if item.get("source_hash") else "직접 만듦",
                         "unusable": _skill_unusable(item, store.settings.enabled)})
        drafts = [{"id": d.id, "name": d.meta.get("name", ""), "mode": d.meta.get("mode", ""), "created": d.meta.get("created", ""),
                   "origin": "가져옴" if d.meta.get("source") and not d.meta.get("rereview") else "직접 만듦",
                   "unusable": "승인 전"}
                  for d in store.drafts()] if local else []
        if not local:  # 원격은 이름 목록만
            rows = [{"name": r["name"], "state": r["state"]} for r in rows if r["enabled"] and not r["mismatch"]]
        usable = sum(1 for r in rows if r.get("enabled") and not r.get("mismatch"))
        names_only = NAMES_ONLY_NOTICE.format(n=store.settings.find_threshold) \
            if usable > store.settings.find_threshold else ""
        return 200, {"skills": rows, "drafts": drafts, "local": local, "enabled": store.settings.enabled,
                     "names_only": names_only}
    if not local:
        return 403, {"error": "스킬은 이 컴퓨터에서 관리합니다"}
    name = str(data.get("name") or "").strip()
    target = str(data.get("id") or name).strip()
    if op == "view" and name:
        if store.entry(name) is None:
            return 404, {"error": "그 스킬이 없습니다"}
        return 200, {"name": name, "files": store.active_files(name)}
    if op == "opinion":  # F3 [모델 의견 보기]: 이 컴퓨터에서만, 모델 1번, 결과는 카드 안 표시용(판정·해시·승인 무관)
        from ohbuba.skills.check import draft_opinion

        return draft_opinion(kernel, target)
    lines = {"on": f"/스킬 켜기 {name}", "off": f"/스킬 끄기 {name}", "delete": f"/스킬 삭제 {name} 확인",
             "review": f"/스킬 검토 {target}"}
    if op == "rollback":
        ver = data.get("version")
        lines["rollback"] = f"/스킬 되돌리기 {name}" + (f" {int(ver)}" if isinstance(ver, int) and not isinstance(ver, bool) else "")
    line = lines.get(op)
    if line is None or not target or any(ch.isspace() for ch in target):
        return 400, {"error": "알 수 없는 요청입니다"}
    return 200, {"line": line}


def _skill_unusable(item: dict[str, Any], feature_on: bool) -> str:
    """스킬 줄의 '사용할 수 없는 이유'(E5). 이미 있는 상태(켜짐, 해시 일치, 스킬 기능)에서 계산한 글이다. 쓸 수 있으면 빈 글."""
    if item.get("status") == "mismatch":
        why = "승인한 내용과 다름(다시 검토 필요)"
    elif not item.get("enabled"):
        why = "꺼져 있음"
    else:
        why = ""
    if not feature_on:
        why = "스킬 기능이 꺼져 있음" + (" · " + why if why else "")
    return why


CONNECTED_LIMIT = 500  # 구역(종류)마다 응답에 넣는 최대 개수. 넘으면 목록 없이 개수만 준다(2F-10B)
CONNECTED_DESC_MAX = 200  # 설명은 잘라서 준다(화면에서도 글자로만 그린다)
_BUILTIN_KINDS = (("files_", "파일"), ("shell_", "셸"), ("git_", "git"), ("web_", "웹"), ("memory_", "기억"),
                 ("session_", "대화"), ("plan_", "대화"), ("ledger_", "대화"), ("schedule_", "예약"),
                 ("skill_", "스킬·도구 보조"), ("tool_", "스킬·도구 보조"), ("app_", "스킬·도구 보조"))


def _cut(text: Any) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= CONNECTED_DESC_MAX else text[:CONNECTED_DESC_MAX - 1] + "…"


def _builtin_rows(kernel: Any) -> list[dict[str, Any]]:
    """내장 도구: 기본 도구 목록(default_registry)에서 이름, 설명 첫 줄, 읽기 전용/쓰기, 승인 분류를 읽는다."""
    from ohbuba.safety.scope import LABELS, Scope
    from ohbuba.tools.registry import default_registry

    registry = default_registry()
    rows = []
    for name in sorted(registry._tools):
        tool = registry.get(name)
        scope = getattr(tool, "approval_scope", Scope.UNKNOWN)
        scope = getattr(scope, "value", scope)
        kind = next((label for prefix, label in _BUILTIN_KINDS if name.startswith(prefix)), "기타")
        first = (tool.description() or "").strip().splitlines()
        rows.append({"name": name, "kind": kind, "description": _cut(first[0] if first else ""),
                     "access": "읽기 전용" if scope == Scope.READ else "쓰기",
                     "risk": LABELS.get(scope, str(scope))})
    return rows


def _state_label(row: dict[str, Any]) -> str:
    state = str(row.get("state") or "")
    return "사용 중" if state == "켜짐" else state


def _section(rows: list[dict[str, Any]], drafts: list[dict[str, Any]], *, local: bool, enabled: bool,
             skills: bool) -> dict[str, Any]:
    """사용자 도구나 스킬 구역: 이미 있는 목록 응답(/api/tools, /api/skills)의 줄에서 보일 칸만 고른다."""
    items = []
    for row in rows:
        item = {"name": row.get("name", ""), "state": _state_label(row)}
        if local:
            item["description"] = _cut(row.get("description", ""))
            item["mismatch"] = bool(row.get("mismatch"))
            if "risk" in row:
                item["risk"] = row["risk"]
            if skills and row.get("origin"):
                item["origin"] = row["origin"]
        items.append(item)
    for d in drafts if local else []:
        item = {"name": d.get("name", ""), "state": "검토 대기", "description": "", "draft": True}
        if skills and d.get("origin"):
            item["origin"] = d["origin"]
        items.append(item)
    out: dict[str, Any] = {"count": len(items), "enabled": enabled}
    if len(items) > CONNECTED_LIMIT:
        out.update({"items": [], "over_limit": True})
    else:
        out["items"] = items
    return out


def connected_api(kernel: Any, local: bool) -> dict[str, Any]:
    """사이드바 '연결된 도구'(2F-10B): 내장 도구, 사용자 도구, 스킬, 외부 앱을 읽기만 해서 한 번에 준다.

    사용자 도구·스킬·외부 앱은 이미 있는 목록 함수(tools_api, skills_api, apps_api)를 그대로 불러 원격 규칙도 같다.
    이름·설명·상태·등급·구분만 내보내고 코드, 환경 변수, 경로, 비밀 값은 넣지 않는다. 어떤 값으로도 상태를 바꾸지 않는다.
    """
    builtin = _builtin_rows(kernel)
    builtin_out: dict[str, Any] = {"count": len(builtin)}
    if len(builtin) > CONNECTED_LIMIT:
        builtin_out.update({"groups": [], "over_limit": True})
    else:
        groups: dict[str, list[dict[str, Any]]] = {}
        for row in builtin:
            groups.setdefault(row["kind"], []).append({k: v for k, v in row.items() if k != "kind"})
        order = list(dict.fromkeys([label for _, label in _BUILTIN_KINDS] + ["기타"]))  # 종류 순서는 정해 둔 순서대로
        builtin_out["groups"] = [{"kind": kind, "tools": groups[kind]} for kind in order if kind in groups]
    _, tools = tools_api(kernel, "list", {}, local)
    _, skills = skills_api(kernel, "list", {}, local)
    apps = apps_api(kernel, local)
    app_rows = []
    for a in apps.get("apps") or []:
        row: dict[str, Any] = {"name": a.get("name", ""), "state": a.get("state", ""), "mismatch": bool(a.get("mismatch"))}
        if local:  # 이전 화면과 같이 버전과 켜진 도구 이름을 보인다(원격은 이름·상태만)
            row["version"] = a.get("version")
            row["description"] = _cut((f"{a['package']} · " if a.get("package") else "")
                                     + "도구: " + (", ".join(a.get("tools") or []) or "없음")) if "tools" in a else ""
        app_rows.append(row)
    apps_out: dict[str, Any] = {"count": len(app_rows), "enabled": apps.get("enabled", True), "label": apps.get("label", "")}
    apps_out.update({"items": [], "over_limit": True} if len(app_rows) > CONNECTED_LIMIT else {"items": app_rows})
    return {"local": local, "builtin": builtin_out,
            "tools": _section(tools.get("tools") or [], tools.get("drafts") or [], local=local,
                              enabled=bool(tools.get("enabled", True)), skills=False),
            "skills": _section(skills.get("skills") or [], skills.get("drafts") or [], local=local,
                               enabled=bool(skills.get("enabled", True)), skills=True),
            "apps": apps_out}


def apps_api(kernel: Any, local: bool) -> dict[str, Any]:
    """사이드바 '연결된 도구'의 외부 앱 목록(읽기만). 원격은 켜진 앱의 이름과 상태만."""
    from ohbuba.apps.commands import _state

    ctx = kernel.apps()
    rows = []
    for item in ctx.store.entries():
        usable = item.get("enabled") and item.get("status") != "mismatch"
        if not local and not usable:
            continue
        row: dict[str, Any] = {"name": item["name"], "state": _state(item), "enabled": bool(item.get("enabled")),
                               "mismatch": item.get("status") == "mismatch"}
        if local:
            meta = ctx.store.meta(item["name"])
            row.update({"quiet_all": bool(item.get("quiet_all")), "risk": meta.risk if meta else "high"})
            row.update({"version": item.get("version"), "package": item.get("package"),
                        "approved": bool(item.get("tools_approved_at")), "mismatch_reason": item.get("mismatch_reason", ""),
                        "use_count": int(item.get("use_count") or 0), "fail_count": int(item.get("fail_count") or 0),
                        "last_used": item.get("last_used", ""),
                        "tools": [t.get("model_name") for t in item.get("tools") or [] if t.get("enabled")]})
        rows.append(row)
    from ohbuba.apps.names import LABEL

    return {"apps": rows, "local": local, "enabled": ctx.settings.enabled, "label": LABEL}


def apps_write(kernel: Any, op: str, data: dict[str, Any], local: bool) -> tuple[int, dict[str, Any]]:
    """설정 화면의 외부 앱 단추. 직접 바꾸지 않고 `/외부앱` 명령 한 줄로 바꿔 작업 순서에 넣게 돌려준다(이 컴퓨터에서만)."""
    from ohbuba.apps.names import COMMAND

    if not local:
        return 403, {"error": "외부 앱은 이 컴퓨터에서 관리합니다"}
    name = str(data.get("name") or "")
    words = {"on": "켜기", "off": "끄기", "review": "검토", "delete": "삭제", "quiet_on": "묻지않기", "quiet_off": "묻지않기"}
    tail = {"delete": " 확인", "quiet_on": " 켜기 확인", "quiet_off": " 끄기"}
    if op not in words or kernel.apps().store.entry(name) is None:
        return 400, {"error": "알 수 없는 요청입니다"}
    if op in ("delete", "quiet_on") and data.get("confirm") is not True:
        return 400, {"error": "확인이 필요합니다"}
    return 200, {"line": f"{COMMAND} {words[op]} {name}{tail.get(op, '')}"}


def tools_api(kernel: Any, op: str, data: dict[str, Any], local: bool) -> tuple[int, dict[str, Any]]:
    """설정 화면 "스킬과 도구"의 도구 목록(2-E 도구). 목록은 읽기. 바꾸는 일은 슬래시 명령으로 작업 순서에 넣는다(이 컴퓨터에서만)."""
    from ohbuba.skills.commands import state_of
    from ohbuba.skills.toolmeta import RISK_LABELS

    store = kernel.user_tools().store
    if op == "list":
        rows = []
        for item in sorted(store.entries(), key=lambda i: i["name"]):
            meta = store.read_meta(item["name"])
            rows.append({"name": item["name"], "description": meta.description if meta and local else "",
                         "version": item.get("version"), "state": state_of(item), "enabled": bool(item.get("enabled")),
                         "mismatch": item.get("status") == "mismatch",
                         "risk": RISK_LABELS.get(item.get("risk") or "medium", item.get("risk") or ""),
                         "last_used": item.get("last_used", ""), "use_count": int(item.get("use_count") or 0),
                         "fail_count": int(item.get("fail_count") or 0), "approved_at": item.get("approved_at", ""),
                         "versions": [h.get("version") for h in item.get("history") or []]})
        drafts = [{"id": d.id, "name": d.meta.get("name", ""), "mode": d.meta.get("mode", ""), "created": d.meta.get("created", "")}
                  for d in store.drafts()] if local else []
        if not local:  # 원격은 이름 목록만
            rows = [{"name": r["name"], "state": r["state"]} for r in rows if r["enabled"] and not r["mismatch"]]
        return 200, {"tools": rows, "drafts": drafts, "local": local, "enabled": store.settings.tools_enabled}
    if not local:
        return 403, {"error": "도구는 이 컴퓨터에서 관리합니다"}
    name = str(data.get("name") or "").strip()
    target = str(data.get("id") or name).strip()
    if op == "view" and name:
        if store.entry(name) is None:
            return 404, {"error": "그 도구가 없습니다"}
        return 200, {"name": name, "files": store.active_files(name)}
    lines = {"on": f"/도구 켜기 {name}", "off": f"/도구 끄기 {name}", "delete": f"/도구 삭제 {name} 확인",
             "review": f"/도구 검토 {target}"}
    if op == "rollback":
        ver = data.get("version")
        lines["rollback"] = f"/도구 되돌리기 {name}" + (f" {int(ver)}" if isinstance(ver, int) and not isinstance(ver, bool) else "")
    line = lines.get(op)
    if line is None or not target or any(ch.isspace() for ch in target):
        return 400, {"error": "알 수 없는 요청입니다"}
    return 200, {"line": line}


CACHE_COST_NOTE = "모델이나 추론 강도를 바꾸면 프롬프트 캐시가 새로 쓰여 한 번 비용이 더 들 수 있습니다."
CONTEXT_RANGE = (4096, 2_000_000)  # 컨텍스트 창(작업 세트 상한) 입력 범위. 설정 스키마의 범위와 같다(E2)
# 실제 동작(kernel.choose_model, _switch_conversation, 예약 실행기)에 맞춘 적용 범위 문구
MODEL_SCOPE_NOTE = ("[적용]을 누르면 지금 대화의 다음 메시지부터 이 모델을 씁니다(텔레그램 대화의 모델은 텔레그램에서 /model로 따로 바꿉니다). "
                    "작업 중이면 그 작업이 끝난 뒤 적용됩니다. 새 대화를 시작하면 설정의 기본 모델로 돌아가고, 예약 실행은 기본 모델을 씁니다.")
CONTEXT_SCOPE_NOTE = ("컨텍스트 창은 설정 파일에 저장되어 다시 켜도 유지되고, 지금 대화에는 다음 모델 호출부터 적용됩니다. "
                      "예산과 한도 설정은 바뀌지 않습니다.")


def _context_value(raw: Any) -> tuple[int | None, str]:
    """컨텍스트 창 입력을 서버에서 검사한다(화면 검사만으로 끝내지 않는다). 숫자가 아니거나 범위 밖이면 이유를 돌려준다."""
    low, high = CONTEXT_RANGE
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None, f"컨텍스트 창은 숫자(정수)로 적어야 합니다({low:,}~{high:,} 토큰)"
    if not low <= raw <= high:
        return None, f"컨텍스트 창은 {low:,}~{high:,} 토큰 사이여야 합니다(받은 값 {raw:,})"
    return raw, ""


def apply_context(kernel: Any, value: int) -> bool:
    """저장한 컨텍스트 창을 실행 중인 커널에 넣는다(다음 모델 호출부터). 넣은 뒤 다시 읽어 맞을 때만 True."""
    kernel.config.raw.setdefault("context", {})["working_set_max_tokens"] = value
    kernel.clear_raised_caps()  # 어느 대화에서 올려 둔 상한도 비워 새 설정 값이 바로 적용된다
    return kernel.config.context_max_tokens == value and kernel._context_cap == value


def model_api(kernel: Any, op: str, data: dict[str, Any], local: bool) -> tuple[int, dict[str, Any]]:
    """입력창 옆 모델·추론 강도·컨텍스트 창. 보기는 어디서나, 바꾸기는 이 컴퓨터에서 [적용]을 눌렀을 때만(E2).

    서버가 목록 밖 모델(연결되지 않은 공급자의 모델 포함)과 범위 밖 컨텍스트 창을 거부한다. 하나라도 틀리면 아무것도 바꾸지 않는다."""
    from ohbuba.models.provider import REASONING_LABELS, check_model_choice, model_catalog

    provider = kernel._provider  # 지금 대화의 공급자(설정을 바꿔도 진행 중인 대화는 그대로)
    if op == "set":
        if not local:
            return 403, {"error": "이 컴퓨터에서 변경하세요"}
        has_model, has_context = "model" in data, "context" in data
        if not has_model and not has_context:
            return 400, {"error": "바꿀 항목이 없습니다"}
        model, effort = data.get("model"), data.get("effort", "")
        if has_model:
            if not isinstance(model, str) or not isinstance(effort, str):
                return 400, {"error": "모델과 추론 강도가 필요합니다"}
            problem = check_model_choice(provider, model, effort)
            if problem is not None:
                return 400, {"error": problem}
        context = None
        if has_context:
            context, problem = _context_value(data.get("context"))
            if context is None:
                return 400, {"error": problem}
            from ohbuba import config_store
            from ohbuba.errors import ConfigError

            try:  # 설정 화면과 같은 저장 경로(스키마 범위 검사 포함)
                config_store.update({"context.working_set_max_tokens": context}, path=getattr(kernel, "config_path", None))
            except ConfigError as exc:
                return 400, {"error": exc.format().splitlines()[0]}
            apply_context(kernel, context)
        result = "saved"
        if has_model:
            try:
                result = kernel.choose_model(model, effort)
            except ValueError as exc:
                return 400, {"error": str(exc)}
        return 200, {"result": result, **_model_view(kernel, provider, model_catalog, REASONING_LABELS)}
    return 200, _model_view(kernel, provider, model_catalog, REASONING_LABELS)


def _model_view(kernel: Any, provider: str, model_catalog: Any, labels: dict[str, str]) -> dict[str, Any]:
    pending = kernel.pending_model
    return {
        "models": [{"name": m.name, "reasoning": [{"value": v, "label": labels.get(v, v)} for v in m.reasoning],
                    "reasoning_note": m.reasoning_note if not m.reasoning else ""} for m in model_catalog(provider)],
        "model": kernel.model_name, "effort": kernel.reasoning_effort, "provider": provider,
        "pending": {"model": pending[0], "effort": pending[1]} if pending else None,
        "busy": kernel.is_busy(), "cache_note": CACHE_COST_NOTE, "scope_note": MODEL_SCOPE_NOTE,
        "context": kernel.config.context_max_tokens, "context_range": list(CONTEXT_RANGE), "context_note": CONTEXT_SCOPE_NOTE,
    }


def short_path(path: str) -> str:
    """화면에 보이는 경로를 홈 아래면 `~/…`로 줄인다(계정 이름이 든 홈 경로를 보이지 않는다)."""
    home = str(Path.home())
    if path == home or path.startswith(home + os.sep):
        return "~" + path[len(home):]
    return path


def run_info(kernel: Any, gateway: Any, workdir: str, schedule_on: bool) -> dict[str, Any]:
    """설정의 읽기 전용 '실행 정보'(E4). 켜짐 여부와 줄인 작업 폴더만 담는다(토큰·쿠키·환경변수·인증 값·계정 이름은 넣지 않는다)."""
    features = [("웹", True), ("Telegram", gateway.status.get("telegram") == "connected"), ("예약", schedule_on),
                ("도구", bool(kernel.user_tools().store.settings.tools_enabled)),
                ("스킬", bool(kernel.skills_store().settings.enabled))]
    return {"workdir": short_path(workdir), "features": [{"label": k, "on": v} for k, v in features]}


def live_appliers(gateway: Any, kernel: Any, schedules: Any = None) -> dict[str, Any]:
    """설정 화면에서 저장한 값 중 실행 중인 서버에 바로 넣을 수 있는 항목. 넣은 뒤 다시 읽어 맞을 때만 True.

    여기 없는 항목은 시작할 때 한 번 읽으므로 "저장됨, 재시작 후 적용"으로 표시된다(config_apply)."""
    from ohbuba.gateway.hub import MODES
    from ohbuba.memory.manager import MODES as MEMORY_MODES

    def default_mode(key: str, value: Any) -> bool:
        if value not in MODES or value == "auto":
            return False
        gateway.approval_default = value  # 지금 세션의 모드는 그대로(입력창 옆 선택이 정한다)
        return gateway.approval_default == value

    def save_mode(key: str, value: Any) -> bool:
        settings = kernel._memory.settings
        if value not in MEMORY_MODES:
            return False
        settings.save_mode = value
        return kernel._memory.settings.save_mode == value

    def browser(key: str, value: Any) -> bool:
        return True  # 화면 설정은 브라우저가 저장 응답 직후 다시 읽어 적용한다

    def limits(key: str, value: Any) -> bool:
        """한도 재검토 설정(Rev 2.3): 실행 중인 설정 사본에 넣는다. 다음 한도 도달부터 쓰이며, 다시 읽어 맞을 때만 True."""
        node: Any = kernel.config.raw
        *parents, leaf = key.split(".")
        for part in parents:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        node[leaf] = value
        return node.get(leaf) == value

    def commands(key: str, value: Any) -> bool:
        """말 명령 설정(Rev 2.4). 끄는 것·확인 방식·개수·기록은 바로 적용. 켜는 것은 도구 정의를 시작할 때 정하므로 재시작 뒤 적용."""
        done = limits(key, value)
        return done and not (key == "commands.natural_language" and value is True)

    def history(key: str, value: Any) -> bool:
        """대화 기록 설정(Rev 2.12): 바로 적용한다(보관 정리는 다음 시작 때 한다)."""
        from ohbuba.history import HistorySettings

        done = limits(key, value)
        kernel.history_settings = HistorySettings.from_raw(kernel.config.raw)
        if kernel._session_log is not None:
            kernel._session_log.title_chars = kernel.history_settings.title_chars
        return done

    def context(key: str, value: Any) -> bool:
        return key == "context.working_set_max_tokens" and _context_value(value)[0] is not None and apply_context(kernel, value)

    def schedule(key: str, value: Any) -> bool:
        """예약 설정: 값을 넣고 예약 루프를 켜거나 끄거나 다시 읽게 한다. 루프를 다룰 수 없으면 재시작 뒤 적용."""
        return limits(key, value) and schedules is not None and schedules.apply()

    return {"context.": context, "approvals.mode": default_mode, "memory.save_mode": save_mode, "ui.": browser,
            "limits.": limits, "commands.": commands, "history.": history,
            "supervisor.": limits,  # 계획 검토는 호출할 때 설정을 읽는다
            "guards.": limits, "plan.": limits, "reasoning.raise_on_failure": limits, "escalation.": limits,
            # 작업 방식: 도구 목록·지시문을 바꾸는 것(방법표·기어·여러 항목·질문 규칙)은 대화마다 고정해 둔 값이 있어 새 대화부터,
            # 나머지(신호·유형 어긋남·읽기 일의 수정 확인)는 부를 때마다 읽어 바로 적용된다
            "methods.": limits, "gear.": limits, "gear3.": limits, "signals.": limits, "multi_item.": limits,
            "ask_rules.": limits, "type_check.": limits, "read_write_check.": limits,
            "knowhow_link.": limits,
            "compare.": limits,
            # 확인 상태와 금지 확인은 부를 때마다 읽는다. 이해 기록은 도구 목록·지시문이 바뀌어 새 대화부터다
            "verify.": limits, "intent.": limits, "prohibit.": limits, "schedule.": schedule}  # 대화마다 고정해 두어 새 대화부터


def workbench_api(kernel: Any, gateway: Any, op: str, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """작업대(Rev 2.39) 읽기·쓰기. 서버가 쿠키·Origin·이 컴퓨터·CSRF를 확인한 뒤에만 부른다.
    대화 id는 화면이 보낸 값이 아니라 지금 커널의 대화 id를 쓴다(작업 창에서 보낸 말은 메인 대화와 같은 기록)."""
    message: str | None = None
    try:
        if op == "read":
            state = workbench.load()
        elif op == "paste":
            message = workbench.wrap_pasted_summary(data.get("text", ""))
            state = workbench.load()
        elif op == "continue":  # [이어서 작업]: 사용자가 누를 때만 새 대화를 열고 카드를 연결한다(카드는 꼬리에 자료로만 실린다)
            task = next((t for t in workbench.load()["tasks"] if t.get("id") == data.get("id")), None)
            if task is None or task.get("trashed_at") or task.get("status") == "done":
                raise workbench.WorkbenchError("이어서 작업할 수 있는 카드가 아닙니다")
            from ohbuba.history import new_one

            started = new_one(kernel, gateway)
            if not started.startswith("새 대화"):
                return 409, {"error": started}
            state = workbench.apply("chat", {"id": task["id"],
                                             "conversation_id": str(getattr(kernel, "conversation_id", "") or "")})
            state["notice"] = f"새 대화에 '{task['title']}' 카드를 자료로 붙였어요. 이어서 말해 보세요."
        else:
            body = dict(data)
            if op == "chat":
                body["conversation_id"] = str(getattr(kernel, "conversation_id", "") or "")
            state = workbench.apply(op, body)
    except workbench.WorkbenchError as exc:
        return 400, {"error": str(exc)}
    except OSError:
        return 500, {"error": "작업대 파일을 읽거나 쓰지 못했습니다"}
    from ohbuba.history import is_busy

    payload: dict[str, Any] = {
        "current": state["current"], "ui": state["ui"], "tasks": state["tasks"],
        "drafts": state.get("drafts", []), "paste_limit": workbench.MAX_PASTE_CHARS,
        "busy": bool(is_busy(kernel, gateway)), "conversation_id": str(getattr(kernel, "conversation_id", "")),
        "recent": _workbench_recent(kernel, state),
        "conversations": _workbench_conversations(kernel, state),
    }
    if message is not None:
        payload["message"] = message
    if state.get("notice"):
        payload["notice"] = state["notice"]  # 되돌리기 결과 한 줄(그대로 둔 칸 알림 포함)
    return 200, payload


def _workbench_conversations(kernel: Any, state: dict[str, Any]) -> dict[str, dict[str, Any] | None] | None:
    """카드에 연결된 대화의 화면용 이름: 첫 질문 앞 20자와 날짜. 지워진 대화는 None, 기록을 못 읽으면 전체가 None."""
    log = getattr(kernel, "_session_log", None)
    if log is None:
        return None
    ids = list(dict.fromkeys(str(e.get("value", "")) for t in state["tasks"]
                             for e in (t.get("links") or {}).get("conversations", [])))
    try:
        found = log.first_questions(ids)
    except Exception:  # noqa: BLE001 - 기록을 못 읽어도 카드는 보인다
        return None
    from ohbuba.sessionlog import make_title

    labels: dict[str, dict[str, Any] | None] = {
        cid: {"title": make_title(found[cid][0], 20) or "(제목 없음)", "ts": found[cid][1]} if cid in found else None
        for cid in ids}
    current = str(getattr(kernel, "conversation_id", "") or "")
    if current in labels and log.conversation(current) is None:  # 아직 한 줄도 기록되지 않은 지금 대화
        labels[current] = {"title": "지금 대화", "ts": None}
    return labels


def _workbench_recent(kernel: Any, state: dict[str, Any]) -> list[dict[str, str]]:
    """지금 작업에 연결된 마지막 대화의 최근 3줄(사용자 발화와 답변만)."""
    task = next((t for t in state["tasks"] if t.get("id") == state["current"]), None)
    convs = task["links"]["conversations"] if task else []
    log = getattr(kernel, "_session_log", None)
    if not convs or log is None:
        return []
    try:
        messages = log.messages_of(convs[-1]["value"])
    except Exception:  # noqa: BLE001 - 기록을 못 읽으면 줄 없이 보인다
        return []
    lines = [{"role": m["role"], "text": str(m.get("content") or "")[:300]} for m in messages
             if m.get("role") in ("user", "assistant") and isinstance(m.get("content"), str) and m.get("content")]
    return lines[-3:]


def conversation_roster(kernel: Any) -> list[dict[str, Any]]:
    """열려 있는 대화의 (번호, 색 순서, 구분되는 제목). 번호는 대화 자리의 순서라 대화가 살아 있는 동안 바뀌지 않는다."""
    contexts = [c for c in kernel.contexts if c.session is not None]
    ids = [c.session.conversation_id for c in contexts]
    titles = distinct_titles([(kernel.conversation_title(cid), cid) for cid in ids])
    return [{"id": cid, "number": n, "title": title} for n, (cid, title) in enumerate(zip(ids, titles, strict=True), 1)]


def history_api(kernel: Any, gateway: Any, op: str, data: dict[str, Any], local: bool) -> tuple[int, dict[str, Any]]:
    """웹 대화 기록 사이드바. 같은 네트워크의 다른 기기는 history.allow_lan이 켜져 있을 때만 읽는다(바꾸기는 이 컴퓨터만)."""
    from ohbuba import history

    if not local and not kernel.history_settings.allow_lan:
        return 403, {"error": history.LAN_REFUSAL}
    status, body = history.api(kernel, gateway, op, data, local=local)
    if op == "open" and status == 200:  # 지난 답변도 새 답변처럼 보이게. to_html은 전체를 이스케이프한 뒤 변환한다
        body["messages"] = [{**m, "html": to_html(m["text"])} if m["role"] == "assistant" else m for m in body["messages"]]
    return status, body


def _open_browser(url: str) -> None:
    """기본 브라우저로 이 컴퓨터의 화면 주소를 연다. 열지 못해도 서버는 계속 돈다."""
    try:
        import webbrowser

        webbrowser.open(url)
    except Exception:  # noqa: BLE001 - 브라우저가 없는 환경(서버, 원격 셸)
        pass


def run_web(args: Any, config: Any, gateway: Any, kernel: Any, observer: Any, audit: Any, session: Any,
            out: TextIO, err: TextIO, *, until: threading.Event | None = None, model: Any = None,
            clock: Any = None) -> int:
    cfg = config.raw["channels"]["web"]
    lan = bool(args.lan or cfg.get("lan"))
    port = args.port if args.port is not None else int(cfg["port"])

    def state() -> dict[str, Any]:
        info = kernel.status_info()
        cap = config.context_max_tokens
        pct = None if info.last_input_tokens is None else round(100 * info.last_input_tokens / cap)
        many = {}
        if len(kernel.contexts) >= 2:  # 대화가 둘 이상일 때만: 카드의 색·번호와 "다른 대화 승인 대기" 띠가 쓴다
            many = {"conversations": conversation_roster(kernel), "viewed_conversation": kernel.conversation_id}
        return {**many, "goal": info.goal, "remaining_steps": list(info.remaining_steps), "decisions": list(info.decisions), "requirements": list(info.requirements), "plan_status": info.plan_status,
                "spend_usd": info.spend_usd, "daily_cap_usd": info.daily_cap_usd, "context_pct": pct,
                "uncounted_note": uncounted_note(info.uncounted) if info.spend_usd is not None else "",
                "profile": kernel.profile, "model": kernel.model_name, "warnings": list(info.warnings),
                "resume": kernel.resume_command(), "intent": intent_hooks.view(kernel)}

    adapter = WebAdapter(config.approval_policy(), state_fn=state)
    adapter.memory_fn = lambda data, remote: memory_api(kernel, data, remote)
    adapter.approvals_fn = lambda op, data, local: approvals_api(kernel, op, data, local)
    adapter.model_fn = lambda op, data, local: model_api(kernel, op, data, local)
    adapter.provider_fn = lambda op, data, local: provider_select.provider_api(kernel, op, data, local)
    adapter.intent_fn = lambda data: intent_hooks.edit(kernel, data)
    adapter.prohibit_undo_fn = lambda undo_id: prohibit_hooks.undo(kernel, undo_id)
    kernel.prohibit_emit = lambda item: adapter._emit("item", item)
    kernel.move_emit = adapter.show_move_batch
    from ohbuba.kernel import verify_status
    adapter.rating_fn = lambda data: knowhow_effect.rate_api(kernel, data)
    adapter.type_stats_fn = lambda: verify_status.type_stats_api(kernel)
    adapter.history_fn = lambda op, data, local: history_api(kernel, gateway, op, data, local)
    adapter.workbench_fn = lambda op, data: workbench_api(kernel, gateway, op, data)
    adapter.notice_fn = lambda op, data: notice_api(kernel, adapter, op, data)
    adapter.improve_fn = lambda op, data: improve_api(kernel, op, data, config_path)
    compare_job = compare_runner.Runner()
    adapter.compare_fn = lambda op, data: compare_web.act(kernel, compare_job, op, data)
    adapter.skills_fn = lambda op, data, local: skills_api(kernel, op, data, local)
    adapter.tools_fn = lambda op, data, local: tools_api(kernel, op, data, local)
    adapter.apps_fn = lambda local: apps_api(kernel, local)
    adapter.apps_write_fn = lambda op, data, local: apps_write(kernel, op, data, local)
    adapter.connected_fn = lambda local: connected_api(kernel, local)
    from ohbuba.kernel.stopcard import StopCards

    stop_cards = StopCards(kernel, audit=lambda kind, **kw: kernel._audit.write(kind, **kw))
    stop_cards.emit, stop_cards.update = adapter.show_stop_card, adapter.update_stop_card
    adapter.stopcard_fn = stop_cards.act

    def on_conversation(cid: str, reason: str) -> None:
        """대화가 바뀌면(/정리, [새 대화], 이어가기) 화면의 대화를 비우고 한 줄로 알린다."""
        from ohbuba import history

        who = "텔레그램에서 새 대화를 시작함. " if kernel.conversation_origin == "telegram" else ""
        if reason == "new":
            note = who + "새 대화를 시작했습니다. " + history.SWITCH_NOTE
        elif reason == "view":  # 상한 2: 이미 열려 있는 대화를 보러 옮김(이어 붙이는 것 없음)
            note = history.LIVE_NOTE + " " + history.SWITCH_NOTE
        else:
            note = history.CACHE_NOTE + " " + history.SWITCH_NOTE
        adapter.reset_view(note, multi=kernel.max_conversations >= 2)
        if reason == "view" and gateway.queue.running is not None and gateway.progress_steps:  # 도는 대화의 진행 줄을 다시 보인다
            show_progress(gateway.progress_steps[-1], list(gateway.progress_steps))

    kernel.conversation_listeners.append(on_conversation)
    from ohbuba.schedule.web_api import ScheduleWeb

    adapter.schedule_fn = ScheduleWeb(lambda: config.raw, workdir=lambda: str(session.workspace.original_root),
                                      clock=clock)
    from ohbuba.gateway.web import exports

    adapter.files_fn = lambda: exports.result_listing(session, adapter.result_files)
    adapter.file_read_fn = lambda rel: exports.read_file(session, rel) if any(
        f["name"] == rel for f in exports.result_listing(session, adapter.result_files)) else None
    adapter.files_zip_fn = lambda: exports.make_zip(
        session, [f["name"] for f in exports.result_listing(session, adapter.result_files) if not f["byproduct"]])
    from ohbuba.schedule.runner import ScheduleSwitch, build_schedule_loop

    # 예약(2B-2). 설정 화면에서 켜고 끄면 재시작 없이 따른다. server는 아래에서 만든다(부를 때는 이미 있다)
    schedules = ScheduleSwitch(config, lambda: build_schedule_loop(
        config, model, observer, gateway, out, clock=clock, web_base=lambda: f"http://127.0.0.1:{server.port}"))
    adapter.runinfo_fn = lambda: run_info(kernel, gateway, str(session.workspace.original_root), schedules.active)
    gateway.connect("web", adapter, security=WEB_SECURITY, capabilities=WEB_CAPABILITIES, remote=False)
    persist = bool(os.environ.get("OHBUBA_PERSIST_SESSIONS"))  # 개발 실행·서비스: 재시작해도 로그인한 브라우저가 이어진다
    login_path = Path(os.environ["OHBUBA_LOGIN_FILE"]) if os.environ.get("OHBUBA_LOGIN_FILE") else None
    server = WebServer(adapter, host=str(cfg["host"]), port=port, lan=lan, audit=audit,
                       session_id=session.session_id,
                       session_file=ohbuba_home() / "web-sessions.json" if persist else None, login_file=login_path)
    register_channel_commands(gateway, kernel)  # /상태 /중지 /정리 /검토 /프로필(C4)
    config_path = getattr(args, "config_sub", None) or args.config
    # 텔레그램 전용 대화: 폰 메시지·명령은 그 대화에서만 돈다(나중에 화면에서 연결해도 같게 여기서 넣는다)
    kernel.conversation_id_listeners.append(gateway.sync_conversation)
    kernel.conversation_working = gateway.is_working
    gateway.channel_scopes["telegram"] = lambda: bind_conversation(gateway, kernel, kernel.channel_context("telegram"))
    def send_to_phone(filename: str, data: bytes) -> None:
        adapter_now = runtime.adapter
        if adapter_now is None:
            raise ToolError("파일을 보내지 않음", "Telegram이 연결되어 있지 않습니다.", "컴퓨터에서 확인하라고 알려 주세요.")
        try:
            adapter_now.send_file(filename, data)
        except TelegramError as exc:
            raise ToolError("파일을 보내지 못함", f"Telegram 오류({exc.code})", "컴퓨터에서 확인하라고 알려 주세요.") from None

    kernel.phone_sender = send_to_phone
    telegram = attach_telegram(config, gateway, err, config_path=config_path)
    from ohbuba.secret_store import TELEGRAM_TOKEN, SecretStore
    from ohbuba.telegram_runtime import TelegramRuntime
    runtime = TelegramRuntime(gateway, config_path=config_path, err=err)
    runtime.attach_initial(telegram, SecretStore().load(TELEGRAM_TOKEN)[0] if telegram is not None else None)
    server.telegram_runtime = runtime
    server.config_path = config_path
    kernel.config_path = config_path  # 설정 감시가 같은 파일을 본다(Rev 2.2)
    server.live_appliers = live_appliers(gateway, kernel, schedules)
    server.settings_audit = lambda kind, **kw: kernel._audit.write(kind, **kw)  # 설정 화면의 값 바꾸기를 감사 기록에 남긴다(2F-50 PR-3)
    from ohbuba.safety.modes import resolve_mode
    start_mode, moved = resolve_mode(config.raw)  # 옛 승인 수준은 읽기만 하고 지우지 않는다. 옮겼으면 처음에 한 줄로 알린다
    gateway.approval_default = gateway.approval_mode = start_mode
    if moved:
        gateway.notify(moved)

    def show_progress(step: dict[str, Any], steps: list[dict[str, Any]]) -> None:
        adapter._emit("progress_state", {"step": {k: v for k, v in step.items() if k != "at"},
                                        "steps": [{k: v for k, v in s.items() if k != "at"} for s in steps],
                                        "agent": server.agent_state()}, store=False)

    def on_progress(step: dict[str, Any], steps: list[dict[str, Any]]) -> None:
        # 상한 2: 보고 있지 않은 대화의 진행은 진행 줄에 섞지 않는다(목록의 "실행 중"으로 보인다)
        if kernel.max_conversations < 2 or step.get("conversation_id") in (None, "", adapter.viewed_conversation()):
            show_progress(step, steps)
        tg = runtime.adapter
        if getattr(gateway, "schedule_running", None):
            return  # 예약 실행의 단계는 이 컴퓨터 화면에만(Telegram에는 끝난 뒤 결과 한 줄만 간다)
        if tg is not None and hasattr(tg, "on_progress") and step.get("channel") == "telegram":
            tg.on_progress(step)

    gateway.progress_listeners.append(on_progress)
    server.connect_flow.ctx.config_path = config_path
    server.start()
    gateway.start()
    if port and server.port != port:  # 포트가 이미 쓰이면 누가 쓰는지 설명한다(그 프로그램을 끄지는 않는다)
        out.write(explain_busy(port, server.port) + "\n")
    previous = interrupt.consume()  # 지난 실행이 재시작·종료로 끊은 작업이 있으면 알린다
    if previous is not None:
        gateway.notify(previous[0], "web")
        if previous[1] != "web":
            gateway.notify(previous[0], previous[1])
    if telegram is not None:
        state = gateway.status.get("telegram")
        if state == "connected":
            out.write("Telegram도 함께 켰습니다.\n")
        else:  # 이유를 한 줄로(토큰 거부, 네트워크 등). 설정 화면의 연결 상태에도 같은 이유를 둔다
            runtime.last_error = runtime._probe(runtime.token or "") or "원인을 알아내지 못했습니다."
            out.write(f"Telegram을 켜지 못했습니다: {runtime.last_error} "
                      "고친 뒤 웹 화면 설정 > 연결에서 [다시 연결]을 누르세요. `ohbuba doctor`로 점검할 수도 있습니다.\n")
    adapter.start(gateway)
    out.write(f"웹 화면이 켜졌습니다: {server.open_url()}\n")
    from ohbuba.models.router import ProviderRouter

    if isinstance(model, ProviderRouter):
        model.set_notify(lambda text: gateway.notify(text, "web"))  # Claude 로그인 만료 예고
        if config.provider == "xai" and auth.load_token() is None:  # 로그인 전에도 켠다(첫 실행 안내가 방법을 보여 준다)
            out.write(f"아직 xAI에 로그인하지 않았습니다. 다른 터미널에서 `{auth.login_command()}`을 실행하세요. "
                      "다시 시작하지 않아도 로그인한 뒤부터 답합니다.\n")
        elif config.provider == "claude-cli":
            claude = claude_cli.status()
            if not claude.usable:
                out.write(f"아직 Claude에 로그인하지 않았습니다. 다른 터미널에서 `{claude_cli.login_command()}`을 실행하세요.\n")
            elif warning := claude.expiry_warning():
                gateway.notify(warning, "web")
    if lan:
        out.write("같은 네트워크의 다른 기기에서는 아래 주소를 여세요(이 주소의 토큰은 한 번만 쓸 수 있습니다). "
                  "http라 암호화되지 않으니 믿을 수 있는 망에서만 쓰세요.\n")
        for url in server.lan_urls():
            out.write(f"  {url}\n")
    if login_path is not None:  # 서비스: `ohbuba service status`가 읽는다(소유자 전용, 한 번 쓰면 지워진다)
        login_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(login_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(server.open_url())
    if login_path is None and not os.environ.get("OHBUBA_NO_BROWSER"):
        _open_browser(server.open_url())  # 실행하면 웹 화면이 바로 뜬다(서비스로 돌 때는 열지 않는다)
    out.write("끝내려면 Ctrl+C\n")
    out.flush()

    intake = Intake(config.raw, lambda: kernel._session.session_id, gateway.notify, provider=lambda: kernel._provider)  # 웹과 Telegram의 첨부가 같은 길로 들어온다
    adapter.attach_limits = intake.limits
    gateway.midrun_wired = True
    gateway.midrun_prepare = intake.prepare
    cleanup(intake.limits.keep_days)

    cut: dict[str, Any] = {}

    def handler(task: Any) -> None:
        notice = handle_command(task.text, kernel, observer, task.channel,
                                user=getattr(task, "user_id", None)) if task.text.startswith("/") else None
        if notice is not None:
            if notice:
                gateway.notify(notice, task.channel)
            return
        text, images = intake.prepare(task)
        if text:
            kernel.turn_origin = (task.channel, getattr(task, "user_id", None))  # 말 명령이 원격 규칙을 따르려고 읽는다
            try:
                kernel.handle(text, images)
                try:  # 한도 때문에 멈췄으면 제안 카드를 한 번 보인다(코드가 남긴 멈춤 기록으로만, 실패해도 작업은 계속)
                    stop_cards.offer(kernel.take_stop())
                except Exception:  # noqa: BLE001
                    pass
            except KeyboardInterrupt:  # 재시작·종료로 작업이 끊김: 표시를 남겨 다음 시작 때 알린다
                cut.update(channel=task.channel, running=True, waiting=gateway.queue.waiting(),
                           cards=len(adapter.pending_cards()))
                raise

    def on_term(signum: int, frame: Any) -> None:
        raise KeyboardInterrupt

    old_term = None
    if threading.current_thread() is threading.main_thread() and hasattr(signal, "SIGTERM"):
        old_term = signal.signal(signal.SIGTERM, on_term)  # 재시작·서비스 중지(SIGTERM)도 같은 방식으로 정리한다
    try:  # 켜져 있으면 작업 스레드가 쉴 때 예약을 실행한다. 실패해도 웹 서버는 계속(fail-open)
        schedules.apply()
    except Exception as exc:
        err.write(f"예약 실행을 켜지 못했습니다({type(exc).__name__}). 웹 화면은 계속 동작합니다.\n")

    gateway.log = err  # 작업 처리 중 내부 오류는 가려서 이 출력에 남긴다
    # 동시 대화(상한 2, 2F-54 PR 8b): 대화마다 작업 스레드를 둔다. 상한 1은 아래의 한 스레드 방식 그대로다
    multi = kernel._max_contexts > 1
    from ohbuba.gateway.conv_workers import run_one
    workers = None
    if multi:
        from ohbuba.gateway.conv_workers import ConversationWorkers

        workers = ConversationWorkers(gateway, kernel, handler)
    try:
        for note in kernel.recover_pending():  # 화면이 켜진 뒤에 묻는다. 그 사이 온 메시지는 큐에서 기다린다
            out.write(note + "\n")
            gateway.notify(note, "web")
        while until is None or not until.is_set():
            if workers is not None:
                try:
                    busy = workers.step()
                    if not busy:  # 사용자 작업이 없을 때만 예약을 시작한다
                        schedules.step(user_busy=False)
                except Exception as exc:  # noqa: BLE001
                    err.write(redact(f"작업 배정 중 내부 오류: {type(exc).__name__}: {exc}") + "\n")
                time.sleep(0.1)
                continue
            current = gateway.queue.running
            try:
                if not run_one(gateway, kernel, handler):
                    schedules.step(user_busy=gateway.queue.running is not None)  # 사용자 작업 우선
                    time.sleep(0.1)
            except Exception as exc:  # 웹 서버 전체를 끝내지 않는다. KeyboardInterrupt·SystemExit는 그대로 종료
                err.write(redact(f"작업 처리 중 내부 오류: {type(exc).__name__}: {exc}") + "\n")
                if current is not None and gateway.queue.running is current:
                    gateway.queue.finish()  # 같은 작업을 다시 잡아 같은 오류를 되풀이하지 않게 그 작업은 한 번으로 끝낸다
                time.sleep(0.1)
    except KeyboardInterrupt:
        out.write("\n웹 화면을 끕니다.\n")
    finally:
        if workers is not None and not cut:
            info = workers.running_info()
            if info is not None:
                cut.update(info, cards=len(adapter.pending_cards()))
        if cut:
            interrupt.record(cut["channel"], cut["running"], cut["waiting"], cut["cards"])
        if old_term is not None:
            signal.signal(signal.SIGTERM, old_term)
        schedules.stop()
        runtime.stop()
        compare_job.stop()  # 남은 실행을 시작하지 않는다
        compare_job.wait(10)
        server.stop()
        gateway.stop()
    return 0
