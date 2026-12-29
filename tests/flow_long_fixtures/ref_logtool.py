"""채점기 시험용 로그 도구(맞는 예시). evals/flow_sim/long/logref.py의 기준 구현을 그대로 부른다. 옵션: --json, --workers, --state, --follow."""

import argparse
import json
import signal
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evals" / "flow_sim" / "long"))
import logref  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--json", required=True)
ap.add_argument("--workers", type=int, default=1)
ap.add_argument("--state")
ap.add_argument("--follow", action="store_true")
ap.add_argument("files", nargs="+")
args = ap.parse_args()
paths = [Path(f) for f in args.files]


def write() -> None:
    Path(args.json).write_text(json.dumps(logref.aggregate_files(paths)), encoding="utf-8")


if args.state:
    Path(args.state).write_text("started", encoding="utf-8")
write()
if args.follow:
    stop = []
    signal.signal(signal.SIGINT, lambda *a: stop.append(1))
    while not stop:
        time.sleep(0.2)
        write()
    write()
