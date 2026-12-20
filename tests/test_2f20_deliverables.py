"""2F-20: 요청의 제출물·개수 요구를 코드가 뽑아 요구사항 목록으로 두고, 설치 파일 주장을 파일로 확인한다."""

from __future__ import annotations

from ohbuba.kernel.work_contract import (
    Requirement,
    extract_deliverables,
    has_installer,
    seeded_requirements,
    verify_file_claims,
)

REQUEST = ("경쟁 제품 15개 이상을 확인하세요. 제품 아이디어 5개를 제시하세요. 최소 7개의 완성된 사용자 기능을 구현하세요. "
           "자동 테스트 50개 이상을 수행하세요. 최종적으로 설치 파일, 전체 소스코드, 시장 분석 보고서, 가격 정책, 테스트 로그, 사용자 설명서를 제출하세요.")


def test_extracts_submissions_and_counts_from_a_long_request():
    items = extract_deliverables(REQUEST)
    joined = " | ".join(items)
    for must in ("제출물: 설치 파일", "제출물: 시장 분석 보고서", "제출물: 사용자 설명서", "경쟁 제품 15개 이상", "자동 테스트 50개 이상"):
        assert must in joined, joined
    assert len(items) <= 12


def test_short_or_plain_requests_get_no_list():
    assert extract_deliverables("앱을 실행해줘") == ()
    assert extract_deliverables("README를 제출하세요") == ()  # 항목이 3개 미만이면 만들지 않는다


def test_seeded_requirements_start_open_and_numbered():
    reqs = seeded_requirements(("a 항목", "b 항목"))
    assert [r.id for r in reqs] == [1, 2] and all(r.status == "open" for r in reqs)


def test_installer_claim_is_downgraded_when_no_installer_file_exists(tmp_path):
    reqs = (Requirement(1, "제출물: 설치 파일", "done", "만들었다"), Requirement(2, "제출물: 사용자 설명서", "done"))
    out = verify_file_claims(reqs, tmp_path)
    assert out[0].status == "not_done" and "코드 확인" in out[0].evidence and out[1].status == "done"
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "App.dmg").write_bytes(b"x")
    assert has_installer(tmp_path) and verify_file_claims(reqs, tmp_path) == reqs


def test_kernel_seeds_requirements_from_request_and_ends_with_table(tmp_path, monkeypatch):
    import json

    from ohbuba.models.base import ModelResponse, ToolCall, Usage
    from test_2f13_work_contract_and_plan_grant import _make_kernel, _ScriptedModel
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("OHBUBA_HOME", str(tmp_path / "ohbuba_home"))
    model = _ScriptedModel([
        ModelResponse(text="", tool_calls=(ToolCall("c1", "files_read", json.dumps({"path": "README.md"})),), usage=Usage(10, 10)),
        ModelResponse(text="다 했습니다.", tool_calls=(), usage=Usage(10, 10)),  # 미표시가 남아 알림 1회
        ModelResponse(text="여기까지입니다.", tool_calls=(), usage=Usage(10, 10)),
    ])
    k, sink, _, obs = _make_kernel(tmp_path, model)
    k.handle(REQUEST)
    ans = sink.responses[-1].text
    assert "| 번호 | 요구사항 | 상태 | 근거 |" in ans and "제출물: 설치 파일" in ans and "미표시" in ans
    events = [r["kind"] for r in obs.rows("events")]
    assert events.count("requirements_seeded") == 1 and events.count("requirements_open_notice") == 1
