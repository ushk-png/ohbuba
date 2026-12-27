"""예약 저장소(2B-1): ~/.ohbuba/schedules/<예약 ID>.yaml(권한 600)이 원본이다.

사람이 읽고 고칠 수 있는 YAML 파일을 화면과 명령이 읽고 쓴다. 모르는 키는 경고하고 무시하며, 숫자 한도의 0·음수·너무 큰
값은 기본값으로 되돌리고 경고한다. 파일 하나가 깨지면 그 예약만 꺼진 것으로 보고 다른 예약은 그대로 읽는다.

실행 상태(다음 실행 시각)와 실행 기록은 예약 파일과 따로 둔다(사람이 고치는 원본을 프로그램이 매번 다시 쓰지 않도록):

    schedules/state/<ID>.json           다음 실행 시각(재시작 뒤에도 이어 감)
    schedules/runs/<ID>/<실행 칸>.json   실행 기록. 실행 칸(UTC 시각) 하나에 파일 하나를 배타적으로 만들어 중복을 막는다
    schedules/sigs/<ID>.json            확인 카드·사용자 명령으로 저장한 예약 파일의 해시와 created_by(2B-4)

예약 파일 조작 대응(설계 위협 표): 사용자가 확인한 경로(확인 카드, 사용자 명령)로 저장할 때 파일 해시와 created_by를
sigs에 남기고, 실행 시작 때 대조한다. 다르면 실행하지 않고 알린다. 사용자가 파일을 직접 고쳤다면 `/예약 수정 <ID>`로
지금 내용을 카드로 확인해 다시 저장한다. 프로그램이 스스로 바꾸는 켜짐 여부(한 번 예약 끝, 자동 정지, 일시정지)는
파일이 기록과 같을 때만 새 해시로 옮긴다(조작된 파일을 켜고 끄는 일로 승인된 것처럼 만들지 않는다).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import yaml

from ohbuba.safety.scope import Scope
from ohbuba.schedule.spec import ScheduleError, Spec, parse, zone
from ohbuba.skills.meta import NAME_RE as SKILL_NAME_RE

NOTICE_KEEP = 500
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_RUN_NAME = re.compile(r"^\d{8}T\d{6}Z")  # 실행 기록 파일 이름(실행 칸의 UTC 시각, 수동 실행은 뒤에 M)
FIELDS = ("id", "name", "schedule", "timezone", "prompt", "workdir", "limits", "approval_scope",
          "on_approval_needed", "memory", "notify", "enabled", "expires", "created_by", "nongit_edit_confirmed", "grace_level",
          "skills", "tools", "stop_on_spike")
ON_APPROVAL = ("stop", "skip", "wait")
MEMORY = ("read", "off")  # 저장을 허용하는 선택지는 두지 않는다
NOTIFY = ("always", "on_issue", "digest")
CREATED_BY = ("user_command", "user_chat_confirmed")
# approval_scope로 미리 허용할 수 있는 분류(승인 분류표 Rev 2.2의 Scope 값). unknown은 미리 허용할 수 없다
SCOPES = tuple(s.value for s in Scope if s is not Scope.UNKNOWN)
# 숫자 한도의 하한·상한. 벗어나면 기본값으로 되돌리고 경고한다. max_minutes는 25를 넘길 수 없다
LIMIT_BOUNDS: dict[str, tuple[float, float]] = {"max_minutes": (1, 25), "max_cost_usd": (0.01, 5.0),
                                                 "max_steps": (1, 200)}


def private(path: Path, *, dir_: bool = False) -> None:
    if os.name == "nt":
        return
    try:
        path.chmod(0o700 if dir_ else 0o600)
    except OSError:
        pass


def write_private(path: Path, text: str) -> None:
    """임시 파일(600)에 쓰고 바꿔 끼운다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    private(path.parent, dir_=True)
    tmp = path.with_name(path.name + f".{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
    private(path)


@dataclass
class Schedule:
    id: str
    name: str
    schedule: dict[str, Any]
    prompt: str
    workdir: str
    timezone: str = "Asia/Seoul"
    limits: dict[str, float] = field(default_factory=dict)
    approval_scope: list[str] = field(default_factory=lambda: ["read"])
    on_approval_needed: str = "stop"
    memory: str = "read"
    notify: str = "always"
    enabled: bool = True
    expires: str | None = None
    created_by: str | None = None
    nongit_edit_confirmed: bool = False  # 비git 폴더에서 파일 수정을 허용한다고 사용자가 확인함(2-B 후속 #5)
    grace_level: int | None = None  # 한도 재검토 유예 수준(0~3)을 이 예약만 덮어씀(Rev 2.3). 없으면 설정의 level_scheduled
    skills: list[str] = field(default_factory=list)  # 이 예약에서 쓸 승인된 스킬(2-E). 없으면 스킬 목록 없이 실행
    tools: list[str] = field(default_factory=list)  # 이 예약에서 쓸 승인된 도구(2-E 도구). 없으면 도구 없이 실행
    stop_on_spike: bool = False  # 값 급변 때 멈춤(5단계 다: 예약마다 선택, 기본 끔)
    spec: Spec | None = None  # 읽을 때 계산(파일에는 쓰지 않음)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None  # 파일이 깨졌으면 사유. 이때 예약은 꺼진 것으로 본다

    @property
    def runnable(self) -> bool:
        return self.error is None and self.enabled and self.spec is not None

    def expired(self, now: datetime) -> bool:
        if not self.expires:
            return False
        tz = zone(self.timezone)
        text = str(self.expires)
        if "T" in text or " " in text:
            end = datetime.fromisoformat(text.replace(" ", "T", 1)).replace(tzinfo=tz)
        else:  # 날짜만 적으면 그날 끝까지 유효
            end = datetime.combine(date.fromisoformat(text) + timedelta(days=1), time(0), tzinfo=tz)
        return now >= end

    def to_yaml(self) -> str:
        data: dict[str, Any] = {k: getattr(self, k) for k in FIELDS}
        if data["expires"] is None:
            data.pop("expires")
        if data["created_by"] is None:
            data.pop("created_by")
        if not data["nongit_edit_confirmed"]:
            data.pop("nongit_edit_confirmed")  # 확인하지 않았으면 파일에 쓰지 않는다(기존 파일 모양 유지)
        if data["grace_level"] is None:
            data.pop("grace_level")
        if not data["skills"]:
            data.pop("skills")
        if not data["tools"]:
            data.pop("tools")
        if not data["stop_on_spike"]:
            data.pop("stop_on_spike")
        return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)


def _name_list(raw: Any, key: str, label: str, warnings: list[str]) -> list[str]:
    """예약 파일의 이름 목록(스킬·도구). 이름 규칙에 맞지 않는 항목은 빼고 경고를 남긴다."""
    items = raw or []
    if isinstance(items, str):
        items = [items]
    out: list[str] = []
    if not isinstance(items, list):
        warnings.append(f"{key} 형식이 올바르지 않아 {label} 없이 실행합니다: {items!r}")
        return out
    for item in items:
        if isinstance(item, str) and SKILL_NAME_RE.match(item) and item not in out:
            out.append(item)
        else:
            warnings.append(f"{key}의 {item!r}은(는) {label} 이름이 아니라 뺍니다")
    return out


def _defaults(cfg: dict[str, Any]) -> dict[str, Any]:
    return cfg.get("schedule", {}) if isinstance(cfg.get("schedule"), dict) else {}


def _limits(raw: Any, default_limits: dict[str, Any], warnings: list[str]) -> dict[str, float]:
    out = {k: default_limits[k] for k in LIMIT_BOUNDS}
    if raw is None:
        return out
    if not isinstance(raw, dict):
        warnings.append(f"limits 형식이 올바르지 않아 기본값을 씁니다: {raw!r}")
        return out
    for key, value in raw.items():
        if key not in LIMIT_BOUNDS:
            warnings.append(f"limits의 모르는 키 `{key}`는 무시합니다")
            continue
        lo, hi = LIMIT_BOUNDS[key]
        number = isinstance(value, (int, float)) and not isinstance(value, bool)
        if not number or not lo <= value <= hi:
            warnings.append(f"limits.{key} 값 {value!r}은(는) {lo}~{hi} 밖이라 기본값 {out[key]}을(를) 씁니다")
            continue
        out[key] = value
    return out


def _choice(raw: dict[str, Any], key: str, choices: tuple[str, ...], default: str, warnings: list[str]) -> str:
    value = raw.get(key, default)
    if value not in choices:
        warnings.append(f"{key} 값 {value!r}은(는) {', '.join(choices)} 중 하나가 아니라 기본값 {default}을(를) 씁니다")
        return default
    return value


def from_dict(raw: Any, cfg: dict[str, Any], *, file_id: str | None = None) -> Schedule:
    """예약 정의를 읽는다. 일정·지시문 같은 필수 값이 틀리면 ScheduleError, 나머지는 기본값과 경고."""
    if not isinstance(raw, dict):
        raise ScheduleError("예약 파일은 키: 값 형태여야 합니다")
    d = _defaults(cfg)
    warnings: list[str] = [f"모르는 키 `{k}`는 무시합니다" for k in raw if k not in FIELDS]
    sid = raw.get("id", file_id)
    if not isinstance(sid, str) or not ID_RE.match(sid):
        raise ScheduleError(f"예약 ID가 올바르지 않습니다: {sid!r}(영문 소문자, 숫자, -, _)")
    if file_id is not None and sid != file_id:
        raise ScheduleError(f"파일 이름({file_id})과 id({sid})가 다릅니다")
    prompt = raw.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ScheduleError("prompt(실행할 지시문)가 비어 있습니다")
    workdir = raw.get("workdir")
    if not isinstance(workdir, str) or not workdir.strip():
        raise ScheduleError("workdir(작업 폴더)가 비어 있습니다")
    tz_name = raw.get("timezone", d.get("default_timezone", "Asia/Seoul"))
    spec = parse(raw.get("schedule"), tz_name, min_interval_min=int(d.get("min_interval_min", 30)))
    scope_raw = raw.get("approval_scope", ["read"])
    if isinstance(scope_raw, str):
        scope_raw = [scope_raw]
    scopes: list[str] = []
    for s in scope_raw if isinstance(scope_raw, list) else []:
        if s in SCOPES:
            if s not in scopes:
                scopes.append(s)
        else:
            warnings.append(f"approval_scope의 {s!r}은(는) 미리 허용할 수 없는 분류라 뺍니다({', '.join(SCOPES)})")
    if not isinstance(scope_raw, list):
        warnings.append(f"approval_scope 형식이 올바르지 않아 읽기만 허용합니다: {scope_raw!r}")
    if not scopes:
        scopes = ["read"]
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        warnings.append(f"enabled 값 {enabled!r}이(가) 참/거짓이 아니라 꺼진 것으로 봅니다")
        enabled = False
    expires = raw.get("expires")
    if expires is not None:
        expires = expires.isoformat() if isinstance(expires, (date, datetime)) else str(expires)
    created_by = raw.get("created_by")
    if created_by is not None and created_by not in CREATED_BY:
        warnings.append(f"created_by 값 {created_by!r}은(는) {', '.join(CREATED_BY)} 중 하나가 아닙니다")
    nongit_ok = raw.get("nongit_edit_confirmed", False)
    if not isinstance(nongit_ok, bool):
        warnings.append(f"nongit_edit_confirmed 값 {nongit_ok!r}이(가) 참/거짓이 아니라 확인하지 않은 것으로 봅니다")
        nongit_ok = False
    grace = raw.get("grace_level")
    if grace is not None and (isinstance(grace, bool) or grace not in (0, 1, 2, 3)):
        warnings.append(f"grace_level 값 {grace!r}은(는) 0~3이 아니라 설정의 기본 수준을 씁니다")
        grace = None
    skills_raw = raw.get("skills") or []
    if isinstance(skills_raw, str):
        skills_raw = [skills_raw]
    skills: list[str] = []
    for item in skills_raw if isinstance(skills_raw, list) else []:
        if isinstance(item, str) and SKILL_NAME_RE.match(item) and item not in skills:
            skills.append(item)
        else:
            warnings.append(f"skills의 {item!r}은(는) 스킬 이름이 아니라 뺍니다")
    if not isinstance(skills_raw, list):
        warnings.append(f"skills 형식이 올바르지 않아 스킬 없이 실행합니다: {skills_raw!r}")
    tools = _name_list(raw.get("tools"), "tools", "도구", warnings)
    stop_on_spike = raw.get("stop_on_spike", False)
    if not isinstance(stop_on_spike, bool):
        warnings.append(f"stop_on_spike 값 {stop_on_spike!r}이(가) 참/거짓이 아니라 꺼진 것으로 봅니다")
        stop_on_spike = False
    name = raw.get("name") or sid
    sched = Schedule(
        id=sid, name=str(name), schedule=raw["schedule"], prompt=prompt, workdir=workdir, timezone=str(tz_name),
        limits=_limits(raw.get("limits"), d.get("default_limits", {}), warnings),
        approval_scope=scopes,
        on_approval_needed=_choice(raw, "on_approval_needed", ON_APPROVAL,
                                   d.get("default_on_approval_needed", "stop"), warnings),
        memory=_choice(raw, "memory", MEMORY, d.get("default_memory", "read"), warnings),
        notify=_choice(raw, "notify", NOTIFY, d.get("default_notify", "always"), warnings),
        enabled=enabled, expires=expires, created_by=created_by, nongit_edit_confirmed=nongit_ok, grace_level=grace,
        skills=skills, tools=tools, stop_on_spike=stop_on_spike, spec=spec,
        warnings=warnings)
    if expires is not None:
        try:
            sched.expired(datetime.now(UTC))
        except ValueError as exc:
            raise ScheduleError(f"expires가 올바르지 않습니다: {expires!r}(예: 2027-01-31)") from exc
    return sched


class ScheduleStore:
    def __init__(self, home: Path, cfg: dict[str, Any]) -> None:
        self.root = home / "schedules"
        self.cfg = cfg

    def path(self, sid: str) -> Path:
        return self.root / f"{sid}.yaml"

    def state_path(self, sid: str) -> Path:
        return self.root / "state" / f"{sid}.json"

    def runs_dir(self, sid: str) -> Path:
        return self.root / "runs" / sid

    def sig_path(self, sid: str) -> Path:
        return self.root / "sigs" / f"{sid}.json"

    # --- 예약 정의 ---------------------------------------------------------------
    def load_all(self) -> list[Schedule]:
        if not self.root.is_dir():
            return []
        return [self.load(p.stem) for p in sorted(self.root.glob("*.yaml"))]

    def load(self, sid: str) -> Schedule:
        path = self.path(sid)
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            return from_dict(raw, self.cfg, file_id=sid)
        except (OSError, UnicodeDecodeError, yaml.YAMLError, ScheduleError) as exc:
            reason = str(exc).splitlines()[0][:200] if str(exc) else type(exc).__name__
            return Schedule(id=sid, name=sid, schedule={}, prompt="", workdir="", enabled=False,
                            error=f"예약 파일을 읽지 못해 꺼 둡니다: {reason}")

    def new_id(self, name: str) -> str:
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40] or "s"
        while True:
            sid = f"{base}-{secrets.token_hex(3)}"
            if not self.path(sid).exists():
                return sid

    def check(self, sched: Schedule) -> Schedule:
        """저장하기 전 검증(저장은 하지 않음). 켜진 예약이 상한(max_schedules)을 넘으면 거부한다."""
        checked = from_dict(yaml.safe_load(sched.to_yaml()), self.cfg)
        if checked.enabled:
            cap = int(_defaults(self.cfg).get("max_schedules", 20))
            others = [s for s in self.load_all() if s.id != checked.id and s.runnable]
            if len(others) >= cap:
                raise ScheduleError(f"켜진 예약은 최대 {cap}개입니다. 다른 예약을 끄거나 지운 뒤 다시 만드세요")
        return checked

    def save(self, sched: Schedule) -> Schedule:
        """검증한 뒤 저장하고 해시와 created_by를 남긴다. 사용자가 확인한 경로(확인 카드, 사용자 명령)만 부른다."""
        checked = self.check(sched)
        write_private(self.path(checked.id), checked.to_yaml())
        self.sign(checked.id, checked.created_by)
        return checked

    def set_enabled(self, sid: str, enabled: bool) -> None:
        sched = self.load(sid)
        if sched.error is None:
            trusted = self.verify(sid) is None
            if enabled and not sched.enabled:  # 다시 켜면 지금부터 센다(꺼 둔 사이의 칸을 놓침으로 보지 않음, 점검 A 낮음 5-11)
                self.write_state(sid, {"next": None})
            sched.enabled = enabled
            write_private(self.path(sid), sched.to_yaml())
            if trusted:  # 기록과 같던 파일만 새 해시로 옮긴다
                self.sign(sid, sched.created_by)

    def delete(self, sid: str) -> bool:
        """예약 파일, 상태, 해시 기록을 지운다. 실행 기록(runs)은 남긴다."""
        path = self.path(sid)
        if not path.exists():
            return False
        path.unlink()
        for p in (self.state_path(sid), self.sig_path(sid)):
            p.unlink(missing_ok=True)
        return True

    # --- 예약 파일 해시와 created_by(2B-4, 위협 표 "예약 파일 조작") ---------------------------
    def file_hash(self, sid: str) -> str | None:
        try:
            return hashlib.sha256(self.path(sid).read_bytes()).hexdigest()
        except OSError:
            return None

    def sign(self, sid: str, created_by: str | None) -> None:
        digest = self.file_hash(sid)
        if digest is None:
            return
        write_private(self.sig_path(sid), json.dumps(
            {"sha256": digest, "created_by": created_by,
             "signed_at": datetime.now(UTC).isoformat(timespec="seconds")}, ensure_ascii=False))

    def verify(self, sid: str) -> str | None:
        """실행 시작 때 대조한다. 문제가 없으면 None, 있으면 사용자에게 보일 이유."""
        try:
            sig = json.loads(self.sig_path(sid).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            sig = None
        if not isinstance(sig, dict) or not isinstance(sig.get("sha256"), str):
            return "확인 카드나 사용자 명령으로 저장한 기록이 없습니다"
        if self.file_hash(sid) != sig["sha256"]:
            return "확인 카드로 저장한 뒤 예약 파일이 바뀌었습니다"
        sched = self.load(sid)
        if sched.created_by not in CREATED_BY or sched.created_by != sig.get("created_by"):
            return f"만든 경로(created_by: {sched.created_by!r})가 저장 기록과 다릅니다"
        return None

    # --- 상태(다음 실행 시각) ----------------------------------------------------------
    def read_state(self, sid: str) -> dict[str, Any]:
        try:
            data = json.loads(self.state_path(sid).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def write_state(self, sid: str, state: dict[str, Any]) -> None:
        write_private(self.state_path(sid), json.dumps(state, ensure_ascii=False))

    # --- 전체 상태와 알림 대기(2B-3) -----------------------------------------------------
    # 전체 상태는 state/_global.json(예약 ID는 밑줄로 시작할 수 없어 겹치지 않는다). 알림 대기는 notices.json:
    # 알림 자체는 2B-4가 보낸다. 같은 열쇠(key)는 한 번만 쌓는다(402 전체 정지 알림은 한 번뿐)
    GLOBAL_ID = "_global"

    def read_global(self) -> dict[str, Any]:
        return self.read_state(self.GLOBAL_ID)

    def write_global(self, data: dict[str, Any]) -> None:
        self.write_state(self.GLOBAL_ID, data)

    def notices_path(self) -> Path:
        return self.root / "notices.json"

    def notices(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.notices_path().read_text(encoding="utf-8"))
            return [n for n in data if isinstance(n, dict)] if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def add_notice(self, key: str, kind: str, text: str, *, schedule_id: str | None = None,
                   at: str | None = None, run_id: str | None = None) -> bool:
        """알림 대기에 하나 쌓는다. 같은 열쇠가 이미 있으면 쌓지 않고 False. 보내는 일은 2B-4의 Notifier가 한다."""
        items = self.notices()
        if any(n.get("key") == key for n in items):
            return False
        item = {"key": key, "kind": kind, "text": text, "schedule_id": schedule_id, "at": at, "delivered": False}
        if run_id is not None:
            item["run_id"] = run_id
        items.append(item)
        self.write_notices(items)
        return True

    def write_notices(self, items: list[dict[str, Any]]) -> None:
        keep = NOTICE_KEEP  # 보낸 알림은 최근 것만 남긴다(보내지 못한 알림은 모두 남김)
        sent = [n for n in items if n.get("delivered")]
        if len(sent) > keep:
            drop = {id(n) for n in sent[: len(sent) - keep]}
            items = [n for n in items if id(n) not in drop]
        write_private(self.notices_path(), json.dumps(items, ensure_ascii=False))

    # --- 실행 기록 -------------------------------------------------------------------
    def claim_run(self, sid: str, run_id: str, record: dict[str, Any]) -> bool:
        """실행 칸 하나의 기록을 배타적으로 만든다. 이미 있으면(같은 칸을 이미 처리함) False."""
        d = self.runs_dir(sid)
        d.mkdir(parents=True, exist_ok=True)
        private(d.parent, dir_=True)
        private(d, dir_=True)
        try:
            fd = os.open(d / f"{run_id}.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False))
        return True

    def update_run(self, sid: str, run_id: str, **changes: Any) -> dict[str, Any]:
        path = self.runs_dir(sid) / f"{run_id}.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        record.update(changes)
        write_private(path, json.dumps(record, ensure_ascii=False))
        return record

    def runs(self, sid: str, *, since: datetime | None = None, last: int | None = None) -> list[dict[str, Any]]:
        """실행 기록(시각 순). 기록은 지우지 않으므로, 합계와 알림은 필요한 것만 읽는다(점검 B C7).

        since: 이 시각보다 하루 넘게 이른 칸의 기록은 읽지 않는다(늦게 시작한 실행을 놓치지 않게 하루 여유).
        last: 마지막 N개만 읽는다. 파일 이름이 실행 칸의 UTC 시각이라 이름 순이 시각 순이다."""
        d = self.runs_dir(sid)
        out = []
        files = sorted(d.glob("*.json")) if d.is_dir() else []
        if since is not None:
            cutoff = (since - timedelta(days=1)).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
            files = [p for p in files if not (_RUN_NAME.match(p.stem) and p.stem[:16] < cutoff)]
        if last is not None:
            files = files[-last:]
        for p in files:
            try:
                out.append(json.loads(p.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        return out

    def all_runs(self, *, since: datetime | None = None) -> list[dict[str, Any]]:
        root = self.root / "runs"
        out: list[dict[str, Any]] = []
        for d in sorted(root.iterdir()) if root.is_dir() else []:
            if d.is_dir():
                out.extend(self.runs(d.name, since=since))
        return out
