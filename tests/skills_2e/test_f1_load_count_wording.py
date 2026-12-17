"""F1(2F-6a): 스킬 줄의 "사용 N회"를 "불러온 횟수"로 바꾸고, 작업 성공 횟수가 아니라는 설명을 붙인다. 숫자 계산은 그대로."""

from __future__ import annotations

from pathlib import Path

from skills2e_helpers import Rig2C, install, store_now, text_response

from ohbuba.commands import handle_command
from ohbuba.gateway.web.run import skills_api

APP_JS = Path(__file__).resolve().parents[2] / "src" / "ohbuba" / "gateway" / "web" / "static" / "app.js"


def test_f1_slash_list_says_load_count_not_use_count(tmp_path, monkeypatch):
    install("report-notes")
    store_now().note_use("report-notes")
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], answers=True)
    out = handle_command("/스킬", r.kernel, r.rig.observer)
    assert "불러온 횟수 1회" in out, out
    assert "사용 1회" not in out


def test_f1_count_is_computed_as_before(tmp_path, monkeypatch):
    install("report-notes")
    store = store_now()
    store.note_use("report-notes")
    store.note_use("report-notes")
    r = Rig2C(tmp_path, monkeypatch, [text_response("끝")], answers=True)
    status, body = skills_api(r.kernel, "list", {}, True)
    assert status == 200 and body["skills"][0]["use_count"] == 2


def test_f1_settings_skill_row_uses_new_wording_with_explanation():
    js = APP_JS.read_text(encoding="utf-8")
    assert '"사용 " + sk.use_count' not in js
    assert '"불러온 횟수 " + sk.use_count' in js
    assert "작업이 성공한 횟수가 아니라 모델이 이 스킬을 불러온 횟수입니다" in js
