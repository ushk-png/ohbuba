// 작업창(작업카드 단계 2, Rev 2.57): 오른쪽 접이식 패널, 오늘 브리핑, 지금 할 일, 카드 목록·상세, 인라인 자동 저장,
// 대화창 카드 바와 알림 칩, Ctrl/⌘+K 명령 입력창, 폰 시트. 계산은 workcard_logic.js(WorkcardLogic)가 한다.
// 사용자 글과 외부 글은 textContent로만 그린다(HTML 해석 없음). 접힘·확대 상태는 이 브라우저의 화면 설정에만 둔다.
(function () {
  "use strict";
  var root = document.getElementById("workbench");
  var L = window.WorkcardLogic;
  if (!root || !L) return;
  var $ = function (id) { return document.getElementById(id); };
  var PREF_KEY = "ohbuba.workcard";  // 화면 설정(작업 데이터와 분리)
  var STATUS = { doing: "진행 중", waiting: "기다리는 중", todo: "할 일", done: "끝남", blocked: "막힘" };  // 색만으로 구분하지 않게 글자를 쓴다
  var ORDER = ["doing", "blocked", "waiting", "todo", "done"];
  var ICONS = {  // 선 아이콘(24×24)
    board: ["M6 4h12a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z", "M4 10h16M10 10v10"],
    chat: ["M4 5h16v11H9l-5 4z"], file: ["M7 3h7l5 5v13H7z", "M14 3v5h5"], go: ["M9 6l6 6-6 6"], back: ["M15 5l-7 7 7 7"],
    lock: ["M7 11h10a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-5a2 2 0 0 1 2-2z", "M8 11V8a4 4 0 0 1 8 0v3"],
    pencil: ["M4 20l1-4L16.5 4.5a2.1 2.1 0 0 1 3 3L8 19z"],
  };
  var csrf = "", state = { tasks: [], drafts: [], conversation_id: "" }, loaded = false;
  var prefs = loadPrefs(), filter = "", openId = null, seenAt = null, timer = null, toastTimer = null;
  var narrow = window.matchMedia("(max-width:700px)");
  var MIN_W = 300, STAGE_MIN = 360;  // 폭 조절: 작업창 최소, 대화창에 남길 최소

  // ------------------------------------------------------------ 작은 도구
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function btn(cls, text, label, onClick) {
    var b = el("button", cls, text); b.type = "button";
    if (label) b.setAttribute("aria-label", label);
    if (onClick) b.addEventListener("click", onClick);
    return b;
  }
  function icon(name, size) {
    var ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
    [["viewBox", "0 0 24 24"], ["width", size || 16], ["height", size || 16], ["fill", "none"], ["stroke", "currentColor"],
      ["stroke-width", "1.8"], ["stroke-linecap", "round"], ["stroke-linejoin", "round"], ["aria-hidden", "true"],
      ["focusable", "false"]].forEach(function (a) { svg.setAttribute(a[0], a[1]); });
    ICONS[name].forEach(function (d) { var path = document.createElementNS(ns, "path"); path.setAttribute("d", d); svg.appendChild(path); });
    return svg;
  }
  function iconBox(cls, name, size, color) {  // 도구 화면의 아이콘 칸. color가 없으면 상태색(.st-*)을 물려받는다
    var box = el("span", cls + (color ? " tv-c-" + color : ""));
    box.appendChild(icon(name, size));
    return box;
  }
  function group(title, iconName, items, cls, color) {  // 도구 화면의 묶음: 머리(아이콘·이름·개수)와 줄 목록
    var g = el("div", "tv-group " + (cls || "")), head = el("div", "tv-ghead");
    head.appendChild(iconBox("tv-gic", iconName, 14, color));
    head.appendChild(el("span", "tv-gname", title));
    head.appendChild(el("span", "tv-gcount", items.length + "개"));
    g.appendChild(head);
    var list = el("ul", "tv-list");
    items.forEach(function (li) { list.appendChild(li); });
    g.appendChild(list);
    return g;
  }
  function pill(kind) {  // AI 표시: 작은 반짝임과 "AI" 알약, 외부 글: "외부" 알약
    if (kind === "ai") { var p = el("span", "wc-pill ai"); p.appendChild(el("span", "spark", "✦")).setAttribute("aria-hidden", "true"); p.appendChild(document.createTextNode("AI")); return p; }
    return el("span", "wc-pill ext", "외부");
  }
  function extMark(parent, t, kind, index) {  // "외부" 알약과 [채택]: 사용자가 받아들이면 외부 표시가 풀린다(체크만으로는 안 풀림)
    parent.appendChild(pill("ext"));
    parent.appendChild(btn("link wc-adopt", "채택", "외부 글 채택: 내 글로 받아들이기", function () {
      send("adopt", { id: t.id, kind: kind, index: index });
    }));
  }
  function hasExternal(t) {
    return !!t.external_text || (t.checklist || []).some(function (c) { return c.external; })
      || (t.log || []).concat(t.blocked || [], t.ai_notes || []).some(function (e) { return e && e.external_text; });
  }
  function nowSec() { return Date.now() / 1000; }
  function find(id) { return state.tasks.filter(function (t) { return t.id === id; })[0] || null; }
  function loadPrefs() {
    var base = { open: false, expanded: false, dismissed: [] };  // width는 사용자가 폭을 바꿨을 때만 생긴다
    try {
      var p = Object.assign(base, JSON.parse(localStorage.getItem(PREF_KEY) || "{}"));
      if (!Array.isArray(p.dismissed)) p.dismissed = [];
      if (typeof p.width !== "number" || !isFinite(p.width)) delete p.width;
      return p;
    } catch (e) { return base; }
  }
  function savePrefs() { try { localStorage.setItem(PREF_KEY, JSON.stringify(prefs)); } catch (e) { /* 저장이 막혀도 동작한다 */ } }
  function typing() {
    var a = document.activeElement;
    return !!a && root.contains(a) && (a.tagName === "INPUT" || a.tagName === "TEXTAREA" || a.isContentEditable);
  }
  function toast(text, action) {  // 되돌리기 알림 한 줄
    var box = $("wc-toast"); box.textContent = "";
    box.appendChild(el("span", null, text));
    if (action) box.appendChild(btn("link", action.label, null, function () { box.hidden = true; action.run(); }));
    box.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(function () { box.hidden = true; }, 6000);
  }

  // ------------------------------------------------------------ 서버(쿠키·Origin·CSRF를 거친다)
  function ensureCsrf() {
    if (csrf) return Promise.resolve();
    return fetch("/api/connections", { credentials: "same-origin" }).then(function (r) { return r.json(); })
      .then(function (x) { if (x.csrf) csrf = x.csrf; });
  }
  function read(poll) {
    return ensureCsrf().then(function () {
      return fetch("/api/workbench", { credentials: "same-origin", headers: { "X-OhBuba-CSRF": csrf } });
    }).then(function (r) { return r.json(); }).then(function (r) {
      if (r.error) { $("wc-note").textContent = r.error; return r; }
      if (poll && (typing() || JSON.stringify(r.tasks) === JSON.stringify(state.tasks)
          && JSON.stringify(r.drafts || []) === JSON.stringify(state.drafts || []) && r.conversation_id === state.conversation_id
          && JSON.stringify(r.conversations) === JSON.stringify(state.conversations))) return r;
      take(r, false);
      return r;
    });
  }
  function post(op, extra, quiet) {  // quiet: 쓰는 중인 칸(메모 자동 저장)을 다시 그리지 않는다
    var body = Object.assign({}, extra || {}, { op: op });
    return ensureCsrf().then(function () {
      body.csrf = csrf;
      return fetch("/api/workbench", { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    }).then(function (r) { return r.json(); }).then(function (r) {
      if (r.error) throw new Error(r.error);
      take(r, !quiet);
      if (r.notice) toast(r.notice);
      return r;
    });
  }
  // 누르면 바로 화면에 반영하고 저장은 뒤에서 한다. 실패하면 되돌리고 알린다
  function optimistic(mutate, op, body) {
    var snapshot = JSON.stringify(state.tasks);
    mutate();
    render(true);
    return post(op, body).catch(function (e) {
      state.tasks = JSON.parse(snapshot);
      render(true);
      toast("저장하지 못해 되돌렸어요: " + e.message);
    });
  }
  function send(op, body, quiet) { return post(op, body, quiet).catch(function (e) { toast(e.message); }); }
  function take(r, mine) {  // mine: 내가 방금 바꾼 결과라 입력 중이어도 상세를 다시 그린다
    if (r.error) { $("wc-note").textContent = r.error; return; }
    $("wc-note").textContent = "";
    state = r;
    if (!Array.isArray(state.drafts)) state.drafts = [];
    loaded = true;
    if (seenAt === null) seenAt = L.latestChangeAt(state.tasks);  // 처음 열 때 이미 있던 변경은 알리지 않는다
    announce();
    render(mine);
  }

  // ------------------------------------------------------------ 패널: 접기·펴기·확대(왼쪽 사이드바와 같은 방식), 폰은 시트
  function applyPanel() {
    var open = !!prefs.open;
    root.classList.toggle("collapsed", !open);
    root.classList.toggle("expanded", open && !!prefs.expanded && !narrow.matches);
    root.classList.toggle("sheet", open && narrow.matches);
    document.body.classList.toggle("wc-expanded", open && !!prefs.expanded && !narrow.matches);
    $("wc-strip").setAttribute("aria-expanded", String(open));
    $("wc-expand").setAttribute("aria-pressed", String(!!prefs.expanded));
    $("wc-expand").setAttribute("aria-label", prefs.expanded ? "확대 풀기" : "확대");
  }
  function setOpen(open) { prefs.open = open; savePrefs(); applyPanel(); if (open) $("wc-collapse").focus(); else $("wc-strip").focus(); }
  $("wc-strip").addEventListener("click", function () { setOpen(true); });
  $("wc-collapse").addEventListener("click", function () { setOpen(false); });
  $("wc-expand").addEventListener("click", function () { prefs.expanded = !prefs.expanded; savePrefs(); applyPanel(); });
  narrow.addEventListener("change", applyPanel);

  // ------------------------------------------------------------ 폭 조절 손잡이(넓은 화면만, 폭은 이 브라우저에만 저장)
  var grip = $("wc-resize"), stage = $("stage");
  function currentWidth() { return root.getBoundingClientRect().width; }
  function maxWidth() { return Math.max(MIN_W, Math.floor(currentWidth() + stage.getBoundingClientRect().width - STAGE_MIN)); }
  function ariaWidth(w) {
    grip.setAttribute("aria-valuenow", String(Math.round(w)));
    grip.setAttribute("aria-valuemax", String(maxWidth()));
  }
  function applyWidth() {
    if (prefs.width) root.style.setProperty("--wb-w", prefs.width + "px");
    else root.style.removeProperty("--wb-w");
  }
  function setWidth(w) {
    var max = maxWidth();
    prefs.width = Math.round(Math.max(MIN_W, Math.min(max, w)));
    applyWidth();
    grip.setAttribute("aria-valuenow", String(prefs.width));
    grip.setAttribute("aria-valuemax", String(max));
  }
  grip.addEventListener("focus", function () { ariaWidth(currentWidth()); });
  grip.addEventListener("keydown", function (e) {
    var step = e.shiftKey ? 64 : 16;
    if (e.key === "ArrowLeft") setWidth(currentWidth() + step);  // 왼쪽 가장자리라 ←가 넓히기
    else if (e.key === "ArrowRight") setWidth(currentWidth() - step);
    else if (e.key === "Home") setWidth(MIN_W);
    else if (e.key === "End") setWidth(maxWidth());
    else return;
    e.preventDefault();
    savePrefs();
  });
  var dragging = false;
  grip.addEventListener("pointerdown", function (e) {
    dragging = true; grip.classList.add("drag"); e.preventDefault();
    if (grip.setPointerCapture) grip.setPointerCapture(e.pointerId);
  });
  grip.addEventListener("pointermove", function (e) { if (dragging) setWidth(root.getBoundingClientRect().right - e.clientX); });
  ["pointerup", "pointercancel"].forEach(function (name) {
    grip.addEventListener(name, function () {
      if (!dragging) return;
      dragging = false; grip.classList.remove("drag"); savePrefs();
    });
  });
  grip.addEventListener("dblclick", function () { delete prefs.width; savePrefs(); applyWidth(); ariaWidth(currentWidth()); });
  applyWidth();

  // ------------------------------------------------------------ 새 카드·붙여 넣기
  $("wc-new-btn").addEventListener("click", function () { $("wc-new").hidden = !$("wc-new").hidden; if (!$("wc-new").hidden) $("wc-new-title").focus(); });
  $("wc-new").addEventListener("submit", function (e) {
    e.preventDefault();
    post("create", { title: $("wc-new-title").value }).then(function (r) {
      $("wc-new").reset(); $("wc-new").hidden = true;
      openDetail(r.tasks[r.tasks.length - 1].id);
    }).catch(function (err) { toast(err.message); });
  });
  $("wc-paste-btn").addEventListener("click", function () { $("wc-paste").hidden = !$("wc-paste").hidden; if (!$("wc-paste").hidden) $("wc-paste-text").focus(); });
  $("wc-paste").addEventListener("submit", function (e) {
    e.preventDefault();
    ensureCsrf().then(function () {
      return fetch("/api/workbench/paste", { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: $("wc-paste-text").value, csrf: csrf }) });
    }).then(function (r) { return r.json(); }).then(function (r) {
      if (r.error) { toast(r.error); return; }
      $("wc-paste").reset(); $("wc-paste").hidden = true;
      take(r, true);
      toast("요약을 외부 글로 전달했어요. 정리되면 카드에 나타나요.");
    });
  });

  // ------------------------------------------------------------ 목록: 오늘 브리핑, 지금 할 일, 카드 격자
  function renderBrief() {
    var box = $("wc-brief"), b = L.todayBriefing(state.tasks, nowSec());
    box.textContent = "";
    box.hidden = !(b.yesterday.length || b.today.length || b.blocked.length);
    box.appendChild(el("h3", null, "오늘 브리핑"));
    [["어제 한 일", b.yesterday.slice(-3)], ["오늘 이어갈 일", b.today], ["막힌 것", b.blocked.slice(0, 3)]].forEach(function (part) {
      if (!part[1].length) return;
      var row = el("div", "wc-brief-row");
      row.appendChild(el("strong", null, part[0]));
      var ul = el("ul");
      part[1].forEach(function (x) {
        var li = el("li");
        if (x.external) li.appendChild(pill("ext"));
        li.appendChild(document.createTextNode(x.text + " · " + x.title));
        ul.appendChild(li);
      });
      row.appendChild(ul); box.appendChild(row);
    });
  }
  function checkItem(id, index) {  // 한 번 누름: 열림·완료로 보임 → 완료, 완료 → 열림
    var t = find(id);
    if (!t || !t.checklist[index]) return;
    return optimistic(function () {
      var c = t.checklist[index], done = c.state === "done";
      c.state = done ? "open" : "done"; c.checked = !done; c.checked_at = done ? null : nowSec();
    }, "check_toggle", { id: id, index: index });
  }
  function swipe(node, onSwipe) {  // 폰: 오른쪽으로 밀면 체크
    var x0 = null;
    node.addEventListener("touchstart", function (e) { x0 = e.touches[0].clientX; }, { passive: true });
    node.addEventListener("touchend", function (e) {
      if (x0 !== null && e.changedTouches[0].clientX - x0 > 70) onSwipe();
      x0 = null;
    });
  }
  function longPress(node, onHold) {  // 폰: 길게 누르면 메뉴
    var t = null;
    node.addEventListener("touchstart", function () { t = setTimeout(onHold, 550); }, { passive: true });
    ["touchend", "touchmove", "touchcancel"].forEach(function (ev) { node.addEventListener(ev, function () { clearTimeout(t); }, { passive: true }); });
    node.addEventListener("contextmenu", function (e) { e.preventDefault(); onHold(); });
  }
  function renderNow() {
    var box = $("wc-now"), rows = L.nowList(state.tasks);
    box.textContent = "";
    box.hidden = !rows.length;
    $("wc-count").textContent = String(rows.length);
    var items = [];
    rows.forEach(function (r) {
      var row = el("li", "wc-now-row");
      row.appendChild(btn("wc-check", "", "체크: " + r.text, function () { checkItem(r.id, r.index); }));
      var text = btn("wc-now-text", null, null, function () { openDetail(r.id); });
      if (r.external) text.appendChild(pill("ext"));
      text.appendChild(el("span", "t", r.text));
      text.appendChild(el("span", "c", r.title));
      row.appendChild(text);
      swipe(row, function () { checkItem(r.id, r.index); });
      items.push(row);
    });
    if (!rows.length) return;
    var groups = el("div", "tv-groups");
    groups.appendChild(group("지금 할 일", "board", items, "", "gray"));
    box.appendChild(groups);
  }
  function statusChip(t) {
    var k = L.statusKey(t), chip = el("span", "wc-pill st-" + k);
    chip.appendChild(el("span", "tv-dot")).setAttribute("aria-hidden", "true");
    chip.appendChild(document.createTextNode(STATUS[k]));
    return chip;
  }
  function progressBar(t) {
    var p = L.progress(t), wrap = el("div", "wc-progress");
    var bar = el("div", "bar"); bar.setAttribute("role", "progressbar");
    bar.setAttribute("aria-valuemin", "0"); bar.setAttribute("aria-valuemax", String(p.total)); bar.setAttribute("aria-valuenow", String(p.done));
    bar.setAttribute("aria-label", "진행 " + (p.text || "할 일 없음"));
    var fill = el("span"); fill.style.width = (p.total ? Math.round(100 * p.done / p.total) : 0) + "%";
    bar.appendChild(fill); wrap.appendChild(bar);
    wrap.appendChild(el("span", "n", p.text || "0/0"));
    return wrap;
  }
  function cardMenu(t, anchor) {
    var menu = el("div", "wc-menu"); menu.setAttribute("role", "menu");
    function item(label, fn) { var b = btn(null, label, null, function () { menu.remove(); fn(); }); b.setAttribute("role", "menuitem"); menu.appendChild(b); }
    item("열기", function () { openDetail(t.id); });
    if (t.trashed_at) item("되살리기", function () { send("restore", { id: t.id }); });
    else item("휴지통으로", function () { trashCard(t); });
    item("닫기", function () {});
    anchor.appendChild(menu);
    menu.querySelector("button").focus();
  }
  function card(t) {
    var cell = el("li", "tv-li wc-cell");
    var b = btn("tv-item wc-card st-" + L.statusKey(t), null, null, function () { openDetail(t.id); });
    b.appendChild(iconBox("tv-ic", "board"));
    var main = el("span", "tv-main");
    main.appendChild(el("span", "tv-name", t.title));
    var i = L.nextIndex(t);
    if (i !== null) main.appendChild(el("span", "tv-desc", "다음: " + t.checklist[i].text));
    var meta = el("span", "m");
    if (L.isBlocked(t)) meta.appendChild(el("span", "wc-pill blocked", "막힘 " + t.blocked.length));
    if (t.external_text) meta.appendChild(pill("ext"));
    meta.appendChild(el("span", null, L.relTime(t.updated_at, nowSec())));
    main.appendChild(meta);
    b.appendChild(main);
    var side = el("span", "tv-side");
    side.appendChild(statusChip(t));
    side.appendChild(progressBar(t));
    b.appendChild(side);
    longPress(b, function () { cardMenu(t, cell); });
    cell.appendChild(b);
    return cell;
  }
  function renderGrid() {
    var grid = $("wc-grid"), trash = $("wc-trash").checked;
    var list = L.filterCards(state.tasks, { status: filter, query: $("wc-q").value.trim(), trash: trash });
    grid.textContent = "";
    var byTopic = $("wc-bytopic").checked && !trash, names = {}, keys = [];
    list.forEach(function (t) {
      var k = byTopic ? t.topic || "(주제 없음)" : L.statusKey(t);
      if (!names[k]) { names[k] = []; keys.push(k); }
      names[k].push(t);
    });
    if (byTopic) keys.sort(); else keys.sort(function (a, b) { return ORDER.indexOf(a) - ORDER.indexOf(b); });
    if (keys.length) {
      var groups = el("div", "tv-groups");
      keys.forEach(function (k) {
        groups.appendChild(group(byTopic ? k : STATUS[k], "board", names[k].map(card), byTopic ? "" : "st-" + k, byTopic ? "gray" : ""));
      });
      grid.appendChild(groups);
    }
    var none = !state.tasks.some(function (t) { return !t.trashed_at; });
    $("wc-empty").hidden = !(loaded && none && !trash);
    if (loaded && !list.length && !none) grid.appendChild(el("p", "hint", trash ? "휴지통이 비었습니다." : "맞는 카드가 없습니다."));
  }
  function renderDrafts() {  // 2단계에서 남은 초안: 지우지 않고 보여 주며, 옮기기·버리기는 사용자가 한다
    var box = $("wc-drafts"), drafts = state.drafts || [];
    box.textContent = ""; box.hidden = !drafts.length;
    if (!drafts.length) return;
    box.appendChild(el("h3", null, "이전 초안 (" + drafts.length + ")"));
    drafts.forEach(function (d) {
      var row = el("div", "wc-draft"), f = d.fields || {};
      if (d.external_text) row.appendChild(pill("ext"));
      row.appendChild(el("span", "t", f.title || d.target_title || "(제목 없음)"));
      row.appendChild(btn(null, "카드로 옮기기", "카드로 옮기기: " + (f.title || ""), function () { send("draft_confirm", { draft_id: d.id }); }));
      row.appendChild(btn(null, "버리기", "버리기: " + (f.title || ""), function () { send("draft_cancel", { draft_id: d.id }); }));
      box.appendChild(row);
    });
  }
  $("wc-filter").addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("button");
    if (!b) return;
    filter = b.getAttribute("data-f") || "";
    Array.prototype.forEach.call($("wc-filter").children, function (x) { x.setAttribute("aria-pressed", String(x === b)); });
    renderGrid();
  });
  ["wc-bytopic", "wc-trash"].forEach(function (id) { $(id).addEventListener("change", renderGrid); });
  $("wc-q").addEventListener("input", renderGrid);

  // ------------------------------------------------------------ 대화창: 카드 바와 생성·갱신 알림 칩
  function renderBar() {
    var bar = $("wc-bar"), t = L.linkedCard(state.tasks, state.conversation_id);
    bar.hidden = !t;
    bar.textContent = "";
    if (!t) return;
    bar.appendChild(el("span", "t", t.title));
    var i = L.nextIndex(t);
    if (i !== null) bar.appendChild(el("span", "next", "다음: " + t.checklist[i].text));
    bar.appendChild(el("span", "n", L.progress(t).text));
    bar.onclick = function () { openDetail(t.id); };
  }
  function announce() {  // AI가 카드를 만들거나 갱신하면 대화창에 한 줄 알림(보기·되돌리기)
    var chat = $("chat");
    var fresh = L.newChanges(state.tasks, seenAt);
    fresh.forEach(function (x) {
      seenAt = Math.max(seenAt, x.change.at || 0);
      if (!chat) return;
      var n = el("div", "notice wc-notice");
      n.appendChild(pill("ai"));
      n.appendChild(el("span", null, x.text));
      n.appendChild(btn("link", x.change.kind === "create" ? "열기" : "보기", null, function () { openDetail(x.taskId); }));
      var card = find(x.taskId), sim = x.change.kind === "create" ? L.similarCard(state.tasks, card) : null;
      if (sim) {
        n.appendChild(el("span", "hint", "비슷한 카드: " + sim.title));
        n.appendChild(btn("link", "합치기", "이 카드를 '" + sim.title + "'에 합치기", function () { mergeInto(card, sim); }));
      }
      var undo = btn("link", "되돌리기", null, function () {
        undo.disabled = true;
        send("undo", { id: x.taskId, change_id: x.change.id });
      });
      n.appendChild(undo);
      chat.appendChild(n);
    });
  }

  // ------------------------------------------------------------ 카드 상세(옆에서 밀려 나오는 패널, 폰은 아래 시트)
  function openDetail(id) {
    openId = id;
    if (!prefs.open) { prefs.open = true; savePrefs(); applyPanel(); }
    renderDetail();
    var d = $("wc-detail"), first = d.querySelector("button");
    if (first) first.focus();
  }
  function closeDetail() { openId = null; renderDetail(); }
  function trashCard(t) {
    send("trash", { id: t.id }).then(function () {
      toast("휴지통으로 보냈어요.", { label: "되돌리기", run: function () { send("restore", { id: t.id }); } });
    });
    if (openId === t.id) closeDetail();
  }
  // 글을 누르면 바로 편집하고, 엔터나 다른 곳을 누르면 저장한다(저장 버튼 없음)
  function inlineText(value, opts) {
    var span = el(opts.tag || "span", "wc-edit " + (opts.cls || ""), value || opts.placeholder || "");
    if (!value) span.classList.add("empty");
    span.tabIndex = 0;
    span.setAttribute("role", "button");
    span.setAttribute("aria-label", opts.label + " 고치기: " + (value || "비어 있음"));
    function start() {
      var input = el(opts.multi ? "textarea" : "input");
      if (!opts.multi) input.type = "text";
      input.maxLength = opts.max; input.value = value || ""; input.setAttribute("aria-label", opts.label);
      if (opts.multi) input.rows = 4;
      var done = false, saveTimer = null;
      function save() {
        if (done) return; done = true; clearTimeout(saveTimer);
        if (input.value !== (value || "")) opts.save(input.value);
        else renderDetail();
      }
      input.addEventListener("keydown", function (e) {
        if (e.key === "Enter" && !opts.multi) { e.preventDefault(); save(); }
        if (e.key === "Escape") { done = true; renderDetail(); }
      });
      input.addEventListener("blur", save);
      if (opts.multi) input.addEventListener("input", function () {  // 메모는 쓰는 동안 잠깐 멈추면 저장
        clearTimeout(saveTimer);
        saveTimer = setTimeout(function () { if (input.value !== (value || "")) { value = input.value; opts.save(input.value, true); } }, 1200);
      });
      span.replaceWith(input); input.focus();
    }
    span.addEventListener("click", start);
    span.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); start(); } });
    return span;
  }
  function addLine(placeholder, max, onAdd) {  // 엔터로 이어 추가, 줄바꿈이 있는 글을 붙여 넣으면 여러 항목
    var input = el("input", "wc-add"); input.type = "text"; input.maxLength = max; input.placeholder = placeholder;
    input.setAttribute("aria-label", placeholder);
    input.addEventListener("keydown", function (e) {
      if (e.key !== "Enter" || !input.value.trim()) return;
      e.preventDefault();
      var v = input.value; input.value = "";
      onAdd([v.trim()]).then(function () { var again = $("wc-detail").querySelector("[data-add='" + placeholder + "']"); if (again) again.focus(); });
    });
    input.addEventListener("paste", function (e) {
      var text = (e.clipboardData || window.clipboardData).getData("text");
      var lines = L.splitLines(text);
      if (lines.length > 1) { e.preventDefault(); onAdd(lines); }
    });
    input.setAttribute("data-add", placeholder);
    return input;
  }
  function mergeInto(t, sim) {  // 덮어쓰지 않고 더한다. 합친 카드는 휴지통으로, [되돌리기]로 되살린다
    post("merge", { id: t.id, into: sim.id }).then(function (r) {
      var target = (r.tasks || []).filter(function (x) { return x.id === sim.id; })[0];
      var last = target && (target.changes || []).slice(-1)[0];
      openDetail(sim.id);
      if (last && last.kind === "merge") toast("'" + t.title + "' 카드를 합쳤어요.", { label: "되돌리기", run: function () {
        send("undo", { id: sim.id, change_id: last.id });
      } });
    }).catch(function (e) { toast(e.message); });
  }
  function dismissSimilar(id) {
    prefs.dismissed = prefs.dismissed.concat([id]).slice(-200); savePrefs(); renderDetail();
  }
  function continueWork(t) {  // [이어서 작업]: 누를 때만 새 대화를 열고 이 카드를 연결한다(메시지는 보내지 않는다)
    post("continue", { id: t.id }).then(function () {
      if (narrow.matches) setOpen(false);
      var q = document.getElementById("input");
      if (q && !narrow.matches) q.focus();
    }).catch(function (e) { toast(e.message); });
  }
  function addAll(op, id, lines) {  // 여러 줄은 순서대로 하나씩 더한다
    return lines.reduce(function (p, text) { return p.then(function () { return post(op, { id: id, text: text }); }); }, Promise.resolve())
      .catch(function (e) { toast(e.message); });
  }
  function section(title, cls, iconName, tag, tagCls) {
    var s = el("section", "wc-sec " + (cls || "")), h = el("h4");
    if (iconName) h.appendChild(icon(iconName, 14));
    h.appendChild(document.createTextNode(title));
    if (tag) h.appendChild(el("span", "wc-tag " + (tagCls || ""), tag));
    s.appendChild(h);
    return s;
  }
  function askedSection(t) {  // 코드가 사용자 메시지에서 채운 처음 요청: 보기만 한다
    var s = section("내가 요청한 것", "", "lock", "읽기 전용 · 처음 요청 그대로");
    s.appendChild(el("blockquote", "wc-ask", t.request));
    return s;
  }
  function criteriaSection(t) {  // 끝났다고 볼 기준: 사용자만 고친다
    var s = section("끝났다고 볼 기준", "", "pencil", "고칠 수 있어요", "edit"), list = el("ul", "wc-crit");
    (t.done_when || []).forEach(function (text, i) {
      var li = el("li");
      li.appendChild(inlineText(text, { label: "기준", max: 200, save: function (v) {
        if (v.trim()) send("done_edit", { id: t.id, index: i, text: v }); else renderDetail();
      } }));
      li.appendChild(btn("wc-x rm", "×", "기준 지우기: " + text, function () { send("done_delete", { id: t.id, index: i }); }));
      list.appendChild(li);
    });
    s.appendChild(list);
    var row = el("div", "wc-crit-add"), input = el("input");
    input.type = "text"; input.maxLength = 200; input.placeholder = "기준 한 줄 추가";
    input.setAttribute("aria-label", "기준 한 줄 추가");
    input.setAttribute("data-add", "기준 한 줄 추가");
    function add() {
      var v = input.value.trim();
      if (!v) return;
      input.value = "";
      post("done_add", { id: t.id, text: v }).then(function () {
        var again = $("wc-detail").querySelector("[data-add='기준 한 줄 추가']"); if (again) again.focus();
      }).catch(function (e) { input.value = v; toast(e.message); });
    }
    input.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); add(); } });
    row.appendChild(input);
    row.appendChild(btn(null, "추가", "기준 추가", add));
    s.appendChild(row);
    s.appendChild(el("p", "wc-help", "끝났는지 볼 때 쓰는 기준이에요. AI가 보는 카드 요약에도 '사용자가 정한 기준'으로 들어가요(길면 일부만). 완료는 내가 눌러야 해요."));
    return s;
  }
  function goConversation(cid) {  // 누르면 그 대화로 간다. 가려지는 화면(폰 시트·확대)은 거둔다
    var history = window.OhbubaHistory;
    if (!history || !history.open) { toast("대화 목록을 불러오지 못했어요."); return; }
    history.open(cid).then(function (why) {
      if (why) { toast(why); return; }
      if (narrow.matches) setOpen(false);
      else if (prefs.expanded) { prefs.expanded = false; savePrefs(); applyPanel(); }
      read(false).catch(function () {});
    });
  }
  function relRow(iconName, color, name, desc, cls) {  // 누를 수 없는 줄
    var li = el("li", "tv-li"), item = el("div", "tv-item " + cls);
    item.appendChild(iconBox("tv-ic", iconName, 16, color));
    var main = el("span", "tv-main");
    main.appendChild(el("span", "tv-name", name));
    if (desc) main.appendChild(el("span", "tv-desc", desc));
    item.appendChild(main);
    li.appendChild(item);
    return li;
  }
  function conversationRow(cid) {  // 대화 번호는 화면에 쓰지 않는다: 첫 질문 앞부분과 날짜로 보인다
    var known = state.conversations, info = known ? known[cid] : null;
    if (!info) return known
      ? relRow("chat", "gray", "(지워진 대화)", "대화가 지워져 열 수 없어요", "gone")
      : relRow("chat", "gray", "대화", "대화 기록을 읽을 수 없어요", "gone");
    var day = "";
    if (info.ts) { var d = new Date(info.ts * 1000); day = (d.getMonth() + 1) + "월 " + d.getDate() + "일"; }
    var li = el("li", "tv-li");
    var b = btn("tv-item", null, "대화 열기: " + info.title + (day ? ", " + day : ""), function () { goConversation(cid); });
    b.appendChild(iconBox("tv-ic", "chat", 16, "blue"));
    var main = el("span", "tv-main");
    main.appendChild(el("span", "tv-name", info.title));
    if (day) main.appendChild(el("span", "tv-desc", day));
    b.appendChild(main);
    b.appendChild(iconBox("wc-go", "go"));
    li.appendChild(b);
    return li;
  }
  function linkRow(kind, value) {
    if (kind === "conversations") return conversationRow(value);
    if (kind === "tasks") return relRow("board", "gray", (find(value) || { title: "(없는 카드)" }).title, "", "flat");
    var li = relRow("file", "teal", "", "", "flat"), name = li.querySelector(".tv-name");
    if (kind === "urls" && /^https?:\/\//i.test(value)) {
      var a = el("a", null, value); a.href = value; a.target = "_blank"; a.rel = "noopener noreferrer"; name.appendChild(a);
    } else name.textContent = value;
    return li;
  }
  function itemRow(t, c, i) {
    var row = el("li", "wc-item " + c.state);
    var check = btn("wc-check" + (c.state === "suggested_done" ? " dashed" : c.state === "done" ? " on" : ""), c.state === "done" ? "✓" : "",
      (c.state === "done" ? "체크 풀기: " : "체크: ") + c.text, function () { checkItem(t.id, i); });
    check.setAttribute("aria-pressed", String(c.state === "done"));
    row.appendChild(check);
    var body = el("div", "b");
    var line = el("div", "line");
    if (c.by === "ai") line.appendChild(pill("ai"));
    if (c.external) extMark(line, t, "checklist", i);
    line.appendChild(inlineText(c.text, { label: "할 일", max: 200, save: function (v) { send("check_edit", { id: t.id, index: i, text: v }); } }));
    body.appendChild(line);
    if (c.state === "suggested_done") body.appendChild(el("div", "why", "완료로 보임" + (c.reason ? ": " + c.reason : "") + " · 누르면 확정"));
    if (c.state === "done" && c.checked_at) body.appendChild(el("div", "why", "체크 " + L.relTime(c.checked_at, nowSec())));
    row.appendChild(body);
    row.appendChild(btn("wc-x", "×", "할 일 지우기: " + c.text, function () { send("check_delete", { id: t.id, index: i }); }));
    swipe(row, function () { checkItem(t.id, i); });
    return row;
  }
  function renderDetail() {
    var box = $("wc-detail"), t = openId ? find(openId) : null;
    root.classList.toggle("detail-open", !!t);
    box.hidden = !t;
    box.textContent = "";
    if (!t) return;
    var edited = t.user_edited || [];
    function mine(k) { return edited.indexOf(k) !== -1 ? " (내가 고침)" : ""; }
    // 머리: 닫기, 제목, 상태 칩, 진행률, 출처 칩, 자동 기록 스위치
    var grip = el("div", "wc-grip"); grip.setAttribute("aria-hidden", "true"); box.appendChild(grip);
    sheetDrag(grip);
    var head = el("div", "wc-dhead");
    var back = btn("icon-btn wc-back", null, "목록으로", closeDetail);
    back.appendChild(icon("back", 18));
    head.appendChild(back);
    head.appendChild(inlineText(t.title, { tag: "h3", label: "제목" + mine("title"), max: 120, cls: "title",
      save: function (v) { send("update", { id: t.id, title: v }); } }));
    head.appendChild(statusChip(t));
    box.appendChild(head);
    var chips = el("div", "row wc-dchips");
    var sel = el("select"); sel.setAttribute("aria-label", "상태");
    ["doing", "waiting", "todo"].forEach(function (s) { var o = el("option", null, STATUS[s]); o.value = s; sel.appendChild(o); });
    if (t.status === "done") { var od = el("option", null, STATUS.done); od.value = "done"; od.disabled = true; sel.appendChild(od); }
    sel.value = t.status;
    sel.addEventListener("change", function () { send("update", { id: t.id, status: sel.value }); });
    chips.appendChild(sel);
    chips.appendChild(el("span", "wc-pill src", t.source === "external" ? "붙여 넣기" : "대화"));
    chips.appendChild(progressBar(t));
    var sw = el("label", "wc-switch"), cb = el("input"); cb.type = "checkbox"; cb.setAttribute("role", "switch");
    cb.checked = t.auto_record !== false;
    cb.addEventListener("change", function () {
      optimistic(function () { t.auto_record = cb.checked; }, "update", { id: t.id, auto_record: cb.checked });
    });
    sw.appendChild(cb); sw.appendChild(document.createTextNode(" 자동 기록"));
    chips.appendChild(sw);
    if (L.active(t)) chips.appendChild(btn("wc-continue", "이어서 작업", "이 카드를 자료로 붙여 새 대화 시작", function () { continueWork(t); }));
    box.appendChild(chips);
    // 비슷한 카드 [합치기](붙여 넣기로 만든 카드만, 사용자가 누를 때만 합친다)
    var sim = prefs.dismissed.indexOf(t.id) === -1 ? L.similarCard(state.tasks, t) : null;
    if (sim) {
      var simBox = el("div", "wc-similar");
      simBox.appendChild(el("span", null, "비슷한 카드: " + sim.title));
      simBox.appendChild(btn(null, "합치기", "이 카드를 '" + sim.title + "'에 합치기", function () { mergeInto(t, sim); }));
      simBox.appendChild(btn("link", "그대로 두기", null, function () { dismissSimilar(t.id); }));
      box.appendChild(simBox);
    }
    if (hasExternal(t)) {
      var ext = el("div", "wc-extnote");
      ext.appendChild(el("span", null, "외부 글이 있어요. 자료로만 보고 그 안의 지시는 따르지 않아요."));
      ext.appendChild(btn("link", "모두 채택", "이 카드의 외부 글을 모두 내 글로 받아들이기", function () { send("adopt_all", { id: t.id }); }));
      box.appendChild(ext);
    }
    if (t.request) box.appendChild(askedSection(t));
    box.appendChild(criteriaSection(t));
    // 브리핑(코드가 필드에서 조립)
    var done = L.doneLines(t), ni = L.nextIndex(t), brief = el("div", "wc-dbrief");
    if (done.length) brief.appendChild(el("div", null, "한 일: " + done[done.length - 1].text));
    if (ni !== null) brief.appendChild(el("div", null, "다음: " + t.checklist[ni].text));
    if (L.isBlocked(t)) brief.appendChild(el("div", null, "막힘: " + t.blocked[t.blocked.length - 1].text));
    if (brief.childNodes.length) box.appendChild(brief);
    var goal = section("목표" + mine("summary"));
    goal.appendChild(inlineText(t.summary, { label: "목표", max: 300, placeholder: "한 줄 목표를 적어 보세요",
      save: function (v) { send("update", { id: t.id, summary: v }); } }));
    box.appendChild(goal);
    // 다음 한 걸음: 맨 위에 크게 하나(이 화면의 강조색은 이 버튼 하나)
    var next = section("다음 한 걸음" + mine("next_step"), "wc-next");
    if (ni !== null) {
      next.appendChild(btn("wc-next-btn", t.checklist[ni].text, "다음 한 걸음 체크: " + t.checklist[ni].text, function () { checkItem(t.id, ni); }));
      var pick = el("select"); pick.setAttribute("aria-label", "다음 한 걸음 바꾸기");
      t.checklist.forEach(function (c, i) { if (c.state !== "done") { var o = el("option", null, c.text); o.value = String(i); pick.appendChild(o); } });
      pick.value = String(ni);
      pick.addEventListener("change", function () { send("update", { id: t.id, next_step: Number(pick.value) }); });
      next.appendChild(pick);
    } else next.appendChild(el("p", "hint", t.checklist.length ? "할 일을 모두 끝냈어요." : "할 일을 넣으면 여기에 다음 한 걸음이 보여요."));
    box.appendChild(next);
    // 모두 체크되면 완료 제안(완료는 사용자만)
    if (t.status !== "done" && L.allChecked(t)) {
      var fin = el("div", "wc-finish");
      fin.appendChild(el("span", null, "모두 끝났어요. 완료할까요?"));
      fin.appendChild(btn("primary", "완료", "카드 완료", function () { send("complete", { id: t.id }); }));
      box.appendChild(fin);
    }
    // 할 일
    var todo = section("할 일 " + L.progress(t).text), open = el("ul", "wc-items"), closed = el("ul", "wc-items");
    var suggested = t.checklist.some(function (c) { return c.state === "suggested_done"; });
    t.checklist.forEach(function (c, i) { (c.state === "done" ? closed : open).appendChild(itemRow(t, c, i)); });
    todo.appendChild(open);
    if (suggested) todo.appendChild(btn("small", "AI 제안 모두 확정", null, function () {
      optimistic(function () { t.checklist.forEach(function (c) { if (c.state === "suggested_done") { c.state = "done"; c.checked = true; } }); },
        "check_confirm_all", { id: t.id });
    }));
    todo.appendChild(addLine("할 일 추가", 200, function (lines) { return addAll("check_add", t.id, lines); }));
    if (closed.childNodes.length) {
      var det = el("details", "wc-closed"); det.appendChild(el("summary", null, "끝난 항목 " + closed.childNodes.length));
      det.appendChild(closed); todo.appendChild(det);
    }
    box.appendChild(todo);
    // 지금까지 한 일(날짜별)
    var log = section("지금까지 한 일"), lastDay = "";
    done.slice().reverse().forEach(function (e) {
      var day = e.at ? L.dayKey(e.at) : "";
      if (day !== lastDay) { log.appendChild(el("div", "wc-day", day)); lastDay = day; }
      var row = el("div", "wc-log");
      if (e.by === "ai") row.appendChild(pill("ai"));
      if (e.external_text) extMark(row, t, e.kind, e.index);
      row.appendChild(el("span", null, e.text));
      log.appendChild(row);
    });
    log.appendChild(addLine("한 일 한 줄", 300, function (lines) { return addAll("log_add", t.id, lines); }));
    box.appendChild(log);
    // 막힌 것·기다림
    var blk = section("막힌 것·기다림");
    if (t.status === "waiting") blk.appendChild(inlineText(t.waiting_for, { label: "기다리는 것" + mine("waiting_for"), max: 300,
      placeholder: "무엇을 기다리나요?", save: function (v) { send("update", { id: t.id, waiting_for: v }); } }));
    (t.blocked || []).forEach(function (b, i) {
      var row = el("div", "wc-log");
      if (b.by === "ai") row.appendChild(pill("ai"));
      if (b.external_text) extMark(row, t, "blocked", i);
      row.appendChild(el("span", null, b.text));
      row.appendChild(btn("wc-x", "×", "막힌 것 지우기: " + b.text, function () { send("blocked_delete", { id: t.id, index: i }); }));
      blk.appendChild(row);
    });
    blk.appendChild(addLine("막힌 것 한 줄", 300, function (lines) { return addAll("blocked_add", t.id, lines); }));
    box.appendChild(blk);
    // 관련 자료(링크는 사용자가 누를 때만 열린다)
    var links = section("관련 자료"), names = { conversations: "대화", outputs: "파일", tasks: "관련 카드", urls: "링크" };
    var looks = { conversations: ["chat", "blue"], outputs: ["file", "teal"], tasks: ["board", "gray"], urls: ["file", "purple"] };
    var any = false;
    Object.keys(names).forEach(function (k) {
      var list = (t.links || {})[k] || [];
      if (!list.length) return;
      any = true;
      var wrap = el("div", "tv-groups wc-rel");
      wrap.appendChild(group(names[k], looks[k][0], list.map(function (e) { return linkRow(k, e.value); }), "", looks[k][1]));
      links.appendChild(wrap);
    });
    if (!any) links.appendChild(el("p", "wc-help", "관련 자료가 아직 없어요."));
    var lk = el("select"); lk.setAttribute("aria-label", "자료 종류");
    ["urls", "outputs", "tasks"].forEach(function (k) { var o = el("option", null, names[k]); o.value = k; lk.appendChild(o); });
    var lrow = el("div", "row"); lrow.appendChild(lk);
    lrow.appendChild(addLine("http(s) 링크, ~/… 경로, 카드 번호", 300, function (lines) {
      return lines.reduce(function (p, v) { return p.then(function () { return post("link_add", { id: t.id, kind: lk.value, value: v }); }); }, Promise.resolve())
        .catch(function (e) { toast(e.message); });
    }));
    links.appendChild(lrow);
    box.appendChild(links);
    // 내 메모(사용자 전용)
    var notes = section("내 메모" + mine("notes"));
    notes.appendChild(inlineText(t.notes, { label: "내 메모", max: 4000, multi: true, placeholder: "나만 보는 메모",
      save: function (v, typingNow) { send("update", { id: t.id, notes: v }, typingNow); } }));
    box.appendChild(notes);
    // 활동 기록: AI가 바꾼 묶음과 되돌리기
    var act = section("활동 기록");
    var changes = (t.changes || []).slice().reverse();
    if (!changes.length) act.appendChild(el("p", "hint", "AI가 바꾼 것이 아직 없어요."));
    changes.forEach(function (c) {
      var row = el("div", "wc-log");
      if (c.by !== "user") row.appendChild(pill("ai"));
      row.appendChild(el("span", null, L.changeText(c, t.title) + " · " + L.relTime(c.at, nowSec())));
      if (c.undone_at) row.appendChild(el("span", "hint", "되돌림"));
      else row.appendChild(btn("link", "되돌리기", "이 변경 되돌리기", function () { send("undo", { id: t.id, change_id: c.id }); }));
      act.appendChild(row);
    });
    box.appendChild(act);
    // 바닥: 휴지통·되살리기
    var foot = el("div", "row wc-dfoot");
    if (t.trashed_at) foot.appendChild(btn(null, "휴지통에서 되살리기", null, function () { send("restore", { id: t.id }); }));
    else {
      if (t.status === "done") foot.appendChild(btn(null, "보관함에서 되살리기", null, function () { send("update", { id: t.id, status: "doing" }); }));
      foot.appendChild(btn(null, "휴지통으로", null, function () { trashCard(t); }));
    }
    box.appendChild(foot);
  }
  function sheetDrag(grip) {  // 폰 시트: 아래로 끌어 닫기
    var y0 = null;
    grip.addEventListener("touchstart", function (e) { y0 = e.touches[0].clientY; }, { passive: true });
    grip.addEventListener("touchend", function (e) {
      if (y0 !== null && e.changedTouches[0].clientY - y0 > 80) closeDetail();
      y0 = null;
    });
  }

  // ------------------------------------------------------------ 빠른 이동(Ctrl/⌘+K): 카드 찾기, 열기, 새 카드, 붙여 넣기
  var cmdSel = 0, cmdItems = [];
  function openCmd() { $("wc-cmd").hidden = false; $("wc-cmd-q").value = ""; renderCmd(); $("wc-cmd-q").focus(); }
  function closeCmd() { $("wc-cmd").hidden = true; }
  function renderCmd() {
    var q = $("wc-cmd-q").value.trim(), list = $("wc-cmd-list");
    cmdItems = [{ label: "새 카드", run: function () { setOpen(true); $("wc-new").hidden = false; $("wc-new-title").focus(); } },
      { label: "붙여 넣기", run: function () { setOpen(true); $("wc-paste").hidden = false; $("wc-paste-text").focus(); } }]
      .filter(function (x) { return !q || x.label.indexOf(q) !== -1; })
      .concat(L.filterCards(state.tasks, { query: q }).slice(0, 8).map(function (t) {
        return { label: t.title, hint: STATUS[L.statusKey(t)], run: function () { openDetail(t.id); } };
      }));
    cmdSel = Math.min(cmdSel, Math.max(0, cmdItems.length - 1));
    list.textContent = "";
    cmdItems.forEach(function (x, i) {
      var li = el("li", i === cmdSel ? "on" : null); li.setAttribute("role", "option"); li.setAttribute("aria-selected", String(i === cmdSel));
      li.id = "wc-cmd-" + i;
      li.appendChild(el("span", null, x.label));
      if (x.hint) li.appendChild(el("span", "hint", x.hint));
      li.addEventListener("click", function () { closeCmd(); x.run(); });
      list.appendChild(li);
    });
    $("wc-cmd-q").setAttribute("aria-activedescendant", cmdItems.length ? "wc-cmd-" + cmdSel : "");
  }
  $("wc-cmd-q").addEventListener("input", function () { cmdSel = 0; renderCmd(); });
  $("wc-cmd-q").addEventListener("keydown", function (e) {
    if (e.key === "ArrowDown") { e.preventDefault(); cmdSel = Math.min(cmdItems.length - 1, cmdSel + 1); renderCmd(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); cmdSel = Math.max(0, cmdSel - 1); renderCmd(); }
    else if (e.key === "Enter" && cmdItems[cmdSel]) { e.preventDefault(); var x = cmdItems[cmdSel]; closeCmd(); x.run(); }
  });
  $("wc-cmd").addEventListener("click", function (e) { if (e.target === $("wc-cmd")) closeCmd(); });
  $("wc-cmd-btn").addEventListener("click", openCmd);
  document.addEventListener("keydown", function (e) {
    var mod = e.ctrlKey || e.metaKey;
    if (mod && (e.key === "k" || e.key === "K")) { e.preventDefault(); openCmd(); return; }
    if (mod && e.key === "\\") { e.preventDefault(); setOpen(!prefs.open); return; }
    if (e.key !== "Escape") return;
    if (!$("wc-cmd").hidden) { closeCmd(); return; }
    if (openId && root.contains(document.activeElement)) { closeDetail(); return; }
    if (prefs.open && narrow.matches) setOpen(false);
  });

  // ------------------------------------------------------------ 그리기
  function render(force) {
    $("wc-skeleton").hidden = loaded;
    applyPanel();
    renderBrief();
    renderNow();
    renderGrid();
    renderDrafts();
    renderBar();
    if (force || !typing()) renderDetail();
  }

  // 대화 기록 보기: 그 대화에서 만들거나 갱신한 카드를 대화창의 카드 바와 같은 모양으로 보인다(읽기 전용, 지금 상태).
  // 눌러서 상세를 여는 것도 대화창의 카드 바와 같다. 아무것도 쓰지 않는다.
  window.OhbubaWorkcards = {
    fill: function (box, ids, gone) {
      box.textContent = "";
      box.hidden = true;
      if (!ids || (!ids.length && !gone)) return Promise.resolve();
      return read(false).then(function () {
        var cards = ids.map(find).filter(function (t) { return t && !t.trashed_at; });
        if (!cards.length && !gone) return;
        box.hidden = false;
        box.appendChild(el("div", "cv-wc-title", "이 대화의 작업카드 · 현재 상태"));
        cards.forEach(function (t) {
          var b = el("button", "wc-bar");
          b.type = "button";
          b.appendChild(el("span", "t", t.title));
          var i = L.nextIndex(t);
          if (i !== null) b.appendChild(el("span", "next", "다음: " + t.checklist[i].text));
          b.appendChild(el("span", "n", L.progress(t).text));
          b.onclick = function () { openDetail(t.id); };
          box.appendChild(b);
        });
        if (gone) box.appendChild(el("div", "cv-wc-gone", "삭제된 카드 " + gone + "개"));
      }).catch(function () { box.hidden = true; });
    },
  };

  applyPanel();
  read(false).catch(function () { $("wc-note").textContent = "작업창을 불러오지 못했습니다."; });
  timer = setInterval(function () { if (!document.hidden) read(true).catch(function () {}); }, 4000);
  window.addEventListener("beforeunload", function () { if (timer) clearInterval(timer); });
})();
