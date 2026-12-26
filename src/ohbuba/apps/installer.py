"""외부 앱 설치(사용자가 이 컴퓨터의 설치 카드에서 승인한 뒤에만 부른다).

1. PyPI에서 그 버전의 정보만 읽는다(읽기만): 배포일, 라이선스, 요구 파이썬, 저장소 주소, 받을 파일과 sha256.
2. 전용 가상환경 `~/.ohbuba/apps/<앱>/venv`를 만든다. 전역에는 설치하지 않는다.
   요구 파이썬을 지금 프로세스가 만족하면 그 파이썬으로, 아니면 python3.12·python3.13·python3.14 순으로 고른다.
3. 본 패키지 파일을 직접 받아 PyPI가 알려 준 sha256과 맞는지 확인한 뒤 그 파일을 설치한다.
   app.yaml에 extras가 있으면 그 추가 기능도 설치한다. 의존 패키지는 pip가 고른다.
4. 설치된 패키지 목록(`pip freeze`)을 lock.txt로 남기고, 설치 해시(패키지들의 RECORD 파일 해시)를 기록한다.
   실행할 때마다 이 해시를 대조해 달라졌으면 그 앱을 끈다. 이전 가상환경은 한 세대(venv.prev) 남긴다.
남는 한계: 의존 패키지(추가 기능의 의존 포함)는 설치 때 해시로 고정하지 않는다(설치 뒤 목록과 해시만 기록한다)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ohbuba.apps.meta import AppMeta
from ohbuba.apps.store import AppStore
from ohbuba.errors import ToolError
from ohbuba.proctree import communicate_bounded, group_kwargs
from ohbuba.skills.toolmeta import SECRET_ENV

PYPI_JSON = "https://pypi.org/pypi/{package}/{version}/json"
PYPI_LATEST = "https://pypi.org/pypi/{package}/json"
FILE_HOSTS = ("https://files.pythonhosted.org/",)
INSTALL_TIMEOUT = 25 * 60
YOUNG_DAYS = 30
Runner = Callable[[list[str], int], tuple[int, str]]
Fetch = Callable[[str], bytes]


@dataclass(frozen=True)
class Facts:
    package: str
    version: str
    filename: str
    url: str
    sha256: str
    size: int
    uploaded: str  # ISO 시각(PyPI가 준 값)
    license: str
    requires_python: str
    repository: str
    dependencies: int
    warnings: tuple[str, ...] = ()
    provides_extra: tuple[str, ...] = ()  # PyPI가 알려 준 추가 기능 이름(카드 안내에만 쓴다. 저장하지 않는다)


def default_fetch(url: str) -> bytes:
    import httpx

    resp = httpx.get(url, timeout=60, follow_redirects=False)
    resp.raise_for_status()
    return resp.content


def _pick_file(files: list[dict[str, Any]]) -> dict[str, Any] | None:
    """모든 OS에서 같은 파일을 쓰도록 순수 파이썬 휠을 먼저, 없으면 소스 배포판을 고른다."""
    usable = [f for f in files if isinstance(f, dict) and not f.get("yanked")]
    for f in usable:
        name = str(f.get("filename") or "")
        if f.get("packagetype") == "bdist_wheel" and re.search(r"-py[23.]*(?:\.py3)?-none-any\.whl$", name):
            return f
    for f in usable:
        if f.get("packagetype") == "sdist":
            return f
    return None


def _repository(info: dict[str, Any]) -> str:
    urls = info.get("project_urls") or {}
    if isinstance(urls, dict):
        for key, value in urls.items():
            if isinstance(value, str) and re.search(r"source|repo|code|github|gitlab", f"{key} {value}", re.I):
                return value
    home = info.get("home_page")
    return home if isinstance(home, str) and re.search(r"github|gitlab|codeberg", home) else ""


def latest_version(package: str, *, fetch: Fetch = default_fetch) -> str:
    """PyPI가 알려 주는 최신 버전(읽기만). version: latest인 초안을 설치 카드 전에 정확한 버전으로 바꾸는 데 쓴다."""
    try:
        info = json.loads(fetch(PYPI_LATEST.format(package=package)).decode("utf-8")).get("info") or {}
    except Exception as exc:  # noqa: BLE001
        raise ToolError("PyPI 정보를 읽지 못함", f"{package}: {type(exc).__name__}", "패키지 이름을 확인하세요.") from exc
    version = str(info.get("version") or "")
    if not re.fullmatch(r"[0-9][0-9A-Za-z.+!-]{0,40}", version):
        raise ToolError("PyPI 최신 버전을 알 수 없음", f"{package}: {version!r}", "정확한 버전을 적어 주세요.")
    return version


def pypi_facts(package: str, version: str, *, fetch: Fetch = default_fetch, now: float | None = None) -> Facts:
    """PyPI에서 그 버전의 정보를 읽는다(읽기만). 정확한 버전이 없거나 내려졌거나 받을 파일이 없으면 오류."""
    try:
        data = json.loads(fetch(PYPI_JSON.format(package=package, version=version)).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - 네트워크·형식 오류를 한 가지 안내로
        raise ToolError("PyPI 정보를 읽지 못함", f"{package} {version}: {type(exc).__name__}",
                        "패키지 이름과 정확한 버전을 확인하세요.") from exc
    info = data.get("info") or {}
    if str(info.get("version") or "") != version:
        raise ToolError("PyPI 버전이 맞지 않음", f"요청 {version}, PyPI {info.get('version')}", "정확한 버전을 적으세요.")
    if info.get("yanked"):
        raise ToolError("내려진(yanked) 버전", f"{package} {version}은(는) 배포자가 내린 버전입니다.", "다른 버전을 고르세요.")
    chosen = _pick_file(data.get("urls") or [])
    if chosen is None:
        raise ToolError("설치할 파일이 없음", "모든 OS에서 쓰는 휠(py3-none-any)이나 소스 배포판이 없습니다.", "다른 버전을 고르세요.")
    url = str(chosen.get("url") or "")
    digest = str((chosen.get("digests") or {}).get("sha256") or "")
    if not url.startswith(FILE_HOSTS) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ToolError("파일 주소나 해시가 올바르지 않음", "PyPI 파일 주소와 sha256만 받습니다.", "")
    uploaded = str(chosen.get("upload_time_iso_8601") or chosen.get("upload_time") or "")
    repo = _repository(info)
    warnings: list[str] = []
    try:
        stamp = time.mktime(time.strptime(uploaded[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
        if ((now if now is not None else time.time()) - stamp) < YOUNG_DAYS * 86400:
            warnings.append(f"배포한 지 {YOUNG_DAYS}일이 안 된 버전입니다")
    except ValueError:
        warnings.append("배포일을 읽지 못했습니다")
    if not repo:
        warnings.append("저장소 주소가 없습니다")
    deps = [d for d in (info.get("requires_dist") or []) if isinstance(d, str) and "extra ==" not in d]
    return Facts(package=package, version=version, filename=str(chosen.get("filename") or ""), url=url, sha256=digest,
                 size=int(chosen.get("size") or 0), uploaded=uploaded, license=str(info.get("license") or "")[:80] or "적혀 있지 않음",
                 requires_python=str(info.get("requires_python") or "적혀 있지 않음"), repository=repo,
                 dependencies=len(deps), warnings=tuple(warnings), provides_extra=_extra_names(info.get("provides_extra")))


def _extra_names(raw: Any) -> tuple[str, ...]:
    return tuple(item for item in raw if isinstance(item, str)) if isinstance(raw, list) else ()


def _clean_env() -> dict[str, str]:
    """설치 명령에 넘길 환경: 토큰·키 같은 이름은 뺀다(프록시 설정 등은 그대로)."""
    return {k: v for k, v in os.environ.items() if not SECRET_ENV.search(k) or k.upper().endswith("_PROXY")}


def default_runner(argv: list[str], timeout: int) -> tuple[int, str]:
    """셸 없이 실행하고 (종료 코드, 출력)을 돌려준다. 시간이 넘으면 프로세스 묶음째 끝낸다."""
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                env=_clean_env(), **group_kwargs())
    except OSError as exc:
        return 127, type(exc).__name__
    got = communicate_bounded(proc, timeout)
    if got is None:
        return 124, "시간 초과"
    return proc.returncode, got[0].decode("utf-8", errors="replace")


def site_packages(venv: Path) -> list[Path]:
    return [p for p in [*venv.glob("lib/python*/site-packages"), venv / "Lib" / "site-packages"] if p.is_dir()]


def installed_hash(venv: Path) -> str:
    """설치된 패키지들의 RECORD 파일(파일마다 해시가 적힘)로 만든 해시. 버전이 바뀌거나 패키지가 늘고 줄면 달라진다."""
    h = hashlib.sha256()
    found = False
    for sp in site_packages(venv):
        for record in sorted(sp.glob("*.dist-info/RECORD")):
            found = True
            h.update(record.parent.name.encode("utf-8") + b"\0" + record.read_bytes() + b"\0")
    return h.hexdigest() if found else ""


def _tail(text: str, n: int = 800) -> str:
    return text[-n:].strip()


_OPS = ("~=", "==", "!=", "<=", ">=", "<", ">")
_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+)*$")
_CANDIDATES = ("python3.12", "python3.13", "python3.14")
_PROBE = "import sys; print('%d.%d.%d' % sys.version_info[:3])"
_ANY_PYTHON = "적혀 있지 않음"
_PROBE_TIMEOUT = 30


def _parse_version(text: str) -> tuple[int, ...]:
    core = text.strip().split("+", 1)[0]
    if not _VERSION_RE.fullmatch(core):
        raise ValueError(text)
    return tuple(int(part) for part in core.split("."))


def _cmp_version(left: tuple[int, ...], right: tuple[int, ...]) -> int:
    width = max(len(left), len(right))
    a = left + (0,) * (width - len(left))
    b = right + (0,) * (width - len(right))
    return (a > b) - (a < b)


def _split_clause(clause: str) -> tuple[str, str]:
    for op in _OPS:
        if clause.startswith(op):
            return op, clause[len(op):].strip()
    raise ValueError(clause)


def _clause_holds(version: tuple[int, ...], clause: str) -> bool:
    op, raw = _split_clause(clause)
    wild = raw.endswith(".*")
    base_text = raw[:-2] if wild else raw
    if wild and (op not in ("==", "!=") or not base_text):
        raise ValueError(clause)
    base = _parse_version(base_text)
    if wild:
        matched = version[:len(base)] == base
        return matched if op == "==" else not matched
    if op == "~=":
        if len(base) < 2:
            raise ValueError(clause)
        prefix = base[:-1]
        return _cmp_version(version, base) >= 0 and version[:len(prefix)] == prefix
    order = _cmp_version(version, base)
    return {">=": order >= 0, "<=": order <= 0, ">": order > 0, "<": order < 0, "==": order == 0, "!=": order != 0}[op]


def _specifier_holds(version: tuple[int, ...], spec: str) -> bool:
    """Requires-Python 부분집합(비교, ~=, ==3.12.*, 쉼표는 모두 만족). 틀린 문장은 ValueError.
    앞 조건이 틀려도 뒤 문장까지 읽어, 조건 문장 자체가 깨진 경우를 빠뜨리지 않는다."""
    text = spec.strip()
    if not text or text == _ANY_PYTHON:
        return True
    matched = True
    for clause in text.split(","):
        clause = clause.strip()
        if clause and not _clause_holds(version, clause):
            matched = False
    return matched


def specifier_readable(spec: str) -> bool:
    """어부바가 요구 파이썬 조건을 읽을 수 있나. 못 읽으면 막지 않고 지금 파이썬으로 진행해 pip가 판단하게 한다."""
    try:
        _specifier_holds((3, 12), spec)
    except ValueError:
        return False
    return True


def advisories(extras: tuple[str, ...], facts: Facts) -> tuple[str, ...]:
    """설치 카드에 덧붙일 안내: 못 읽은 요구 파이썬, PyPI에는 있는데 app.yaml에 없는 mcp 추가 기능."""
    notes: list[str] = []
    if not specifier_readable(facts.requires_python):
        notes.append(f"요구 파이썬({facts.requires_python})을 어부바가 해석하지 못했습니다. 지금 파이썬으로 진행하고 pip가 판단합니다")
    if "mcp" in facts.provides_extra and "mcp" not in extras:
        notes.append("PyPI에 추가 기능 mcp가 있는데 app.yaml에 extras가 없습니다. MCP 서버가 그 추가 기능에 들어 있으면 "
                     "설치 뒤 서버가 뜨지 않습니다. 그렇다면 거절하고 app.yaml에 `extras: [mcp]`를 넣어 다시 설치하세요")
    return tuple(notes)


def _python_lookup(name: str) -> str | None:
    """PATH와 잘 알려진 위치에서만 python3.12·3.13·3.14를 찾는다. app.yaml 경로는 받지 않는다."""
    found = shutil.which(name)
    if found:
        return found
    for root in ("/opt/homebrew/bin", "/usr/local/bin"):
        path = Path(root) / name
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def _probe_version(path: str, runner: Runner) -> tuple[int, ...] | None:
    code, out = runner([path, "-c", _PROBE], _PROBE_TIMEOUT)
    if code != 0:
        return None
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    if not lines:
        return None
    try:
        return _parse_version(lines[-1])
    except ValueError:
        return None


def choose_python(requires: str, *, runner: Runner = default_runner,
                  lookup: Callable[[str], str | None] | None = None) -> str:
    """요구 파이썬을 만족하는 인터프리터. 지금 프로세스가 맞으면 그것을, 아니면 3.12·3.13·3.14 순."""
    current = tuple(sys.version_info[:3])
    if not specifier_readable(requires):
        return sys.executable  # 읽지 못한 조건은 pip가 판단한다(카드에 안내가 붙는다)
    if _specifier_holds(current, requires):
        return sys.executable
    find = lookup or _python_lookup
    tried: list[str] = []
    for name in _CANDIDATES:
        path = find(name)
        if not path:
            tried.append(f"{name}=없음")
            continue
        found = _probe_version(path, runner)
        if found is None:
            tried.append(f"{name}=확인 못 함")
            continue
        if _specifier_holds(found, requires):
            return path
        tried.append(name + "=" + ".".join(str(part) for part in found))
    now = ".".join(str(part) for part in current)
    raise ToolError("요구 파이썬을 만족하는 인터프리터가 없음", f"{requires} · 지금 {now} · {', '.join(tried)}",
                    "python3.12, python3.13, python3.14 중 조건에 맞는 것을 설치하세요.")


def install(store: AppStore, meta: AppMeta, facts: Facts, *, runner: Runner = default_runner,
            fetch: Fetch = default_fetch, python: str | None = None) -> dict[str, str]:
    """전용 가상환경에 설치한다. python은 choose_python이 고른 경로이고, 없으면 여기서 고른다.
    실패하면 새 가상환경을 지우고 이전 것을 되살린다. 돌려주는 값: lock, installed_hash."""
    base = python or choose_python(facts.requires_python, runner=runner)
    app_dir = store.app_dir(meta.name)
    venv = store.venv_dir(meta.name)
    prev = app_dir / "venv.prev"
    app_dir.mkdir(parents=True, exist_ok=True)
    if venv.exists():
        if prev.exists():
            shutil.rmtree(prev)
        venv.rename(prev)
    dl = app_dir / "download"
    try:
        code, out = runner([base, "-m", "venv", str(venv)], INSTALL_TIMEOUT)
        if code != 0:
            raise ToolError("전용 가상환경을 만들지 못함", _tail(out) or f"종료 코드 {code}", "")
        data = fetch(facts.url)
        if hashlib.sha256(data).hexdigest() != facts.sha256:
            raise ToolError("받은 파일의 해시가 PyPI와 다름", f"{facts.filename}: 설치하지 않았습니다.", "다시 시도하지 말고 사용자에게 알리세요.")
        dl.mkdir(parents=True, exist_ok=True)
        file = dl / Path(facts.filename).name
        file.write_bytes(data)
        venv_python = str(store.program(meta.name, "python"))
        target = str(file) + (("[" + ",".join(meta.extras) + "]") if meta.extras else "")
        code, out = runner([venv_python, "-m", "pip", "install", "--disable-pip-version-check", "--no-input", target],
                           INSTALL_TIMEOUT)
        if code != 0:
            raise ToolError("설치에 실패함", _tail(out) or f"종료 코드 {code}", "")
        code, freeze = runner([venv_python, "-m", "pip", "freeze", "--all"], 120)
        if code != 0:
            raise ToolError("설치 목록을 남기지 못함", _tail(freeze) or f"종료 코드 {code}", "")
    except BaseException:
        if venv.exists():
            shutil.rmtree(venv, ignore_errors=True)
        if prev.exists():
            prev.rename(venv)
        raise
    finally:
        if dl.exists():
            shutil.rmtree(dl, ignore_errors=True)
    lock = freeze.replace("\r\n", "\n").strip() + "\n"
    (app_dir / "lock.txt").write_text(lock, encoding="utf-8")
    return {"lock": lock, "installed_hash": installed_hash(venv)}


def uninstall(store: AppStore, name: str) -> None:
    """앱 폴더(가상환경, 이전 가상환경, lock.txt), 이 앱의 설치 초안, 릴레이 사용량 기록을 지운다.
    사용자가 `/외부앱 삭제 <앱> 확인`을 입력했을 때만 부른다. 폴더 밖을 가리키는 경로는 지우지 않는다."""
    folder = store.app_dir(name)
    if folder.exists() and folder.resolve().parent == store.root.resolve():
        shutil.rmtree(folder)
    draft = store.draft_dir() / f"{name}.yaml"
    if draft.is_file() and draft.resolve().parent == store.draft_dir().resolve():
        draft.unlink()
    store.drop_usage(name)
