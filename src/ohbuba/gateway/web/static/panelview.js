"use strict";
// 기억·예약작업 화면의 공용 목록 보기: 검색 · 칩 · 그룹 · 줄 · 자세히 보기. 연결된 도구 화면(2F-47)의 모양(tv-*)을 쓴다.
// 서버와는 말하지 않는다. 걸러 보기와 그리기뿐이고, 단추를 누르면 app.js가 넘겨 준 함수를 부른다.
// 모든 글은 UI.node(textContent)로만 넣는다. 기억 내용·예약 이름·결과 한 줄이 마크업·링크·스크립트로 해석되지 않는다.
(function () {
  var UI = window.OhbubaUI;
  var NS = "http://www.w3.org/2000/svg";
  var ICONS = {
    x: ["M6 6l12 12M18 6L6 18"], chevron: ["M6 9l6 6 6-6"],
    book: ["M5 4.5h11a3 3 0 0 1 3 3v12H8a3 3 0 0 1-3-3z", "M5 16.5a3 3 0 0 1 3-3h11"],
    folder: ["M3 6h6l2 2h10v11H3z"], clock: ["M3.5 12a8.5 8.5 0 1 0 17 0a8.5 8.5 0 1 0-17 0", "M12 7.5V12l3 2"],
    alert: ["M12 4l9 16H3z", "M12 10v4M12 17v.5"], pause: ["M8 6v12M16 6v12"]
  };

  function icon(name, size) {
    var s = document.createElementNS(NS, "svg");
    [["viewBox", "0 0 24 24"], ["width", size || 16], ["height", size || 16], ["fill", "none"], ["stroke", "currentColor"],
      ["stroke-width", "1.8"], ["stroke-linecap", "round"], ["stroke-linejoin", "round"], ["aria-hidden", "true"], ["focusable", "false"]]
      .forEach(function (a) { s.setAttribute(a[0], String(a[1])); });
    (ICONS[name] || ICONS.book).forEach(function (d) { var p = document.createElementNS(NS, "path"); p.setAttribute("d", d); s.appendChild(p); });
    return s;
  }
  function button(text, cls, fn) {
    var b = UI.node("button", cls, text); b.type = "button";
    if (fn) b.onclick = fn;
    return b;
  }
  function pill(p) {
    var e = UI.node("span", "tv-pill tv-st-" + p[0]);
    e.appendChild(UI.node("span", "tv-dot")); e.appendChild(UI.node("span", "tv-pill-text", p[1]));
    return e;
  }

  // 단추 줄: specs = [{ text, cls, disabled, fn(ctx) }]. ctx.replace(node)는 이 단추 줄을 다른 칸(예: 고치는 칸)으로 바꾼다
  function actionRow(specs, cls, host) {
    var row = UI.node("div", cls);
    var ctx = { host: host, row: row, replace: function (node) { if (host && host.replaceChild) host.replaceChild(node, row); } };
    (specs || []).forEach(function (a) {
      var b = button(a.text, "small" + (a.cls ? " " + a.cls : ""), function () { if (a.fn) a.fn(ctx); });
      if (a.disabled) b.disabled = true;
      row.appendChild(b);
    });
    return row;
  }

  // cfg: { box, input, chipsLabel, chips:[[키, 이름, 색]], groups:[[키, 이름, 색, 아이콘]], empty, noMatch, label }
  // 항목: { id, group, chip, title, desc, note, pill:[색, 글], pillLabel, tag, actions:[], rows:[[이름, 값]], detailActions:[], fields:[검색할 글] }
  function create(cfg) {
    var st = { q: "", chip: "", open: "", closed: {} };
    var items = [];
    var box = cfg.box; box.textContent = "";
    var input = cfg.input;
    var chips = UI.node("div", "tv-chips"), chipEls = {};
    chips.setAttribute("role", "group"); chips.setAttribute("aria-label", cfg.chipsLabel);
    chips.appendChild(UI.node("span", "tv-chips-label", cfg.chipsLabel));
    cfg.chips.forEach(function (c) {
      var b = button("", "tv-chip tv-st-" + c[2], function () { st.chip = st.chip === c[0] ? "" : c[0]; draw(); });
      b.appendChild(UI.node("span", "tv-dot")); b.appendChild(UI.node("span", "tv-chip-name", c[1]));
      var n = UI.node("span", "tv-chip-count", "0"); b.appendChild(n);
      chipEls[c[0]] = { b: b, n: n, tone: c[2] }; chips.appendChild(b);
    });
    box.appendChild(chips);
    var result = UI.node("div", "tv-result"), count = UI.node("span", "tv-result-text");
    count.setAttribute("aria-live", "polite");
    var reset = button("필터 초기화", "tv-reset", function () { st.q = ""; st.chip = ""; if (input) input.value = ""; draw(); });
    reset.hidden = true;
    result.appendChild(count); result.appendChild(reset); box.appendChild(result);
    var list = UI.node("div", "tv-groups"); box.appendChild(list);
    var none = UI.node("p", "tv-empty", ""); none.hidden = true; box.appendChild(none);
    var detailBox = UI.node("div", "tv-detail-wrap"); box.appendChild(detailBox);
    var closeBtn = null;

    function inChip(it) { return !st.chip || it.chip === st.chip; }
    function textMatch(it) { return UI.matches(st.q, it.fields || [it.title, it.desc]); }
    function visible() { return items.filter(function (it) { return textMatch(it) && inChip(it); }); }
    function byId(id) { return items.filter(function (it) { return it.id === id; })[0]; }

    function closeDetail() { if (!st.open) return; var back = st.open; st.open = ""; draw(); focusItem(back); }
    function focusItem(id) {
      var b = list.querySelector ? list.querySelector('[data-id="' + String(id).replace(/"/g, "") + '"]') : null;
      if (b && b.focus) b.focus();
    }
    function openDetail(id) { st.open = st.open === id ? "" : id; draw(); if (st.open && closeBtn && closeBtn.focus) closeBtn.focus(); }

    function drawDetail() {
      detailBox.textContent = ""; closeBtn = null;
      var it = st.open ? byId(st.open) : null;
      if (!it) { st.open = ""; return; }
      var scrim = UI.node("div", "tv-scrim"); scrim.onclick = closeDetail; detailBox.appendChild(scrim);
      var panel = UI.node("div", "tv-detail pv-detail");
      panel.setAttribute("role", "dialog"); panel.setAttribute("aria-modal", "true"); panel.setAttribute("aria-label", it.title + " 자세히 보기");
      var head = UI.node("div", "tv-dhead");
      head.appendChild(UI.node("h3", "tv-dtitle", it.title));
      closeBtn = button("", "tv-dclose", closeDetail); closeBtn.setAttribute("aria-label", "닫기"); closeBtn.appendChild(icon("x", 16)); head.appendChild(closeBtn);
      panel.appendChild(head);
      var dl = UI.node("dl", "tv-dl");
      (it.rows || []).forEach(function (r) {
        if (r[1] === undefined || r[1] === null || r[1] === "") return;
        dl.appendChild(UI.node("dt", "", r[0])); dl.appendChild(UI.node("dd", "", r[1]));
      });
      dl.appendChild(UI.node("dt", "", it.pillLabel || "상태")); var dd = UI.node("dd"); dd.appendChild(pill(it.pill)); dl.appendChild(dd);
      panel.appendChild(dl);
      panel.appendChild(actionRow(it.detailActions, "row pv-dacts", panel));
      detailBox.appendChild(panel);
    }

    function row(it, group) {
      var li = UI.node("li", "tv-li pv-li");
      var b = button("", "tv-item", function () { openDetail(it.id); });
      b.dataset.id = it.id; b.setAttribute("aria-haspopup", "dialog");
      var i = UI.node("span", "tv-ic tv-c-" + group[2]); i.appendChild(icon(group[3], 18)); b.appendChild(i);
      var main = UI.node("span", "tv-main");
      main.appendChild(UI.node("span", "tv-name", it.title));
      if (it.desc) main.appendChild(UI.node("span", "tv-desc", it.desc));
      if (it.note) main.appendChild(UI.node("span", "tv-desc pv-warn", it.note));
      b.appendChild(main);
      var side = UI.node("span", "tv-side"); side.appendChild(pill(it.pill));
      if (it.tag) side.appendChild(UI.node("span", "tv-risk", it.tag));
      b.appendChild(side); li.appendChild(b);
      if ((it.actions || []).length) li.appendChild(actionRow(it.actions, "pv-acts", li));
      return li;
    }

    function draw() {
      var found = items.filter(textMatch);  // 칩 개수는 지금 검색에 맞는 항목 기준
      cfg.chips.forEach(function (c) {
        var e = chipEls[c[0]];
        e.n.textContent = String(found.filter(function (it) { return it.chip === c[0]; }).length);
        e.b.className = "tv-chip tv-st-" + e.tone + (st.chip === c[0] ? " on" : "");
        e.b.setAttribute("aria-pressed", String(st.chip === c[0]));
      });
      var shown = visible();
      count.textContent = items.length ? shown.length + "개 표시 중" : "";
      reset.hidden = !(st.q || st.chip);
      none.textContent = items.length ? cfg.noMatch : cfg.empty;
      none.hidden = !!shown.length;
      list.textContent = "";
      cfg.groups.forEach(function (g) {
        var rows = shown.filter(function (it) { return it.group === g[0]; });
        if (!rows.length) return;
        var open = !st.closed[g[0]];
        var sec = UI.node("section", "tv-group");
        var head = button("", "tv-ghead", function () { st.closed[g[0]] = open; draw(); });
        head.setAttribute("aria-expanded", String(open));
        var gi = UI.node("span", "tv-gic tv-c-" + g[2]); gi.appendChild(icon(g[3], 16)); head.appendChild(gi);
        head.appendChild(UI.node("span", "tv-gname", g[1]));
        head.appendChild(UI.node("span", "tv-gcount", rows.length + "개"));
        var ch = UI.node("span", "tv-chev" + (open ? " open" : "")); ch.appendChild(icon("chevron", 16)); head.appendChild(ch);
        sec.appendChild(head);
        if (open) { var ul = UI.node("ul", "tv-list"); rows.forEach(function (it) { ul.appendChild(row(it, g)); }); sec.appendChild(ul); }
        list.appendChild(sec);
      });
      drawDetail();
    }

    if (input) input.oninput = function () { st.q = String(input.value || "").replace(/^\s+|\s+$/g, ""); draw(); };
    box.addEventListener("keydown", function (e) {  // 자세히 보기가 열려 있으면 Esc는 그것만 닫는다
      if (e && e.key === "Escape" && st.open) { if (e.stopPropagation) e.stopPropagation(); closeDetail(); }
    });
    draw();
    return {
      state: st,
      set: function (next) { items = next || []; draw(); },
      draw: draw, open: openDetail, close: closeDetail, visible: visible
    };
  }

  // ---------------------------------------------------------------- 기억 항목(h: { del(it), edit(it, ctx) })
  var KIND_PILL = { "확인됨": ["on", "확인됨"] };
  function memoryItems(r, h) {
    var editable = !!r.editable;
    var tips = (r.knowhow || []).map(function (it) {
      var date = String(it.ts || "").slice(0, 10), scope = it.scope === "project" ? "프로젝트" : "사용자";
      var when = it.tool ? [it.tool, it.program, it.code && it.code !== "-" ? "종료 코드 " + it.code : ""].filter(Boolean).join(" · ") + " 실패 때" : it.when || "대화를 시작할 때";
      var acts = [{ text: "삭제", fn: function () { h.del(it); } }];
      return {
        id: it.id, group: "knowhow", chip: "노하우", title: it.text, desc: [it.note, when, date].filter(Boolean).join(" · "),
        pillLabel: "종류", pill: ["on", "노하우"], actions: acts, detailActions: acts,
        rows: [["내용", it.text], ["붙는 때", when], ["범위", scope], ["날짜", date], ["번호", "#" + it.id]],
        fields: [it.text, "노하우", when, scope, date, it.id]
      };
    });
    return tips.concat((r.items || []).map(function (it) {
      var scope = it.scope === "project" ? "project" : "user";
      var date = String(it.ts || "").slice(0, 10);
      var acts = [{ text: "삭제", fn: function () { h.del(it); } }];  // 서버 답이 되돌리는 방법을 함께 알린다
      if (editable) acts.push({ text: "수정", fn: function (ctx) { h.edit(it, ctx); } });
      return {
        id: it.id, group: scope, chip: it.kind, title: it.text, desc: [date, "#" + it.id].filter(Boolean).join(" · "),
        pillLabel: "종류", pill: KIND_PILL[it.kind] || ["warn", it.kind === "관찰, 미확인" ? "미확인" : String(it.kind || "")],
        actions: acts, detailActions: acts,
        rows: [["내용", it.text], ["범위", scope === "project" ? "프로젝트" : "사용자"], ["날짜", date], ["번호", "#" + it.id]],
        fields: [it.text, it.kind, scope === "project" ? "프로젝트" : "사용자", date, it.id]
      };
    }));
  }

  // ---------------------------------------------------------------- 예약 항목
  var SCOPE_NAMES = { read: "읽기", reversible: "되돌릴 수 있는 수정", irreversible: "되돌릴 수 없는 작업", external: "외부 전송", system: "시스템 명령", config: "설정 변경" };
  function scopeName(s) { return SCOPE_NAMES[s] || s; }
  function lastText(it) { return it.last ? it.last.icon + " " + it.last.label + " · " + it.last.at + " · " + it.last.line : "아직 없음"; }
  // 지금 화면이 경고로 띄우는 것들(오류, 연속 실패·한도 중지, 안 확인한 파일 수정, 확인 못 한 항목). 새 판단 기준은 없다
  function warnings(it, r) {
    var out = [];
    if (it.error) { out.push(it.error); return out; }
    if (it.never && it.never.length) out.push(it.never.map(scopeName).join(", ") + ": " + (r.never_note || ""));
    if (it.nongit_edits) out.push("git이 아닌 폴더라 고친 파일을 git으로 되돌릴 수 없습니다(예약 실행 중 파일 수정은 승인이 필요해 멈춤. 파일 편집과 셸 덮어쓰기만 백업, /백업 복원)" + (it.nongit_edit_confirmed ? "(저장할 때 확인함)" : ". 확인 기록이 없어 실행 때 읽기만 합니다. [수정]에서 확인하세요."));
    if (it.unverified) out.push(it.unverified + ". 확인할 때까지 실행되지 않습니다.");
    if (it.failures >= 2) out.push("연속 실패 " + it.failures + "회");
    if (it.limit_stops >= 1) out.push("연속 한도 중지 " + it.limit_stops + "회(자동으로 끄지 않음)");
    return out;
  }
  function needsAttention(it) {
    return !!(it.error || it.failures >= 2 || it.limit_stops >= 1 || it.unverified || (it.nongit_edits && !it.nongit_edit_confirmed));
  }
  // h: { run, toggle, edit, history, remove, confirmFile }(각각 it을 받는다)
  function scheduleItems(r, h) {
    return (r.items || []).map(function (it) {
      var state = needsAttention(it) ? "warn" : it.enabled ? "on" : "off";
      var warn = warnings(it, r), lim = it.limits || {}, remote = !!r.remote;
      var rowActs = [], all = [];
      function add(list, text, fn, extra) { var a = { text: text, fn: fn }; if (extra) Object.keys(extra).forEach(function (k) { a[k] = extra[k]; }); list.push(a); }
      if (!it.error) {
        [rowActs, all].forEach(function (l) { add(l, "지금 실행", function () { h.run(it); }, { disabled: !r.service }); });
        if (it.enabled) [rowActs, all].forEach(function (l) { add(l, "끄기", function () { h.toggle(it); }); });
        else if (!remote) [rowActs, all].forEach(function (l) { add(l, "켜기", function () { h.toggle(it); }); });
        if (!remote) add(all, "수정", function () { h.edit(it); });  // 수정·삭제는 자세히 보기에서만
        if (!remote && it.unverified) [rowActs, all].forEach(function (l) { add(l, "파일 확인", function () { h.confirmFile(it); }, { cls: "primary" }); });
      }
      [rowActs, all].forEach(function (l) { add(l, "기록", function () { h.history(it); }); });
      if (!remote) add(all, "삭제", function () { h.remove(it); });
      var when = it.error ? "" : it.schedule_text + " · " + it.timezone;
      var desc = it.error ? "" : it.schedule_text + " · 다음: " + (it.next || "없음") + (it.active ? " · 지금 " + it.active : "");
      var note = warn.length ? (!it.enabled && !it.error ? "꺼짐 · " : "") + warn[0] + (warn.length > 1 ? " 외 " + (warn.length - 1) + "건" : "") : "";
      return {
        id: it.id, group: state, chip: state, title: it.name, desc: desc, note: note,
        pill: state === "warn" ? ["warn", "주의"] : state === "on" ? ["on", "켜짐"] : ["off", "꺼짐"],
        tag: it.unread ? "읽지 않은 결과 " + it.unread : "",  // 마지막 결과는 자세히 보기에서 본다
        actions: rowActs, detailActions: all,
        rows: it.error ? [["이름", it.name], ["확인할 것", it.error]] : [
          ["일정", when], ["다음", (it.next || "없음") + (it.active ? " · 지금 " + it.active : "")], ["마지막 결과", lastText(it)],
          ["상한", (lim.max_minutes || "-") + "분 · $" + (lim.max_cost_usd || "-") + " · " + (lim.max_steps || "-") + "단계"],
          ["범위", (it.approval_scope || []).map(scopeName).join(", ")], ["사용", it.enabled ? "켜짐" : "꺼짐"],
          ["읽지 않은 결과", it.unread ? it.unread + "건(기록을 열면 읽음으로 표시)" : ""], ["확인할 것", warn.join("\n")]],
        fields: [it.name, it.schedule_text]
      };
    });
  }

  window.OhbubaPanel = { create: create, memoryItems: memoryItems, scheduleItems: scheduleItems, needsAttention: needsAttention, warnings: warnings, icon: icon };
})();
