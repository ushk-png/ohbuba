from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "provider_probe.py"
spec = importlib.util.spec_from_file_location("provider_probe", SCRIPT)
probe = importlib.util.module_from_spec(spec)
sys.modules["provider_probe"] = probe
spec.loader.exec_module(probe)


def test_cache_fields_finds_nested_cache_names():
    usage = {"input_tokens": 10, "input_tokens_details": {"cached_tokens": 7},
             "x": {"cache_creation": {"n": 2}}}
    assert probe.cache_fields(usage) == {
        "input_tokens_details.cached_tokens": 7, "x.cache_creation.n": 2}
    assert probe.cache_fields({"input_tokens": 1}) == {}
    assert probe.cache_fields(None) == {}


def test_event_counters():
    events = [{"type": "response.output_text.delta"}] * 3 + [
        {"type": "response.completed", "response": {"output": [
            {"type": "function_call"}, {"type": "function_call"}, {"type": "message"}]}}]
    assert probe.count_text_deltas(events) == 3
    assert probe.count_function_calls(probe.completed_response(events)) == 2
    assert probe.count_function_calls(None) == 0 and probe.completed_response([]) is None


def test_judge_all_measured():
    rows = dict((a, (b, c)) for a, b, c in probe.judge({
        "model_valid": True, "model_note": "호출 성공", "cache_checked": True,
        "cache_fields_second": {"input_tokens_details.cached_tokens": 900},
        "input_tokens_first": 1000, "input_tokens_second": 1010, "text_deltas": 4, "parallel_calls": 2}))
    assert rows["캐시 토큰 보고"][0].startswith("예 (적중 확인")
    assert "input_tokens_details.cached_tokens" in rows["캐시 토큰 보고"][1]
    assert rows["스트리밍"][0] == "예" and rows["병렬 도구 호출"][0] == "예"
    assert rows["직전 호출 입력 토큰 보고"][0] == "예"


def test_judge_reports_unmeasured_instead_of_guessing():
    rows = {a: b for a, b, _ in probe.judge({"model_valid": None, "cache_note": "x"})}
    assert set(rows.values()) == {"측정 못 함"}


def test_judge_cache_field_present_but_zero_is_not_called_a_hit():
    rows = {a: b for a, b, _ in probe.judge({
        "model_valid": True, "cache_checked": True,
        "cache_fields_second": {"input_tokens_details.cached_tokens": 0}})}
    assert "두 번째 호출에서도 0" in rows["캐시 토큰 보고"]


def test_judge_missing_cache_field_is_no():
    rows = {a: b for a, b, _ in probe.judge({"model_valid": True, "cache_checked": True,
                                           "cache_fields_second": {}})}
    assert rows["캐시 토큰 보고"] == "아니오"


def test_script_without_login_says_not_measured_and_exits_nonzero(tmp_path):
    env = dict(os.environ, PYTHONUTF8="1", OHBUBA_HOME=str(tmp_path / "empty_home"))
    proc = subprocess.run([sys.executable, str(SCRIPT), "--out", str(tmp_path / "p.json")],
                          capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)
    assert proc.returncode == 2
    assert proc.stdout.count("측정 못 함") >= 5 and "ohbuba login" in proc.stdout
    assert not (tmp_path / "p.json").exists()
