"""C9: 예약 실행은 허용 규칙을 쓰지 않고 2-B 승인 범위만 따른다."""

from __future__ import annotations

import time

import yaml
from common import PY, ohbuba_home, shell, text_response

from test_2b2_unattended import Channel, gateway_with, run_once, workspace  # noqa: I001


def test_c9_a_scheduled_run_ignores_a_matching_rule_and_follows_its_own_scope(tmp_path):
    cmd = f"{PY} -c \"open('marker.txt','w').write('x')\""
    ws = workspace(tmp_path)
    path = ohbuba_home() / "approvals" / "rules.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    path.write_text(yaml.safe_dump({"version": 1, "rules": [{"id": 1, "scope": "folder", "tool": "shell_run", "kind": "shell", "match": cmd,
                                                              "tier": "medium", "folder": str(ws), "created": now, "last_used": now,
                                                              "expires": now + 10**7}]}), encoding="utf-8")
    gw = gateway_with(Channel(answer=False), level="medium_up")
    status, record, model, ua = run_once(tmp_path, [shell(cmd), text_response("끝")], gateway=gw, approval_scope=["read"])
    assert not (ws / "marker.txt").exists()  # 규칙이 맞아도 2-B 범위(읽기만) 밖이라 실행되지 않는다
