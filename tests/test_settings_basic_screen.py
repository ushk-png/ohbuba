"""2F-50 PR-3: 기본 설정 화면 8개, 고급 검색, 고정 표시, 보안 성격 확인 카드, 한도류 즉시 변경과 되돌리기."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from fakes import FakeClock
from ohbuba import config_schema, config_store, settings_view
from ohbuba.config import Config
from ohbuba.errors import ConfigError
from test_2f5_ui_polish import STATIC_DIR, run_ui

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "reports" / "settings-inventory" / "settings-table.md"
ALL_KEYS = [s.path for s in config_schema.SETTINGS]


def table_kinds() -> dict[str, str]:
    out = {}
    for line in TABLE.read_text(encoding="utf-8").splitlines():
        if re.match(r"\|\s*\d+\s*\|", line):
            cells = [c.strip() for c in line.split("|")]
            out[cells[3].strip("`")] = cells[10]
    return out


# ------------------------------------------------------------------ 분류가 조사 보고서의 표와 같다
def test_classification_matches_the_inventory_table_and_loses_no_setting():
    table = table_kinds()
    assert len(table) == len(ALL_KEYS) == 222 and set(table) == set(ALL_KEYS)  # 지운 설정 0개, 표와 스키마가 같은 키
    names = {"기본 화면": "basic", "말로 조정(한도류)+고급": "limit", "고급(접힘)": "plain", "고급(접힘)·보안 성격": "security"}
    for key, label in table.items():
        want = "fixed" if key in settings_view.FIXED_KEYS else names[label]
        assert settings_view.kind_of(key) == want, key
    kinds = [settings_view.kind_of(k) for k in ALL_KEYS]
    assert kinds.count("basic") == 8 and kinds.count("fixed") == 5
    assert len(set(settings_view.BASIC_KEYS)) == 8 and set(settings_view.BASIC_KEYS) <= set(ALL_KEYS)


def test_unknown_new_setting_is_treated_as_security():
    assert settings_view.kind_of("some.new.key") == "security"  # 애매하면 보안


def test_the_four_security_cases_named_in_the_instruction_are_security():
    for key in ("approvals.max_approvals_per_task", "supervisor.plan_check.enabled", "skills.enabled", "schedule.enabled"):
        if key in config_schema.BY_PATH:
            assert settings_view.kind_of(key) == "security", key


def test_fixed_keys_are_in_the_schema_and_still_exist_with_their_defaults():
    for key in settings_view.FIXED_KEYS:
        assert key in config_schema.BY_PATH
        assert settings_view.meta_for(Config().raw)[key]["kind"] == "fixed"


def test_meta_gives_every_setting_a_description_and_default():
    meta = settings_view.meta_for(Config().raw)
    assert set(meta) == set(ALL_KEYS) and all(m["desc"] and "default" in m for m in meta.values())


def test_meaning_sentences_for_the_basic_items():
    assert settings_view.meaning("budget.daily_usd", 50) == "하루 50달러까지 쓰고 멈춰요."
    assert settings_view.meaning("budget.daily_usd", 12.5) == "하루 12.5달러까지 쓰고 멈춰요."
    assert "90분" in settings_view.meaning("limits.hard_max_minutes", 90)
    assert "15달러" in settings_view.meaning("limits.interactive_cost_usd", 15)
    assert "바로 멈춰요" in settings_view.meaning("limits.grace.level_interactive", 0)
    assert "넉넉히" in settings_view.meaning("limits.grace.level_interactive", 3)
    assert "고위험" in settings_view.meaning("approvals.mode", "") and "중간 위험" in settings_view.meaning("approvals.mode", "medium_up")
    assert "저장하기 전에" in settings_view.meaning("memory.save_mode", "confirm")
    assert settings_view.meaning("ui.theme", "dark") and settings_view.meaning("other.key", 1) == ""


# ------------------------------------------------------------------ 변경 처리(SettingsChanges)
@pytest.fixture
def changes(tmp_path, ohbuba_home):
    from ohbuba.config import load_config

    audit = []
    clock = FakeClock()
    sc = settings_view.SettingsChanges(load_raw=lambda: load_config().raw, audit=lambda kind, **kw: audit.append((kind, kw)),
                                       clock=clock.time)
    sc.audit_rows, sc.clock = audit, clock
    return sc


def value(key):
    from ohbuba.config import load_config

    return settings_view.get_value(load_config().raw, key)


def test_limit_setting_changes_immediately_and_can_be_undone_without_a_time_limit(changes):
    r = changes.request({"limits.interactive_cost_usd": 20})
    assert r["status"] == 200 and r["changes"] == {"limits.interactive_cost_usd": 20} and len(r["change_ids"]) == 1
    assert value("limits.interactive_cost_usd") == 20
    assert changes.audit_rows[0][0] == "setting_change" and "15 -> 20" in changes.audit_rows[0][1]["detail"]
    assert "사용자 단추" in changes.audit_rows[0][1]["detail"]
    changes.clock.advance(7 * 24 * 3600)  # 시간 제한이 없다
    u = changes.undo(r["change_ids"][0])
    assert u["status"] == 200 and value("limits.interactive_cost_usd") == 15
    assert "20 -> 15" in changes.audit_rows[1][1]["detail"] and "되돌리기" in changes.audit_rows[1][1]["detail"]
    assert changes.undo(r["change_ids"][0])["status"] == 404  # 두 번 되돌리지 않는다


def test_undo_refuses_when_the_value_changed_again(changes):
    r = changes.request({"budget.daily_usd": 60})
    changes.request({"budget.daily_usd": 70})
    assert changes.undo(r["change_ids"][0])["status"] == 409 and value("budget.daily_usd") == 70


def test_security_setting_needs_the_confirm_card_and_nothing_changes_before(changes):
    r = changes.request({"supervisor.plan_check.enabled": True})
    card = r["confirm"]
    assert r["status"] == 200 and "changes" not in r and card["items"] == [{"key": "supervisor.plan_check.enabled", "before": "꺼짐", "after": "켜짐"}]
    assert value("supervisor.plan_check.enabled") is False or value("supervisor.plan_check.enabled") is None
    assert changes.audit_rows == []
    ok = changes.confirm(card["id"])
    assert ok["status"] == 200 and value("supervisor.plan_check.enabled") is True
    assert "사용자 확인 카드" in changes.audit_rows[0][1]["detail"] and "꺼짐 -> 켜짐" in changes.audit_rows[0][1]["detail"]
    assert changes.confirm(card["id"])["status"] == 404  # 카드는 한 번만


def test_confirm_card_cancel_expiry_and_stale_value(changes):
    card = changes.request({"approvals.max_approvals_per_task": 12})["confirm"]
    assert changes.cancel(card["id"])["cancelled"] and changes.confirm(card["id"])["status"] == 404
    card = changes.request({"approvals.max_approvals_per_task": 12})["confirm"]
    changes.clock.advance(settings_view.CONFIRM_TTL_SEC + 1)
    assert changes.confirm(card["id"])["status"] == 404  # 오래된 카드는 쓰이지 않는다
    card = changes.request({"approvals.max_approvals_per_task": 12})["confirm"]
    config_store.update({"approvals.max_approvals_per_task": 7})  # 그 사이 다른 곳에서 바뀜
    assert changes.confirm(card["id"])["status"] == 409 and value("approvals.max_approvals_per_task") == 7


def test_mixed_request_with_a_security_key_applies_nothing_until_confirmed(changes):
    r = changes.request({"budget.daily_usd": 77, "supervisor.plan_check.enabled": True})
    assert "confirm" in r and value("budget.daily_usd") == 50
    assert changes.confirm(r["confirm"]["id"])["status"] == 200 and value("budget.daily_usd") == 77


def test_security_changes_have_no_undo_button_and_cannot_be_undone_by_id(changes):
    card = changes.request({"supervisor.plan_check.enabled": True})["confirm"]
    changes.confirm(card["id"])
    entry = changes.public_recent()[0]
    assert entry["undo"] is False
    assert changes.undo(entry["id"])["status"] == 403 and value("supervisor.plan_check.enabled") is True


def test_fixed_setting_change_is_refused_even_with_a_valid_value(changes):
    before = value("memory.index_tool_output")
    for key in settings_view.FIXED_KEYS:
        r = changes.request({key: not config_schema.BY_PATH[key].default})
        assert r["status"] == 403 and "고정" in r["error"]
    assert changes.request({"memory.index_tool_output": True, "budget.daily_usd": 60})["status"] == 403  # 같이 와도 아무것도 안 바뀜
    assert value("budget.daily_usd") == 50 and value("memory.index_tool_output") == before and changes.audit_rows == []


def test_bad_values_unknown_keys_and_unchanged_values(changes):
    assert changes.request({"budget.daily_usd": -5})["status"] == 400  # 범위 밖: 확인 카드도 만들지 않는다
    assert changes.request({"supervisor.plan_check.min_requirements": 0})["status"] == 400
    assert changes.request({"no.such.key": 1})["status"] == 400 and changes.request({})["status"] == 400
    same = changes.request({"budget.daily_usd": 50})
    assert same["status"] == 200 and same["change_ids"] == [] and changes.audit_rows == []


def test_failed_audit_does_not_undo_the_change(tmp_path, ohbuba_home):
    from ohbuba.config import load_config

    def boom(*a, **kw):
        raise RuntimeError("기록 실패")

    sc = settings_view.SettingsChanges(load_raw=lambda: load_config().raw, audit=boom)
    assert sc.request({"budget.daily_usd": 60})["status"] == 200 and value("budget.daily_usd") == 60


# ------------------------------------------------------------------ 서버 길(토큰·Origin, 응답 모양)
@pytest.fixture
def stack(tmp_path, ohbuba_home, monkeypatch):
    from test_usability import _close, _stack

    s = _stack(tmp_path, ohbuba_home, [], monkeypatch, telegram=False)
    yield s
    _close(s)


def post(s, path, body, *, csrf=True):
    token = json.loads(s.req("GET", "/api/connections")[1])["csrf"] if csrf else ""
    resp, raw = s.req("POST", path, {**body, **({"csrf": token} if csrf else {})})
    return resp.status, json.loads(raw)


def test_get_config_gives_kind_default_and_description_for_every_setting_and_the_meaning_of_basic_ones(stack):
    got = json.loads(stack.req("GET", "/api/config")[1])
    assert set(got["meta"]) == set(ALL_KEYS) == set(got["values"])
    assert got["meta"]["budget.daily_usd"]["meaning"] == "하루 50달러까지 쓰고 멈춰요."
    assert [k for k, m in got["meta"].items() if m["kind"] == "basic"] == [k for k in ALL_KEYS if k in settings_view.BASIC_KEYS]
    assert got["meta"]["budget.daily_usd"]["default"] == 50 and got["recent"] == []


def test_fixed_security_and_limit_over_http_with_audit_rows(stack):
    st, r = post(stack, "/api/config", {"changes": {"memory.index_tool_output": True}})
    assert st == 403 and "고정" in r["error"] and value("memory.index_tool_output") is False
    st, r = post(stack, "/api/config", {"changes": {"supervisor.plan_check.enabled": True}})
    assert st == 200 and r["confirm"]["items"][0]["after"] == "켜짐" and not value("supervisor.plan_check.enabled")
    st, r2 = post(stack, "/api/config/confirm", {"id": r["confirm"]["id"]})
    assert st == 200 and value("supervisor.plan_check.enabled") is True
    st, r = post(stack, "/api/config", {"changes": {"budget.daily_usd": 65}})
    assert st == 200 and len(r["change_ids"]) == 1 and r["recent"][0]["undo"] is True
    assert value("budget.daily_usd") == 65
    st, u = post(stack, "/api/config/undo", {"id": r["change_ids"][0]})
    assert st == 200 and value("budget.daily_usd") == 50
    kinds = [row["detail"] for row in stack.audit.rows("setting_change")]
    assert any("꺼짐 -> 켜짐" in d for d in kinds) and any("50 -> 65" in d for d in kinds) and any("65 -> 50" in d for d in kinds)


@pytest.mark.parametrize("path", ["/api/config", "/api/config/confirm", "/api/config/cancel", "/api/config/undo"])
def test_write_paths_need_csrf_session_and_this_computer(stack, path):
    body = {"changes": {"budget.daily_usd": 61}} if path == "/api/config" else {"id": "x"}
    assert post(stack, path, body, csrf=False)[0] == 403  # 확인 값 없음
    assert post(stack, path, {**body}, csrf=True)[0] in (200, 400, 404, 409)  # 확인 값이 있으면 처리기까지 간다
    resp, _ = stack.req("POST", path, {**body, "csrf": "틀림"})
    assert resp.status == 403


def test_confirm_endpoint_cannot_apply_values_the_screen_invents(stack):
    st, r = post(stack, "/api/config", {"changes": {"supervisor.plan_check.enabled": True}})
    st, out = post(stack, "/api/config/confirm", {"id": r["confirm"]["id"], "changes": {"approvals.mode": "medium_up"},
                                                   "value": False, "key": "budget.daily_usd"})
    assert st == 200 and value("supervisor.plan_check.enabled") is True
    assert value("budget.daily_usd") == 50 and value("approvals.mode") in ("", None, "high_only")


# ------------------------------------------------------------------ 지금 화면에서 바꿀 수 있던 15개는 계속 바꿀 수 있다
OLD_VISIBLE = ["approvals.mode", "memory.save_mode", "memory.enabled", "budget.daily_usd", "limits.grace.level_interactive",
               "limits.interactive_cost_usd", "limits.hard_max_minutes", "attachments.enabled", "skills.enabled",
               "skills.tools_enabled", "apps.enabled", "schedule.enabled", "ui.theme", "ui.font_size", "ui.enter_to_send"]


def test_every_setting_that_was_changeable_on_the_old_screen_is_still_changeable(stack):
    from ohbuba.config import load_config

    default = config_schema.BY_PATH
    for key in OLD_VISIBLE:
        if key.startswith("ui."):
            continue  # 화면 모양은 이 브라우저에만 저장한다(서버 길 없음, 아래 JS 시험에서 확인)
        cur = settings_view.get_value(load_config().raw, key)
        s = default[key]
        new = (not cur) if isinstance(cur, bool) else ("medium_up" if key == "approvals.mode" else
              (s.choices[-1] if s.choices and s.choices[-1] != cur else (s.choices[0] if s.choices else cur + 1)))
        st, r = post(stack, "/api/config", {"changes": {key: new}})
        assert st == 200, (key, r)
        if "confirm" in r:
            assert settings_view.kind_of(key) == "security"
            st, r = post(stack, "/api/config/confirm", {"id": r["confirm"]["id"]})
            assert st == 200, (key, r)
        assert settings_view.get_value(load_config().raw, key) == new, key


def test_fixed_keys_were_never_on_the_old_visible_list():
    assert not set(OLD_VISIBLE) & settings_view.FIXED_KEYS  # 고정으로 바뀐 것 중 화면에서 바꿀 수 있던 것은 없다


# ------------------------------------------------------------------ 화면 코드(JS)
APP = (STATIC_DIR / "app.js").read_text(encoding="utf-8")


def block(start, end):
    i = APP.index(start)
    return APP[i:APP.index(end, i) + len(end)]


def test_first_screen_lists_exactly_the_eight_basic_items():
    keys = re.findall(r'"([a-z_.]+)": 1', block("var ESSENTIAL_KEYS", "};"))
    assert sorted(keys) == sorted(settings_view.BASIC_KEYS) and len(keys) == 8
    freq = re.findall(r'"([a-z_.]+)"', block("var FREQ = [", "];"))
    assert freq == list(settings_view.BASIC_KEYS)


def test_advanced_section_lists_every_other_setting_once_in_groups():
    """첫 화면 8개, 화면에서 빼기로 이미 정한 3개(HIDDEN_KEYS), 일반의 "작업 방식" 묶음 10개를 뺀 모든 설정이
    고급에 한 번씩 나온다."""
    code = f"""
      function el(tag, cls, text) {{ var e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }}
      {block("  var WORKSTYLE_KEYS = [", "];")}
      {block("  var GROUPS = [", "];")}
      {block("  var ESSENTIAL_KEYS = {", "};")}
      {block("  var HIDDEN_KEYS = {", "};")}
      {block("  function groupOf(key) {", chr(10) + "  }")}
      var settingsData = {{ recent: [], meta: {{}} }};
      var seen = [];
      function settingRow(k) {{ seen.push(k); return el("div", "row", k); }}
      function metaOf(k) {{ return [k, ""]; }}
      function connectPost() {{ return new Promise(function () {{}}); }}
      function settingsNote() {{}}
      function loadSettings() {{}}
      {block("  function appendAdvanced(", chr(10) + "  }")}
      var values = {{}}; {json.dumps(ALL_KEYS)}.forEach(function (k) {{ values[k] = 1; }});
      var box = el("div"); appendAdvanced(box, values, function (k) {{ return values[k]; }});
      var uniq = {{}}; seen.forEach(function (k) {{ uniq[k] = (uniq[k] || 0) + 1; }});
      done({{ seen: seen.length, distinct: Object.keys(uniq).length, dup: seen.length - Object.keys(uniq).length,
              hidden: Object.keys(HIDDEN_KEYS), basic: Object.keys(ESSENTIAL_KEYS), workstyle: WORKSTYLE_KEYS,
              leaked: WORKSTYLE_KEYS.filter(function (k) {{ return seen.indexOf(k) >= 0; }}),
              grouped: WORKSTYLE_KEYS.map(groupOf) }});
    """
    out, _ = run_ui(code)
    assert out["dup"] == 0 and len(out["hidden"]) == 3 and len(out["basic"]) == 8
    assert out["workstyle"] == ["methods.enabled", "gear.enabled", "gear3.max_minutes", "gear3.max_usd", "signals.enabled",
                                "multi_item.enabled", "knowhow_link.enabled",
                                "compare.enabled", "compare.run_limit_usd", "compare.month_limit_usd", "supervisor.plan_check.enabled", "supervisor.checkpoint.enabled",
                                "supervisor.verify.enabled"]
    assert out["leaked"] == [] and out["grouped"] == ["작업 방식"] * 13
    assert out["seen"] == 222 - 8 - 3 - 13 == 198  # 기본 8 + 화면에서 뺀 3 + 작업 방식 13 + 고급 198 = 222


def test_search_covers_name_description_and_key_and_has_a_clear_button():
    assert "window.OhbubaUI.matches(query, [m[0], m[1], descOf(k), k])" in APP
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="set-q-clear"' in html and 'aria-label="검색어 지우기"' in html and 'class="tv-input"' in html
    assert '$("set-q-clear").onclick' in APP


def test_row_shows_fixed_security_and_changed_marks_and_plain_meaning():
    row = block("  function settingRow(key, value, group) {", chr(10) + "  }")
    assert "고정(바꿀 수 없음)" in row and "보안 설정" in row and "기본값과 달라요" in row and "기본값으로" in row
    assert "sm.meaning" in row and 'kind === "fixed"' in row
    assert "saveChange(key, sm.default)" in row


def test_confirm_card_is_a_labelled_group_with_keyboard_focus_and_no_motion():
    card = block("  function showConfirmCard(card) {", chr(10) + "  }")
    assert 'setAttribute("role", "group")' in card and "yes.focus()" in card and '"/api/config/confirm"' in card
    assert "innerHTML" not in card
    css = (STATIC_DIR / "app.css").read_text(encoding="utf-8")
    assert "animation" not in css[css.index("/* 설정 화면 정리(2F-50 PR-3) */"):]  # 움직임 없음(reduced-motion과 충돌 없음)


def test_save_shows_confirm_card_or_undo_button():
    save = block("  function saveChange(key, value) {", chr(10) + "  }")
    assert "r.confirm" in save and "showConfirmCard(r.confirm)" in save and "addUndoButton(note, r.change_ids[0])" in save


def test_search_of_200_items_is_fast_enough_in_the_script_engine():
    code = """
      var NAMES = {}; var items = [];
      for (var i = 0; i < 200; i++) items.push(["설정 이름 " + i, "한 줄 설명 " + i, "group.key_" + i]);
      var c = process.cpuUsage(); var t = Date.now(); var n = 0;
      for (var r = 0; r < 50; r++) items.forEach(function (it) { if (window.OhbubaUI.matches("99", it)) n++; });
      var u = process.cpuUsage(c);
      done({ ms: (u.user + u.system) / 1000, wall: Date.now() - t, n: n });
    """
    out, _ = run_ui(code)
    # 검색이 쓴 CPU 시간을 잰다. 벽시계는 병렬 시험이 CPU를 나눠 쓰는 시간까지 세어 Windows CI에서 흔들렸다(값은 실패 때 함께 보인다)
    assert out["ms"] < 1000 and out["n"] == 100, out  # "99"는 99번·199번 두 항목에 있다. 항목 200개 × 50번 검색이 1초 안


def test_config_endpoint_exception_unknown_config_error_is_not_raised_for_valid_setting(ohbuba_home):
    with pytest.raises(ConfigError):
        config_store.update({"budget.daily_usd": -1})


def test_preview_file_is_current_fake_only_and_has_no_external_address():
    import importlib.util

    spec = importlib.util.spec_from_file_location("make_settings_preview", ROOT / "scripts" / "make_settings_preview.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    text = (ROOT / "reports" / "settings-simplify" / "preview.html").read_text(encoding="utf-8")
    assert text == mod.build(), "미리보기가 오래됨: python scripts/make_settings_preview.py 로 다시 만든다"
    assert "http://" not in text and "https://" not in text and "/Users/" not in text
