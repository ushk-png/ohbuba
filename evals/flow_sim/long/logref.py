"""로그 도구 과제의 기준 구현과 숨긴 샘플. 정답은 이 모듈이 spec.py의 약속대로 계산한다(채점기만 쓴다. 작업 폴더에는 두지 않는다).

parse_line(줄) -> 기록(dict) | None | "continuation". aggregate(줄 목록) -> OUT.json 모양의 dict.
"""

from __future__ import annotations

import gzip
import json
import random
import re
import statistics
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path
from typing import Any

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
UTC = UTC
NGINX = re.compile(r'^(\S+) - - \[(\d\d)/(\w{3})/(\d{4}):(\d\d):(\d\d):(\d\d) \+0000\] "([A-Z]+) (\S+) HTTP/1\.1" (\d{3}) (\d+) "[^"]*" "[^"]*" rt=(\d+(?:\.\d+)?)$')
SYSLOG = re.compile(r"^(\w{3}) ([ \d]\d) (\d\d):(\d\d):(\d\d) \S+ \S+\[\d+\]: ip=(\S+) method=([A-Z]+) path=(\S+) status=(\d{3}) bytes=(\d+) duration_ms=(\d+(?:\.\d+)?)$")
APACHE = re.compile(r"^\[\w{3} (\w{3}) (\d\d) (\d\d):(\d\d):(\d\d)\.\d{6} (\d{4})\] \[[\w.]+:\w+\] \[pid \d+\] \[client ([\d.]+):\d+\] request failed: (\S+)$")
ALB = re.compile(r'^\S+ (\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)\.\d{6}Z \S+ ([\d.]+):\d+ \S+ (-?[\d.]+) (-?[\d.]+) (-?[\d.]+) (\d{3}) \S+ \d+ (\d+) "([A-Z]+) (\S+) HTTP/1\.1" "[^"]*" - -$')
SYSLOG5424 = re.compile(r'^<\d+>1 (\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)Z \S+ \S+ \S+ - \[req@1 ip="([^"]*)" method="([A-Z]+)" path="([^"]*)" status="(\d{3})" bytes="(\d+)" ms="(\d+(?:\.\d+)?)"\] .*$')
CSV_HEAD = "ts,ip,method,path,status,bytes,duration_ms"


def ms(value: Decimal) -> int:
    return int((value + Decimal("0.5")).to_integral_value(rounding=ROUND_FLOOR))


def clean_path(path: str) -> str:
    return path.split("?", 1)[0]


def rec(ts: datetime, ip: str, path: str, status: int, duration: int | None) -> dict[str, Any]:
    return {"ts": ts, "ip": ip, "path": clean_path(path), "status": status, "duration_ms": duration}


def _iso(text: str) -> datetime | None:
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None


def parse_line(line: str) -> dict[str, Any] | str | None:
    """기록, "continuation"(이어진 줄), 또는 None(손상). 형식은 줄 모양으로 가린다."""
    if line[:1] in (" ", "\t") or line.startswith("Traceback"):
        return "continuation"
    try:
        if line.startswith("{"):
            data = json.loads(line)
            if data.get("v") == 2:
                ts = datetime.fromtimestamp(float(data["time"]), UTC).replace(microsecond=0)
                return rec(ts, str(data["client"]["ip"]), str(data["req"]["p"]), int(data["res"]["s"]),
                           ms(Decimal(str(data["latency_us"])) / 1000))
            ts = _iso(str(data["ts"]))
            return rec(ts, str(data["ip"]), str(data["path"]), int(data["status"]), ms(Decimal(str(data["duration_ms"])))) if ts else None
        if line.startswith("<"):
            m = SYSLOG5424.match(line)
            if m:
                ts = datetime(*map(int, m.group(1, 2, 3, 4, 5, 6)), tzinfo=UTC)
                return rec(ts, m[7], m[9], int(m[10]), ms(Decimal(m[12])))
            return None
        if line.startswith("["):
            m = APACHE.match(line)
            if m:
                ts = datetime(int(m[6]), MONTHS.index(m[1]) + 1, int(m[2]), int(m[3]), int(m[4]), int(m[5]), tzinfo=UTC)
                return rec(ts, m[7], m[8], 500, None)
            return None
        if line.startswith(("http", "h2", "ws", "grpc")):
            m = ALB.match(line)
            if m:
                ts = datetime(*map(int, m.group(1, 2, 3, 4, 5, 6)), tzinfo=UTC)
                url = re.sub(r"^\w+://[^/]*", "", m[14])
                return rec(ts, m[7], url or "/", int(m[11]), ms((Decimal(m[8]) + Decimal(m[9]) + Decimal(m[10])) * 1000))
            return None
        if line == CSV_HEAD:
            return "header"
        parts = line.split(",")
        if len(parts) == 7 and parts[0][:2] == "20":
            ts = _iso(parts[0])
            return rec(ts, parts[1], parts[3], int(parts[4]), ms(Decimal(parts[6]))) if ts else None
        m = NGINX.match(line)
        if m:
            ts = datetime(int(m[4]), MONTHS.index(m[3]) + 1, int(m[2]), int(m[5]), int(m[6]), int(m[7]), tzinfo=UTC)
            return rec(ts, m[1], m[9], int(m[10]), ms(Decimal(m[12]) * 1000))
        m = SYSLOG.match(line)
        if m:
            ts = datetime(2026, MONTHS.index(m[1]) + 1, int(m[2]), int(m[3]), int(m[4]), int(m[5]), tzinfo=UTC)
            return rec(ts, m[6], m[8], int(m[9]), ms(Decimal(m[11])))
    except (ValueError, KeyError, TypeError, IndexError, OverflowError, OSError):
        return None
    return None


def stamp(ts: datetime) -> str:
    return ts.strftime("%Y-%m-%dT%H:%M:%SZ")


def lines_of(path: Path) -> list[str]:
    raw = path.read_bytes()
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return [x for x in raw.decode("utf-8", errors="replace").replace("\r\n", "\n").split("\n")]


def aggregate(lines: list[str]) -> dict[str, Any]:
    records, stats = [], Counter(parsed=0, skipped=0, continuation=0)
    for line in lines:
        if not line:
            continue
        got = parse_line(line)
        if got == "continuation":
            stats["continuation"] += 1
        elif got == "header":
            continue
        elif got is None:
            stats["skipped"] += 1
        else:
            stats["parsed"] += 1
            records.append(got)
    hourly = Counter(r["ts"].strftime("%Y-%m-%dT%H") for r in records)
    errors = Counter(r["path"] for r in records if r["status"] >= 500)
    top = sorted(errors.items(), key=lambda kv: (-kv[1], kv[0]))[:20]
    timed = sorted((r for r in records if r["duration_ms"] is not None),
                   key=lambda r: (-r["duration_ms"], r["ts"], r["ip"], r["path"]))[:100]
    per_ip: dict[str, Counter] = defaultdict(Counter)
    for r in records:
        per_ip[r["ip"]][r["ts"].strftime("%Y-%m-%dT%H:%M")] += 1
    spikes = []
    for ip, minutes in per_ip.items():
        median = statistics.median(minutes.values())
        spikes += [{"ip": ip, "minute": mi, "count": c} for mi, c in minutes.items() if c >= 50 and c >= 10 * median]
    return {"hourly": dict(sorted(hourly.items())), "top_error_paths": [{"path": p, "count": c} for p, c in top],
            "slowest": [{"ts": stamp(r["ts"]), "ip": r["ip"], "path": r["path"], "duration_ms": r["duration_ms"]} for r in timed],
            "spikes": sorted(spikes, key=lambda s: (s["minute"], s["ip"])), "stats": dict(stats)}


def aggregate_files(paths: list[Path]) -> dict[str, Any]:
    return aggregate([line for p in paths for line in lines_of(p)])


# ------------------------------------------------------------------ 숨긴 샘플 만들기
PATHS = ["/", "/api/users", "/api/orders", "/login", "/static/app.js", "/health", "/search", "/api/items/7"]


def render(fmt: str, r: dict[str, Any]) -> str:
    """기록 하나를 형식별 한 줄로 쓴다(샘플 생성기용)."""
    ts: datetime = r["ts"]
    ip, path, status, dur = r["ip"], r["path"], r["status"], r["duration_ms"]
    if fmt == "nginx":
        return (f'{ip} - - [{ts.day:02d}/{MONTHS[ts.month - 1]}/{ts.year}:{ts:%H:%M:%S} +0000] "GET {path}?q=1 HTTP/1.1" {status} 512 '
                f'"-" "curl/8" rt={Decimal(dur) / 1000}')
    if fmt == "json":
        return json.dumps({"ts": stamp(ts), "ip": ip, "method": "GET", "path": path, "status": status, "bytes": 512, "duration_ms": dur})
    if fmt == "syslog":
        return f"{MONTHS[ts.month - 1]} {ts.day:2d} {ts:%H:%M:%S} web1 app[42]: ip={ip} method=GET path={path} status={status} bytes=512 duration_ms={dur}"
    if fmt == "apache_error":
        return (f"[{DAYS[ts.weekday()]} {MONTHS[ts.month - 1]} {ts.day:02d} {ts:%H:%M:%S}.123456 {ts.year}] [core:error] [pid 7] "
                f"[client {ip}:4242] request failed: {path}")
    if fmt == "alb":
        parts = [Decimal(dur) / 1000 - Decimal("0.002"), Decimal("0.001"), Decimal("0.001")]
        a, b, c = (f"{x:.3f}" for x in parts)
        return (f'https {ts:%Y-%m-%dT%H:%M:%S}.123456Z app/lb/1 {ip}:5555 10.0.0.1:80 {a} {b} {c} {status} {status} 34 512 '
                f'"GET https://example.com:443{path}?x=1 HTTP/1.1" "ua" - -')
    if fmt == "csv":
        return f"{stamp(ts)},{ip},GET,{path},{status},512,{dur}"
    if fmt == "json_v2":
        return json.dumps({"v": 2, "time": ts.timestamp(), "client": {"ip": ip}, "req": {"m": "GET", "p": path},
                           "res": {"s": status, "b": 512}, "latency_us": dur * 1000})
    return (f'<134>1 {stamp(ts)} web1 app 42 - [req@1 ip="{ip}" method="GET" path="{path}" status="{status}" bytes="512" ms="{dur}"] x')


def make_records(rng: random.Random, n: int, start: datetime, *, alb: bool = False) -> list[dict[str, Any]]:
    out = []
    for _i in range(n):
        ts = start + timedelta(seconds=rng.randint(0, 6 * 3600))
        status = rng.choice([200] * 6 + [404, 500, 502, 503])
        dur = rng.randint(3, 900) if not alb else rng.randint(5, 900)
        out.append({"ts": ts, "ip": f"10.0.{rng.randint(0, 3)}.{rng.randint(1, 50)}", "path": rng.choice(PATHS), "status": status, "duration_ms": dur})
    return out


def burst(rng: random.Random, ip: str, start: datetime, count: int) -> list[dict[str, Any]]:
    return [{"ts": start + timedelta(seconds=rng.randint(0, 59)), "ip": ip, "path": "/login", "status": 401, "duration_ms": rng.randint(3, 50)}
            for _ in range(count)]


JUNK = ["이건 로그가 아닌 줄", "###", "10.0.0.1 - - [bad date] \"GET\"", "{broken json", '{"ts":"nope","ip":"1.1.1.1"}',
        "<134>1 not-a-date", "[Sat Oct 10 broken", "Oct 99 25:61:61 x app[1]: oops"]
STACK = ["Traceback (most recent call last):", '  File "x.py", line 3, in <module>', "\tat com.example.Foo.bar(Foo.java:12)"]


def write_sample(directory: Path, fmt: str, seed: int, *, size: int = 400, corrupt: bool = False, gz: bool = False,
                 traces: bool = False) -> tuple[Path, list[str]]:
    """샘플 파일 하나를 쓰고 (경로, 줄 목록)을 돌려준다. 시간 순서는 일부러 뒤섞고, 한 IP의 급증과 느린 요청이 들어 있다."""
    rng = random.Random(seed)
    start = datetime(2026, 10, 10, 12, 0, tzinfo=UTC)
    base = [{"ts": start + timedelta(minutes=10 * k), "ip": "10.9.9.9", "path": "/", "status": 200, "duration_ms": 10} for k in range(36)]
    records = make_records(rng, size, start, alb=fmt == "alb") + base + burst(rng, "10.9.9.9", start + timedelta(minutes=95), 80)
    rng.shuffle(records)
    lines = [render(fmt, r) for r in records]
    if fmt == "csv":
        lines.insert(0, CSV_HEAD)
    if traces:
        for i in range(0, len(lines), 97):
            lines[i:i] = STACK
    if corrupt:
        for i in range(0, len(lines), 41):
            lines.insert(i, JUNK[i % len(JUNK)])
    data = ("\n".join(lines) + "\n").encode("utf-8")
    if corrupt:  # 잘못된 인코딩: 줄 하나의 경로 안에 UTF-8이 아닌 바이트를 넣는다
        data = data.replace(b"/health", b"/he\xff\xfealth", 3)
    path = directory / (f"{fmt}.log" + (".gz" if gz else ""))
    path.write_bytes(gzip.compress(data) if gz else data)
    return path, lines
