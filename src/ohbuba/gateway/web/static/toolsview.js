"use strict";
// 사이드바 "연결된 도구" 보기(2F-47): 내장 도구, 사용자 도구, 스킬, 외부 앱을 /api/connected-tools 한 번으로 받아
// 검색 · 종류 · 상태로 걸러 보고, 그룹으로 묶어, 항목을 누르면 자세히 보기를 연다.
// 서버로 아무것도 보내지 않는다(그리기와 걸러 보기뿐). 켜기·끄기·삭제는 설정의 '스킬과 도구'에서 한다.
// 이름과 설명은 모델이나 외부가 쓴 글일 수 있어 공용 부품(textContent)으로만 넣고, 마크다운이나 링크로 해석하지 않는다.
(function () {
  var UI = window.OhbubaUI;
  var DESC_MAX = 200;
  var SVG_NS = "http://www.w3.org/2000/svg";
  var SEARCH_HINT = "이름이나 설명으로 찾기";

  // 인라인 SVG 선 아이콘(외부 글꼴·이미지 없음). 모양은 [태그, 속성] 목록이다.
  var ICONS = {
    search: [["circle", { cx: 11, cy: 11, r: 7 }], ["path", { d: "M20 20l-3.5-3.5" }]],
    x: [["path", { d: "M6 6l12 12M18 6L6 18" }]],
    grid: [["rect", { x: 4, y: 4, width: 6, height: 6, rx: 1 }], ["rect", { x: 14, y: 4, width: 6, height: 6, rx: 1 }],
      ["rect", { x: 4, y: 14, width: 6, height: 6, rx: 1 }], ["rect", { x: 14, y: 14, width: 6, height: 6, rx: 1 }]],
    tool: [["path", { d: "M14.5 6.5a4 4 0 0 0 4.9 4.9l-9 9a2.1 2.1 0 0 1-3-3l9-9a4 4 0 0 0-1.9-1.9z" }]],
    spark: [["path", { d: "M11 3l1.9 5.1L18 10l-5.1 1.9L11 17l-1.9-5.1L4 10l5.1-1.9z" }], ["path", { d: "M19 15v5M16.5 17.5h5" }]],
    file: [["path", { d: "M7 3h7l5 5v13H7z" }], ["path", { d: "M14 3v5h5" }]],
    terminal: [["rect", { x: 3, y: 4, width: 18, height: 16, rx: 2 }], ["path", { d: "M7 9l3 3-3 3M13 15h4" }]],
    globe: [["circle", { cx: 12, cy: 12, r: 9 }], ["path", { d: "M3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18" }]],
    board: [["rect", { x: 4, y: 4, width: 16, height: 16, rx: 2 }], ["path", { d: "M4 10h16M10 10v10" }]],
    download: [["path", { d: "M12 4v11M7 11l5 5 5-5M5 20h14" }]],
    eye: [["path", { d: "M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z" }], ["circle", { cx: 12, cy: 12, r: 3 }]],
    pencil: [["path", { d: "M4 20l1-4L16.5 4.5a2.1 2.1 0 0 1 3 3L8 19z" }], ["path", { d: "M14 7l3 3" }]],
    up: [["path", { d: "M12 19V5M6 11l6-6 6 6" }]],
    chevron: [["path", { d: "M6 9l6 6 6-6" }]]
  };

  function icon(name, size) {
    var svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", String(size || 16));
    svg.setAttribute("height", String(size || 16));
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.8");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    (ICONS[name] || ICONS.tool).forEach(function (part) {
      var el = document.createElementNS(SVG_NS, part[0]);
      Object.keys(part[1]).forEach(function (k) { el.setAttribute(k, String(part[1][k])); });
      svg.appendChild(el);
    });
    return svg;
  }

  // 그룹 이름 → 색과 아이콘. 표에 없는 그룹(기억, 대화, 예약 등)은 기본 회색 칸이다.
  var GROUP_STYLE = {
    "파일": { color: "blue", icon: "file" },
    "셸": { color: "purple", icon: "terminal" },
    "git": { color: "purple", icon: "terminal" },
    "웹": { color: "teal", icon: "globe" },
    "작업카드": { color: "coral", icon: "board" },
    "가져옴": { color: "pink", icon: "download" },
    "직접 만듦": { color: "pink", icon: "spark" }
  };
  var BUILTIN_ORDER = ["파일", "셸", "git", "웹", "작업카드", "기억", "대화", "예약", "스킬·도구 보조", "기타"];

  function styleOf(group, type) {
    var s = GROUP_STYLE[group];
    if (s) return s;
    return type === "skill" ? { color: "pink", icon: "spark" } : { color: "gray", icon: "tool" };
  }

  // 서버가 "기타"로 보낸 내장 도구 중 이름으로 알 수 있는 것만 작은 대응표로 그룹을 정한다. 모르면 "기타"
  function builtinGroup(kind, name) {
    if (kind && kind !== "기타") return kind;
    return /^workbench_/.test(name) ? "작업카드" : "기타";
  }

  function cut(text) {
    text = String(text === undefined || text === null ? "" : text);
    return text.length > DESC_MAX ? text.slice(0, DESC_MAX - 1) + "…" : text;
  }

  // 상태: 서버 글을 켜짐 · 꺼짐 · 주의 셋으로 줄인다. 주의의 이유(원래 글)는 줄과 자세히 보기에 그대로 남긴다.
  function stateOf(row, builtin) {
    if (builtin) return { key: "on", reason: "" };  // 내장 도구는 서버가 상태를 주지 않는다(기본 도구 목록이라 켜짐으로 본다)
    var s = String(row.state || "");
    if (row.mismatch || s === "승인 내용과 다름") return { key: "warn", reason: s || "승인 내용과 다름" };
    if (row.draft || s === "검토 대기") return { key: "warn", reason: s || "검토 대기" };
    if (s === "꺼짐") return { key: "off", reason: "" };
    if (s === "사용 중" || s === "켜짐") return { key: "on", reason: "" };
    return s ? { key: "warn", reason: s } : { key: "on", reason: "" };
  }

  // 위험 태그: 내장 도구의 승인 분류(읽기, 외부 전송 …) 글에 맞춘다. 값이 없으면 null(태그를 그리지 않는다)
  function riskOf(row, builtin) {
    var r = row.risk;
    if (r === undefined || r === null || r === "") return null;
    r = String(r);
    if (!builtin) return { key: "level", text: "위험 " + r, icon: "", raw: r };
    if (r === "읽기") return { key: "read", text: "읽기만", icon: "eye", raw: r };
    if (r === "외부 전송") return { key: "ext", text: "밖으로 나감", icon: "up", raw: r };
    if (r === "되돌릴 수 있음") return { key: "write", text: "쓰기", icon: "pencil", raw: r };
    if (r === "분류 없음") return { key: "none", text: r, icon: "", raw: r };
    return { key: "write", text: r, icon: "pencil", raw: r };
  }

  // 응답(/api/connected-tools) → 항목 목록과 안내 글. 서버 자료의 모양은 그대로 읽기만 한다.
  function collect(data) {
    var items = [], notes = [], seq = 0;
    function add(type, group, origin, row, builtin) {
      var st = stateOf(row, builtin);
      items.push({
        id: type + ":" + group + ":" + String(row.name) + ":" + (seq++), type: type, group: group, origin: origin,
        name: String(row.name === undefined || row.name === null ? "" : row.name),
        desc: String(row.description === undefined || row.description === null ? "" : row.description),
        state: st.key, reason: st.reason, risk: riskOf(row, builtin), access: row.access ? String(row.access) : "",
        version: row.version !== undefined && row.version !== null ? String(row.version) : ""
      });
    }
    var b = data.builtin || { count: 0, groups: [] };
    if (b.over_limit) notes.push("내장 도구가 많아 개수만 보입니다. (" + b.count + "개)");
    var kinds = {};
    (b.groups || []).forEach(function (g) {
      (g.tools || []).forEach(function (t) {
        var grp = builtinGroup(g.kind, String(t.name || ""));
        kinds[grp] = true;
        add("tool", grp, "내장", t, true);
      });
    });
    var groupOrder = BUILTIN_ORDER.slice();
    var tools = data.tools || { count: 0, items: [] };
    if (tools.enabled === false) notes.push("사용자 도구 기능이 꺼져 있습니다.");
    if (tools.over_limit) notes.push("사용자 도구 목록이 많아 개수만 보입니다. (" + tools.count + "개)");
    (tools.items || []).forEach(function (t) { add("tool", "사용자 도구", "사용자 도구", t, false); });
    groupOrder.push("사용자 도구");
    var apps = data.apps;
    var label = apps ? String(apps.label || "") : "";
    if (apps && label) {
      if (apps.enabled === false) notes.push(label + " 기능이 꺼져 있습니다.");
      if (apps.over_limit) notes.push(label + " 목록이 많아 개수만 보입니다. (" + apps.count + "개)");
      (apps.items || []).forEach(function (a) { add("tool", label, label, a, false); });
      groupOrder.push(label);
    }
    var skills = data.skills || { count: 0, items: [] };
    if (skills.enabled === false) notes.push("스킬 기능이 꺼져 있습니다.");
    if (skills.over_limit) notes.push("스킬 목록이 많아 개수만 보입니다. (" + skills.count + "개)");
    (skills.items || []).forEach(function (s) {
      var origin = s.origin ? String(s.origin) : "기타";
      add("skill", origin, origin, s, false);
    });
    groupOrder.push("가져옴", "직접 만듦");
    return { items: items, notes: notes, groupOrder: groupOrder };
  }

  var STATES = [["on", "켜짐"], ["off", "꺼짐"], ["warn", "주의"]];
  var KINDS = [["all", "전체", "grid"], ["tool", "도구", "tool"], ["skill", "스킬", "spark"]];

  function matches(item, q) {
    if (!q) return true;
    var needle = q.toLowerCase();
    return item.name.toLowerCase().indexOf(needle) !== -1 || item.desc.toLowerCase().indexOf(needle) !== -1;
  }

  function mount(box, data) {
    var model = collect(data);
    var all = model.items;
    var st = { kind: "all", status: "", q: "", open: "", override: {} };
    var focusAfter = null, detailReturn = null;
    var refs = { headers: {}, items: {} };

    box.textContent = "";
    var root = UI.node("div", "tv");
    box.appendChild(root);

    // 맨 위: 검색창
    var search = UI.node("div", "tv-search");
    var searchIcon = UI.node("span", "tv-search-ic");
    searchIcon.appendChild(icon("search", 18));
    var input = UI.node("input", "tv-input");
    input.type = "text";
    input.value = "";
    input.setAttribute("placeholder", SEARCH_HINT);
    input.setAttribute("aria-label", "도구와 스킬 검색");
    input.setAttribute("autocomplete", "off");
    input.setAttribute("spellcheck", "false");
    var clear = UI.node("button", "tv-clear");
    clear.type = "button";
    clear.setAttribute("aria-label", "검색어 지우기");
    clear.hidden = true;
    clear.appendChild(icon("x", 16));
    search.appendChild(searchIcon); search.appendChild(input); search.appendChild(clear);
    root.appendChild(search);

    // 종류(큰 단추 줄)
    var kindRow = UI.node("div", "tv-kinds");
    kindRow.setAttribute("role", "group");
    kindRow.setAttribute("aria-label", "종류");
    var kindBtns = {};
    KINDS.forEach(function (k) {
      var b = UI.node("button", "tv-kind");
      b.type = "button";
      b.appendChild(icon(k[2], 18));
      b.appendChild(UI.node("span", "tv-kind-name", k[1]));
      var count = UI.node("span", "tv-kind-count", "0");
      b.appendChild(count);
      b.addEventListener("click", function () { st.kind = k[0]; update(); });
      kindBtns[k[0]] = { btn: b, count: count };
      kindRow.appendChild(b);
    });
    root.appendChild(kindRow);

    // 상태 필터(작은 알약 줄)
    var chipRow = UI.node("div", "tv-chips");
    chipRow.setAttribute("role", "group");
    chipRow.setAttribute("aria-label", "상태");
    chipRow.appendChild(UI.node("span", "tv-chips-label", "상태"));
    var chipBtns = {};
    STATES.forEach(function (s) {
      var b = UI.node("button", "tv-chip tv-st-" + s[0]);
      b.type = "button";
      b.appendChild(UI.node("span", "tv-dot"));
      b.appendChild(UI.node("span", "tv-chip-name", s[1]));
      var count = UI.node("span", "tv-chip-count", "0");
      b.appendChild(count);
      b.addEventListener("click", function () { st.status = st.status === s[0] ? "" : s[0]; update(); });
      chipBtns[s[0]] = { btn: b, count: count, name: s[1] };
      chipRow.appendChild(b);
    });
    root.appendChild(chipRow);

    // 결과 줄
    var result = UI.node("div", "tv-result");
    var resultText = UI.node("span", "tv-result-text", "");
    resultText.setAttribute("aria-live", "polite");
    var reset = UI.node("button", "tv-reset", "필터 초기화");
    reset.type = "button";
    reset.hidden = true;
    result.appendChild(resultText); result.appendChild(reset);
    root.appendChild(result);

    var notesBox = UI.node("div", "tv-notes");
    model.notes.forEach(function (n) { notesBox.appendChild(UI.node("p", "hint", n)); });
    root.appendChild(notesBox);

    var listBox = UI.node("div", "tv-groups");
    root.appendChild(listBox);

    var detailBox = UI.node("div", "tv-detail-wrap");
    root.appendChild(detailBox);

    function inKind(item) { return st.kind === "all" || item.type === st.kind; }

    function visible() {
      return all.filter(function (it) { return inKind(it) && matches(it, st.q) && (!st.status || it.state === st.status); });
    }

    function renderRisk(r) {
      var tag = UI.node("span", "tv-risk tv-risk-" + r.key);
      if (r.icon) tag.appendChild(icon(r.icon, 12));
      tag.appendChild(UI.node("span", "tv-risk-text", r.text));
      return tag;
    }

    function renderPill(state) {
      var label = STATES.filter(function (s) { return s[0] === state; })[0][1];
      var pill = UI.node("span", "tv-pill tv-st-" + state);
      pill.appendChild(UI.node("span", "tv-dot"));
      pill.appendChild(UI.node("span", "tv-pill-text", label));
      return pill;
    }

    function renderItem(item) {
      var style = styleOf(item.group, item.type);
      var li = UI.node("li", "tv-li");
      var b = UI.node("button", "tv-item" + (st.open === item.id ? " on" : ""));
      b.type = "button";
      b.setAttribute("aria-haspopup", "dialog");
      b.setAttribute("aria-expanded", String(st.open === item.id));
      var ic = UI.node("span", "tv-ic tv-c-" + style.color);
      ic.appendChild(icon(style.icon, 18));
      var main = UI.node("span", "tv-main");
      main.appendChild(UI.node("span", "tv-name", item.name));
      var desc = (item.reason ? item.reason + (item.desc ? " · " : "") : "") + item.desc;
      if (desc) main.appendChild(UI.node("span", "tv-desc", cut(desc)));
      var side = UI.node("span", "tv-side");
      side.appendChild(renderPill(item.state));
      if (item.risk) side.appendChild(renderRisk(item.risk));
      b.appendChild(ic); b.appendChild(main); b.appendChild(side);
      b.addEventListener("click", function () { openDetail(item.id, b); });
      refs.items[item.id] = b;
      li.appendChild(b);
      return li;
    }

    function isOpen(key, rows, filtered) {
      if (st.override[key] !== undefined) return st.override[key];
      if (filtered) return true;  // 검색어나 상태 필터가 있으면 걸러진 결과가 보이게 모두 펼친다
      var warn = rows.some(function (r) { return r.state === "warn"; });
      return warn || (rows.length > 1 && rows.length < 4);
    }

    function renderGroups(rows) {
      listBox.textContent = "";
      refs.headers = {}; refs.items = {};
      if (!all.length) {
        listBox.appendChild(UI.node("p", "tv-empty", "도구와 스킬이 없습니다. 필요하면 대화에서 만들 수 있습니다."));
        return;
      }
      if (!rows.length) {
        listBox.appendChild(UI.node("p", "tv-empty", "일치하는 항목이 없습니다."));
        return;
      }
      var filtered = !!(st.q || st.status);
      var buckets = {}, order = [];
      rows.forEach(function (it) {
        var key = it.type + "|" + it.group;
        if (!buckets[key]) { buckets[key] = { type: it.type, group: it.group, rows: [] }; order.push(key); }
        buckets[key].rows.push(it);
      });
      var rank = model.groupOrder;
      order.sort(function (a, b) {
        var A = buckets[a], B = buckets[b];
        if (A.type !== B.type) return A.type === "tool" ? -1 : 1;
        var ia = rank.indexOf(A.group), ib = rank.indexOf(B.group);
        return (ia < 0 ? 999 : ia) - (ib < 0 ? 999 : ib);
      });
      order.forEach(function (key, idx) {
        var g = buckets[key], style = styleOf(g.group, g.type);
        var open = isOpen(key, g.rows, filtered);
        var section = UI.node("section", "tv-group");
        var head = UI.node("button", "tv-ghead");
        head.type = "button";
        head.setAttribute("aria-expanded", String(open));
        head.setAttribute("aria-controls", "tv-body-" + idx);
        var ic = UI.node("span", "tv-gic tv-c-" + style.color);
        ic.appendChild(icon(style.icon, 16));
        head.appendChild(ic);
        head.appendChild(UI.node("span", "tv-gname", g.group));
        head.appendChild(UI.node("span", "tv-gcount", g.rows.length + "개"));
        var chev = UI.node("span", "tv-chev" + (open ? " open" : ""));
        chev.appendChild(icon("chevron", 16));
        head.appendChild(chev);
        head.addEventListener("click", function () {
          st.override[key] = !open;
          focusAfter = { kind: "group", key: key };
          renderAll();
        });
        refs.headers[key] = head;
        section.appendChild(head);
        if (open) {
          var ul = UI.node("ul", "tv-list tv-c-" + style.color);
          ul.setAttribute("id", "tv-body-" + idx);
          g.rows.forEach(function (it) { ul.appendChild(renderItem(it)); });
          section.appendChild(ul);
        }
        listBox.appendChild(section);
      });
    }

    function renderDetail() {
      detailBox.textContent = "";
      var item = all.filter(function (it) { return it.id === st.open; })[0];
      if (!item) return;
      var style = styleOf(item.group, item.type);
      var scrim = UI.node("div", "tv-scrim");
      scrim.addEventListener("click", closeDetail);
      var panel = UI.node("div", "tv-detail");
      panel.setAttribute("role", "dialog");
      panel.setAttribute("aria-modal", "true");
      panel.setAttribute("aria-label", item.name + " 자세히 보기");
      var head = UI.node("div", "tv-dhead");
      var ic = UI.node("span", "tv-ic tv-c-" + style.color);
      ic.appendChild(icon(style.icon, 18));
      head.appendChild(ic);
      head.appendChild(UI.node("h3", "tv-dtitle", item.name));
      var close = UI.node("button", "tv-dclose");
      close.type = "button";
      close.setAttribute("aria-label", "닫기");
      close.appendChild(icon("x", 16));
      close.addEventListener("click", closeDetail);
      head.appendChild(close);
      panel.appendChild(head);
      var dl = UI.node("dl", "tv-dl");
      function row(k, v) {
        if (v === undefined || v === null || v === "") return null;
        dl.appendChild(UI.node("dt", "", k));
        var dd = UI.node("dd", "");
        if (typeof v === "string") dd.textContent = v; else dd.appendChild(v);
        dl.appendChild(dd);
        return dd;
      }
      row("설명", item.desc || "");
      row("종류", (item.type === "skill" ? "스킬" : "도구") + " · " + item.group);
      row("출처", item.origin);
      var stateBox = UI.node("span", "tv-dstate");
      stateBox.appendChild(renderPill(item.state));
      if (item.reason) stateBox.appendChild(UI.node("span", "tv-dreason", item.reason));
      row("상태", stateBox);
      if (item.risk) {
        var rbox = UI.node("span", "tv-dstate");
        rbox.appendChild(renderRisk(item.risk));
        if (item.risk.raw && item.risk.raw !== item.risk.text) rbox.appendChild(UI.node("span", "tv-dreason", item.risk.raw));
        row("위험", rbox);
      }
      row("접근", item.access);
      row("버전", item.version);
      panel.appendChild(dl);
      detailBox.appendChild(scrim);
      detailBox.appendChild(panel);
      refs.close = close;
    }

    function openDetail(id, from) {
      if (st.open === id) { closeDetail(); return; }
      st.open = id;
      detailReturn = id;
      renderAll();
      if (refs.close && refs.close.focus) refs.close.focus();
    }

    function closeDetail() {
      if (!st.open) return;
      var back = st.open;
      st.open = "";
      focusAfter = { kind: "item", key: back };
      renderAll();
    }

    function refocus() {
      var f = focusAfter; focusAfter = null;
      if (!f) return;
      var target = f.kind === "group" ? refs.headers[f.key] : refs.items[f.key];
      if (target && target.focus) target.focus();
    }

    function renderAll() {
      var rows = visible();
      renderGroups(rows);
      renderDetail();
      refocus();
    }

    function update() {
      // 종류 단추와 개수(검색과 상태에 상관없는 전체 개수)
      var totals = { all: all.length, tool: 0, skill: 0 };
      all.forEach(function (it) { totals[it.type] += 1; });
      KINDS.forEach(function (k) {
        var r = kindBtns[k[0]];
        r.count.textContent = String(totals[k[0]]);
        r.btn.className = "tv-kind" + (st.kind === k[0] ? " on" : "");
        r.btn.setAttribute("aria-pressed", String(st.kind === k[0]));
      });
      // 상태 알약과 개수(지금 종류와 검색에 맞는 항목 기준)
      var base = all.filter(function (it) { return inKind(it) && matches(it, st.q); });
      STATES.forEach(function (s) {
        var n = base.filter(function (it) { return it.state === s[0]; }).length;
        var r = chipBtns[s[0]];
        r.count.textContent = String(n);
        r.btn.className = "tv-chip tv-st-" + s[0] + (st.status === s[0] ? " on" : "");
        r.btn.setAttribute("aria-pressed", String(st.status === s[0]));
      });
      var shown = visible().length;
      resultText.textContent = shown + "개 표시 중";
      reset.hidden = !(st.q || st.status || st.kind !== "all");
      clear.hidden = !st.q;
      if (st.open && !all.some(function (it) { return it.id === st.open && inKind(it) && matches(it, st.q) && (!st.status || it.state === st.status); })) st.open = "";
      renderAll();
    }

    input.addEventListener("input", function () { st.q = String(input.value || "").replace(/^\s+|\s+$/g, ""); update(); });
    clear.addEventListener("click", function () {
      input.value = ""; st.q = ""; update();
      if (input.focus) input.focus();
    });
    reset.addEventListener("click", function () {
      input.value = ""; st.q = ""; st.status = ""; st.kind = "all"; update();
    });
    // 자세히 보기가 열려 있으면 Esc는 그것만 닫는다(패널 전체를 닫는 Esc로 넘기지 않는다)
    root.addEventListener("keydown", function (e) {
      if (e && e.key === "Escape" && st.open) {
        if (e.stopPropagation) e.stopPropagation();
        closeDetail();
      }
    });

    update();
    return { state: st, items: all };
  }

  // data: /api/connected-tools 응답. 아직이면 null, 실패면 { error }
  function render(box, data) {
    box.textContent = "";
    if (data === null || data === undefined) { box.appendChild(UI.node("p", "hint", "불러오는 중…")); return null; }
    if (data.error) { box.appendChild(UI.node("p", "hint", "목록을 불러오지 못했습니다: " + data.error)); return null; }
    return mount(box, data);
  }

  window.OhbubaTools = { render: render, collect: collect, GROUP_STYLE: GROUP_STYLE, SEARCH_HINT: SEARCH_HINT };
})();
