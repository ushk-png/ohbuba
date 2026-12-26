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
    blocked: ["M12 3 2.5 20h19z", "M12 10v4M12 17.5v.01"], waiting: ["M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0", "M12 7v5l3 2"],
    todo: ["M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0"], done: ["M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0", "M8 12.5l3 3 5-6"],
    doing: ["M3 12a9 9 0 1 0 18 0a9 9 0 1 0-18 0"], check: ["M5 12.5l4.5 4.5L19 7"], down: ["M6 9l6 6 6-6"],
    more: ["M5 12h.01M12 12h.01M19 12h.01"],
  };
  var csrf = "", state = { tasks: [], drafts: [], conversation_id: "" }, loaded = false;
  var prefs = loadPrefs(), filter = "", openId = null, seenAt = null, timer = null, toastTimer = null;
  var briefOpen = false, doneOpen = false, folds = {}, editDone = false, doneFolded = false, logAll = false, linkKind = "conversations";
  var recentChats = null;  // 관련 대화 선택 목록(사이드바 기록과 같은 자료)  // 접고 편 상태(이 화면을 연 동안만)
  var LOG_FIRST = 5;  // 수행한 작업 내역을 처음에 보이는 건수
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
    if (kind === "ai") { var p = el("span", "wc-pill ai"); p.appendChild(document.createTextNode("AI")); return p; }
    return el("span", "wc-pill ext", "외부");
  }
  function extMark(parent, t, kind, index) {  // "외부" 알약과 [채택]: 사용자가 받아들이면 외부 표시가 풀린다(체크만으로는 안 풀림)
    parent.appendChild(pill("ext"));
    parent.appendChild(btn("link wc-adopt", "채택", "외부 글 채택: 내 글로 받아들이기", function () {
      send("adopt", { id: t.id, kind: kind, index: index });
    }));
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

  // ------------------------------------------------------------ 목록: 요약, 접힌 브리핑, 묶음별 카드
  function renderSummary() {
    var box = $("wc-summary"), g = L.groupCards(state.tasks), n = g.attention.length;
    box.textContent = ""; box.hidden = !loaded;
    box.appendChild(el("p", "big", n ? "지금 내가 볼 일이 " + n + "건 있어요" : "지금 내가 볼 일은 없어요"));
    box.appendChild(el("p", "small", "진행 중 " + g.doing.length + " · 나중에 " + g.later.length + " · 끝남 " + g.done.length));
    $("wc-count").textContent = String(n);
  }
  function renderBrief() {
    var box = $("wc-brief"), b = L.todayBriefing(state.tasks, nowSec());
    box.textContent = "";
    box.hidden = !(b.yesterday.length || b.today.length || b.blocked.length);
    var det = el("details"), sum = el("summary");
    det.open = briefOpen;
    det.addEventListener("toggle", function () { briefOpen = det.open; });
    sum.appendChild(el("strong", null, "오늘 브리핑"));
    sum.appendChild(el("span", "hint", "막힌 것 " + b.blocked.length + " · 이어갈 일 " + b.today.length));
    det.appendChild(sum);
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
      row.appendChild(ul); det.appendChild(row);
    });
    box.appendChild(det);
  }
  function checkItem(id, index) {  // 한 번 누름: 열림·완료로 보임 → 완료, 완료 → 열림
    var t = find(id);
    if (!t || !t.checklist[index]) return;
    return optimistic(function () {
      var c = t.checklist[index], done = c.state === "done";
      c.state = done ? "open" : "done"; c.checked = !done; c.checked_at = done ? null : nowSec();
    }, "check_toggle", { id: id, index: index });
  }
  function checkNext(id) {  // 목록의 "다음 한 걸음 끝냄": 같은 check_toggle 경로. 잠깐 되돌리기를 보여 준다
    var t = find(id), i = t ? L.nextIndex(t) : null;
    if (i === null) return;
    checkItem(id, i).then(function () {
      toast("체크했어요: " + t.checklist[i].text, { label: "되돌리기", run: function () { checkItem(id, i); } });
    });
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
    wrap.appendChild(el("span", "n", p.total ? p.text + " 단계" : "할 일 없음"));
    return wrap;
  }
  function ring(t) {  // 진행 고리와 "1/3"
    var p = L.progress(t), ns = "http://www.w3.org/2000/svg", wrap = el("span", "wc-ring"), svg = document.createElementNS(ns, "svg");
    [["viewBox", "0 0 36 36"], ["width", "32"], ["height", "32"], ["role", "img"],
      ["aria-label", p.total ? p.total + "단계 중 " + p.done + "단계" : "진행 중"]].forEach(function (a) { svg.setAttribute(a[0], a[1]); });
    [["bg", null], ["fg", (p.total ? 94.2 * p.done / p.total : 0) + " 94.2"]].forEach(function (c) {
      var circle = document.createElementNS(ns, "circle");
      [["cx", "18"], ["cy", "18"], ["r", "15"], ["fill", "none"], ["stroke-width", "4"], ["class", c[0]], ["transform", "rotate(-90 18 18)"]]
        .forEach(function (a) { circle.setAttribute(a[0], a[1]); });
      if (c[1]) circle.setAttribute("stroke-dasharray", c[1]);
      svg.appendChild(circle);
    });
    wrap.appendChild(svg);
    if (p.total) wrap.appendChild(el("span", "n", p.text));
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
    var key = L.statusKey(t), cell = el("li", "wc-cell"), box = el("div", "wc-card st-" + key);
    var b = btn("wc-open", null, null, function () { openDetail(t.id); });
    b.appendChild(key === "doing" ? ring(t) : iconBox("wc-ic", key, 24));
    var main = el("span", "wc-main");
    main.appendChild(el("span", "wc-name", t.title));
    main.appendChild(el("span", "wc-line", key === "done" ? "끝남 · " + L.relTime(t.done_at || t.updated_at, nowSec()) : L.cardLine(t)));
    var meta = el("span", "wc-meta");
    var ni = L.nextIndex(t);
    if (t.external_text || (key === "doing" && ni !== null && t.checklist[ni].external)
        || (key === "blocked" && t.blocked[t.blocked.length - 1].external_text)) meta.appendChild(pill("ext"));
    meta.appendChild(el("span", null, L.relTime(t.updated_at, nowSec()) + " 갱신"));
    main.appendChild(meta);
    b.appendChild(main);
    box.appendChild(b);
    if (key === "doing" && L.nextIndex(t) !== null) {
      var quick = btn("wc-quick", null, "다음 한 걸음 끝냄", function () { checkNext(t.id); });
      quick.appendChild(icon("check", 18));
      box.appendChild(quick);
      swipe(box, function () { checkNext(t.id); });
    }
    longPress(b, function () { cardMenu(t, cell); });
    cell.appendChild(box);
    return cell;
  }
  function cardList(title, tasks, cls) {
    var sec = el("section", "wc-group " + (cls || "")), ul = el("ul", "wc-cards");
    if (title) sec.appendChild(el("h3", "wc-gname", title + " · " + tasks.length));
    tasks.forEach(function (t) { ul.appendChild(card(t)); });
    sec.appendChild(ul);
    return sec;
  }
  function renderGrid() {
    var grid = $("wc-grid"), trash = $("wc-trash").checked, query = $("wc-q").value.trim();
    var list = L.filterCards(state.tasks, { status: filter, query: query, trash: trash });
    var byTopic = $("wc-bytopic").checked && !trash;
    grid.textContent = "";
    var none = !state.tasks.some(function (t) { return !t.trashed_at; });
    if (byTopic) {
      var names = {}, keys = [];
      list.forEach(function (t) { var k = t.topic || "(주제 없음)"; if (!names[k]) { names[k] = []; keys.push(k); } names[k].push(t); });
      keys.sort().forEach(function (k) { grid.appendChild(cardList(k, names[k])); });
    } else if (trash || filter || query) {
      if (list.length) grid.appendChild(cardList(trash ? "휴지통" : filter ? STATUS[filter] : "찾은 카드", list));
    } else {
      var g = L.groupCards(state.tasks);
      L.GROUPS.forEach(function (x) {
        if (!g[x[0]].length) return;
        if (x[0] !== "done") { grid.appendChild(cardList(x[1], g[x[0]], "g-" + x[0])); return; }
        var det = el("details", "wc-done-group"), sum = el("summary");
        sum.appendChild(icon("check", 18));
        sum.appendChild(el("span", null, x[1] + " · " + g.done.length));
        det.appendChild(sum);
        var filled = false;
        var fill = function () { if (!filled) { filled = true; det.appendChild(cardList("", g.done)); } };  // 펼칠 때만 그린다
        det.open = doneOpen;
        det.addEventListener("toggle", function () { doneOpen = det.open; if (det.open) fill(); });
        if (doneOpen) fill();
        grid.appendChild(det);
      });
    }
    $("wc-empty").hidden = !(loaded && none && !trash);
    if (loaded && !list.length && !none && (trash || filter || query || byTopic))
      grid.appendChild(el("p", "hint", trash ? "휴지통이 비었습니다." : "맞는 카드가 없습니다."));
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
  function panel(btnId, boxId, focusId) {  // 검색·더 보기: 누르면 펴고 다시 누르면 접는다
    $(btnId).addEventListener("click", function () {
      var box = $(boxId); box.hidden = !box.hidden;
      $(btnId).setAttribute("aria-expanded", String(!box.hidden));
      if (!box.hidden && focusId) $(focusId).focus();
    });
  }
  panel("wc-find-btn", "wc-find", "wc-q");
  panel("wc-more-btn", "wc-more");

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
  // 한글처럼 글자를 조합하는 중의 엔터는 입력기 몫이다. 처리하면 마지막 글자가 따로 한 번 더 올라간다.
  // 조합이 끝난 직후에 Enter를 보내는 브라우저는 isComposing이 꺼져 있어, 입력칸마다 조합 시작·끝을 직접 본다
  var IME_AFTER_MS = 100;
  function imeGuard(input) {  // 돌려주는 함수가 참이면 그 엔터는 무시한다
    var on = false, endedAt = -Infinity;
    input.addEventListener("compositionstart", function () { on = true; });
    input.addEventListener("compositionend", function () { on = false; endedAt = Date.now(); });
    return function (e) { return !!e.isComposing || e.keyCode === 229 || on || Date.now() - endedAt < IME_AFTER_MS; };
  }
  // 글을 누르면 바로 편집하고, 엔터나 다른 곳을 누르면 저장한다(저장 버튼 없음)
  function inlineText(value, opts) {
    var span = el(opts.tag || "span", "wc-edit " + (opts.cls || ""), value || opts.placeholder || "");
    if (!value) span.classList.add("empty");
    span.tabIndex = 0;
    span.setAttribute("role", "button");
    span.setAttribute("aria-label", opts.label + " 고치기: " + (value || "비어 있음"));
    function start() {
      var input = el("input"); input.type = "text";
      input.maxLength = opts.max; input.value = value || ""; input.setAttribute("aria-label", opts.label);
      var done = false;
      function save() {
        if (done) return; done = true;
        if (input.value !== (value || "")) opts.save(input.value);
        else renderDetail();
      }
      var composing = imeGuard(input);
      input.addEventListener("keydown", function (e) {
        if (e.key === "Enter" && !composing(e)) { e.preventDefault(); save(); }
        if (e.key === "Escape") { done = true; renderDetail(); }
      });
      input.addEventListener("blur", save);
      span.replaceWith(input); input.focus();
    }
    span.addEventListener("click", start);
    span.addEventListener("keydown", function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); start(); } });
    return span;
  }
  function notesBox(t) {  // 내 메모: 늘 보이는 4줄 칸. 쓰다가 1.2초 멈추거나 벗어나면 저장하고, 저장 때 다시 그리지 않는다
    var box = el("textarea", "wc-notes"), saved = t.notes || "", timer = null;
    box.rows = 4; box.maxLength = 4000; box.value = saved;
    box.setAttribute("aria-label", "내 메모");
    function save() {
      clearTimeout(timer);
      if (box.value === saved) return;
      saved = box.value;
      var now = find(t.id); if (now) now.notes = saved;  // 다른 일로 다시 그려도 방금 쓴 글이 남게
      send("update", { id: t.id, notes: saved }, true);
    }
    box.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(save, 1200); });
    box.addEventListener("blur", save);
    return box;
  }
  function addLine(placeholder, max, onAdd) {  // 엔터로 이어 추가, 줄바꿈이 있는 글을 붙여 넣으면 여러 항목
    var input = el("input", "wc-add"); input.type = "text"; input.maxLength = max; input.placeholder = placeholder;
    input.setAttribute("aria-label", placeholder);
    var composing = imeGuard(input);
    input.addEventListener("keydown", function (e) {
      if (e.key !== "Enter" || composing(e) || !input.value.trim()) return;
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
  function section(title, cls, aside) {
    var s = el("section", "wc-sec " + (cls || "")), head = el("div", "wc-shead");
    head.appendChild(el("h4", null, title));
    if (aside) head.appendChild(aside);
    s.appendChild(head);
    return s;
  }
  function fold(key, title, note, open) {  // 접는 칸(details라 키보드로 열고 닫힌다)
    var d = el("details", "wc-fold wc-f-" + key), sum = el("summary");
    sum.appendChild(el("strong", null, title));
    if (note) sum.appendChild(el("span", "hint", note));
    sum.appendChild(icon("down", 18));
    d.open = folds[key] === undefined ? !!open : folds[key];
    d.addEventListener("toggle", function () { folds[key] = d.open; });
    d.appendChild(sum);
    return d;
  }
  function askedFold(t) {  // 코드가 사용자 메시지에서 채운 처음 요청: 보기만 한다
    var d = fold("ask", "내가 요청한 것", "· 고칠 수 없어요");
    d.appendChild(el("blockquote", "wc-ask", t.request));
    return d;
  }
  function criteriaSection(t) {  // 끝나는 조건: 사용자만 고친다
    var edit = btn("wc-link", editDone ? "다 고쳤어요" : "고치기", "끝나는 조건 " + (editDone ? "고치기 끝" : "고치기"),
      function () { editDone = !editDone; renderDetail(); });
    var n = (t.done_when || []).length, s = fold("done-when", "끝나는 조건", n ? "· " + n + "개" : ""), list = el("ul", "wc-crit");
    s.classList.add("wc-done-when");
    edit.classList.add("wc-crit-edit");
    s.appendChild(edit);
    (t.done_when || []).forEach(function (text, i) {
      var li = el("li");
      if (!editDone) { li.appendChild(el("span", "wc-dot", text)); list.appendChild(li); return; }
      li.appendChild(inlineText(text, { label: "기준", max: 200, save: function (v) {
        if (v.trim()) send("done_edit", { id: t.id, index: i, text: v }); else renderDetail();
      } }));
      li.appendChild(btn("wc-x rm", "×", "기준 지우기: " + text, function () { send("done_delete", { id: t.id, index: i }); }));
      list.appendChild(li);
    });
    s.appendChild(list);
    if (editDone) {
      var row = el("div", "wc-crit-add"), input = el("input");
      input.type = "text"; input.maxLength = 200; input.placeholder = "기준 한 줄 추가";
      input.setAttribute("aria-label", "기준 한 줄 추가");
      input.setAttribute("data-add", "기준 한 줄 추가");
      var add = function () {
        var v = input.value.trim();
        if (!v) return;
        input.value = "";
        post("done_add", { id: t.id, text: v }).then(function () {
          var again = $("wc-detail").querySelector("[data-add='기준 한 줄 추가']"); if (again) again.focus();
        }).catch(function (e) { input.value = v; toast(e.message); });
      };
      var composing = imeGuard(input);
      input.addEventListener("keydown", function (e) { if (e.key === "Enter" && !composing(e)) { e.preventDefault(); add(); } });
      row.appendChild(input);
      row.appendChild(btn(null, "추가", "기준 추가", add));
      s.appendChild(row);
    }
    s.appendChild(el("p", "wc-help", "끝났는지는 내가 직접 정해요."));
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
  function itemRow(t, c, i, next) {
    var row = el("li", "wc-item " + c.state);
    var num = el("span", "wc-num", (i + 1) + "."); num.setAttribute("aria-hidden", "true");
    row.appendChild(el("span", "wc-sr", (i + 1) + "번 할 일" + (c.state === "done" ? ", 끝남" : "")));
    row.appendChild(num);
    var check = btn("wc-check" + (c.state === "suggested_done" ? " dashed" : c.state === "done" ? " on" : ""), c.state === "done" ? "✓" : "",
      (c.state === "done" ? "체크 풀기: " : "체크: ") + c.text, function () { checkItem(t.id, i); });
    check.setAttribute("aria-pressed", String(c.state === "done"));
    row.appendChild(check);
    var body = el("div", "b");
    var line = el("div", "line");
    if (next) {
      var mark = el("span", "wc-nextmark"), arrow = el("span", null, "▶ "); arrow.setAttribute("aria-hidden", "true");
      mark.appendChild(arrow); mark.appendChild(document.createTextNode("다음"));
      line.appendChild(mark);
    }
    if (c.by === "ai") {
      var wrote = el("span", "wc-pill ai", "AI가 적음");
      wrote.setAttribute("title", "AI가 대화를 보고 적은 줄이에요. 글을 고치면 표시가 없어져요.");
      line.appendChild(wrote);
    }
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
  function talk(t) {  // 연결된 대화가 있으면 그 대화로, 없으면 이 카드를 붙여 새 대화를 연다
    var list = (t.links || {}).conversations || [], known = state.conversations || {};
    var hit = list.filter(function (e) { return known[e.value]; }).pop();
    if (hit) goConversation(hit.value); else continueWork(t);
  }
  function blockedSection(t) {  // 막힘·기다림: 있을 때만 위쪽에 보인다. 글자 라벨은 칸 제목, 상태 글자는 알약에만
    var key = L.statusKey(t), live = key === "blocked" || key === "waiting";
    var s = section("막힘·기다림", "wc-stuck"), box = el("div", live ? "wc-next st-" + key : "wc-stuck-rows");
    var list = t.blocked || [];
    function entry(b, i, cls) {
      var line = el(cls ? "p" : "div", cls || "wc-log");
      if (cls) line.appendChild(iconBox("wc-ic", "blocked", 18));
      if (b.by === "ai") line.appendChild(pill("ai"));
      if (b.external_text) extMark(line, t, "blocked", i);
      line.appendChild(el("span", null, b.text));
      line.appendChild(btn("wc-x", "×", "막힌 것 지우기: " + b.text, function () { send("blocked_delete", { id: t.id, index: i }); }));
      return line;
    }
    if (key === "blocked") box.appendChild(entry(list[list.length - 1], list.length - 1, "wc-big"));
    if (t.status === "waiting") {
      var wait = el("p", "wc-big");
      wait.appendChild(iconBox("wc-ic", "waiting", 18));
      wait.appendChild(inlineText(t.waiting_for, { label: "기다리는 것" + ((t.user_edited || []).indexOf("waiting_for") !== -1 ? " (내가 고침)" : ""), max: 300, placeholder: "대상이 적혀 있지 않아요",
        save: function (v) { send("update", { id: t.id, waiting_for: v }); } }));
      box.appendChild(wait);
    }
    list.forEach(function (b, i) { if (key !== "blocked" || i !== list.length - 1) box.appendChild(entry(b, i)); });
    box.appendChild(blockedInput(t));
    if (live) box.appendChild(btn("wc-main-btn " + key, key === "blocked" ? "이 문제로 대화하기" : "대화 열기", null,
      function () { if (key === "blocked") continueWork(t); else talk(t); }));
    s.appendChild(box);
    return s;
  }
  function blockedInput(t) {
    return addLine("막힌 것 한 줄", 300, function (lines) { return addAll("blocked_add", t.id, lines); });
  }
  function topCard(t) {  // 다음 한 걸음: 1단 라벨과 [바꾸기], 2단 할 일(두 줄까지), 3단 진행과 [이어서 작업하기]
    if (t.status === "done") return null;
    var ni = L.nextIndex(t), card = el("section", "wc-next wc-focus st-" + (t.status === "doing" ? "doing" : "todo"));
    var head = el("div", "wc-focus-head"), pick = null;
    head.appendChild(el("div", "wc-label", "다음 한 걸음"));
    card.appendChild(head);
    if (ni !== null) {
      var big = el("p", "wc-big");
      if (t.checklist[ni].external) big.appendChild(pill("ext"));
      var what = el("span", "wc-focus-text", t.checklist[ni].text);
      what.setAttribute("title", t.checklist[ni].text);
      big.appendChild(what);
      card.appendChild(big);
      pick = el("select", "wc-pick"); pick.setAttribute("aria-label", "다음 한 걸음 바꾸기"); pick.hidden = true;
      t.checklist.forEach(function (c, i) { if (c.state !== "done") { var o = el("option", null, c.text); o.value = String(i); pick.appendChild(o); } });
      pick.value = String(ni);
      pick.addEventListener("change", function () { send("update", { id: t.id, next_step: Number(pick.value) }); });
      head.appendChild(btn("wc-link", "바꾸기", "다음 한 걸음 바꾸기", function () { pick.hidden = !pick.hidden; if (!pick.hidden) pick.focus(); }));
      card.appendChild(pick);
    } else card.appendChild(el("p", "hint", t.checklist.length ? "할 일을 모두 끝냈어요." : "할 일을 넣으면 여기에 보여요."));
    var foot = el("div", "wc-focus-foot");
    foot.appendChild(progressBar(t));
    if (L.active(t)) foot.appendChild(btn("wc-main-btn", "이어서 작업하기", "이 카드를 자료로 붙여 새 대화 시작", function () { continueWork(t); }));
    card.appendChild(foot);
    return card;
  }
  function todoSection(t) {  // 할 일: 저장 순서 그대로(끝낸 일도 제자리). 번호와 인덱스는 저장 순서다
    var p = L.progress(t), todo = section("할 일", "wc-todo", el("span", "hint", p.total ? p.text + " 끝남" : ""));
    todo.appendChild(el("p", "wc-help", "내가 할 일이에요. 끝내면 체크하세요."));
    if (p.done > L.DONE_FOLD) {
      var toggle = btn("wc-link wc-donefold", "끝낸 일 " + p.done + "개 " + (doneFolded ? "펴기" : "접기"), null,
        function () { doneFolded = !doneFolded; renderDetail(); });
      toggle.setAttribute("aria-expanded", String(!doneFolded));
      todo.appendChild(toggle);
    }
    var items = el("ul", "wc-items"), next = t.status === "done" ? null : L.nextIndex(t);
    L.shownItems(t, doneFolded).forEach(function (i) { items.appendChild(itemRow(t, t.checklist[i], i, i === next)); });
    todo.appendChild(items);
    todo.appendChild(addLine("할 일 추가", 200, function (lines) { return addAll("check_add", t.id, lines); }));
    if (t.checklist.some(function (c) { return c.state === "suggested_done"; })) todo.appendChild(btn("small", "AI 제안 모두 확정", null, function () {
      optimistic(function () { t.checklist.forEach(function (c) { if (c.state === "suggested_done") { c.state = "done"; c.checked = true; } }); },
        "check_confirm_all", { id: t.id });
    }));
    return todo;
  }
  function logSection(t) {  // 수행한 작업 내역: 늘 보이고 최신 순, 처음에는 최근 5건
    var done = L.groupDone(L.doneLines(t)).reverse(), sec = section("수행한 작업 내역", "wc-logsec"), lastDay = "";
    if (!done.length) sec.appendChild(el("p", "hint", "아직 수행한 작업이 없어요."));
    done.slice(0, logAll ? done.length : LOG_FIRST).forEach(function (e) {
      var day = e.at ? L.dayKey(e.at) : "";
      if (day !== lastDay) { sec.appendChild(el("div", "wc-day", day)); lastDay = day; }
      var line = el("div", "wc-log");
      if (e.by === "ai") line.appendChild(pill("ai"));
      if (e.external_text) extMark(line, t, e.kind, e.index);
      line.appendChild(el("span", null, e.text));
      sec.appendChild(line);
    });
    if (!logAll && done.length > LOG_FIRST) sec.appendChild(btn("wc-link wc-logmore", "더 보기", "지난 작업 내역 " + (done.length - LOG_FIRST) + "건 더 보기",
      function () { logAll = true; renderDetail(); }));
    sec.appendChild(addLine("한 일 한 줄", 300, function (lines) { return addAll("log_add", t.id, lines); }));
    return sec;
  }
  function linksFold(t) {  // 연결된 대화·파일·링크
    var names = { conversations: "대화", outputs: "파일", tasks: "관련 카드", urls: "링크" };
    var looks = { conversations: ["chat", "blue"], outputs: ["file", "teal"], tasks: ["board", "gray"], urls: ["file", "purple"] };
    var counts = Object.keys(names).filter(function (k) { return ((t.links || {})[k] || []).length; })
      .map(function (k) { return names[k] + " " + t.links[k].length + "개"; });
    var d = fold("links", "연결된 대화·파일·링크", counts.length ? "· " + counts.join(", ") : "");
    var any = false;
    Object.keys(names).forEach(function (k) {
      var list = (t.links || {})[k] || [];
      if (!list.length) return;
      any = true;
      var wrap = el("div", "tv-groups wc-rel");
      wrap.appendChild(group(names[k], looks[k][0], list.map(function (e) { return linkRow(k, e.value); }), "", looks[k][1]));
      d.appendChild(wrap);
    });
    if (!any) d.appendChild(el("p", "wc-help", "관련 사항이 아직 없어요."));
    var lk = el("select"); lk.setAttribute("aria-label", "관련 사항 종류");
    [["conversations", "관련 대화"], ["outputs", "파일"], ["urls", "링크"]].forEach(function (x) {  // 관련 카드는 여기서 고르지 않는다
      var o = el("option", null, x[1]); o.value = x[0]; lk.appendChild(o);
    });
    lk.value = linkKind;
    var lrow = el("div", "row"); lrow.appendChild(lk);
    function addLinks(kind, lines) {
      return lines.reduce(function (p, v) { return p.then(function () { return post("link_add", { id: t.id, kind: kind, value: v }); }); }, Promise.resolve())
        .catch(function (e) { toast(e.message); });
    }
    var pickChat = el("select", "wc-chatpick"); pickChat.setAttribute("aria-label", "관련 대화 고르기");
    var inputs = {};
    [["outputs", "~/… 경로"], ["urls", "http(s):// 주소"]].forEach(function (x) {
      inputs[x[0]] = addLine(x[1], 300, function (lines) { return addLinks(x[0], lines); });
    });
    function fillChats() {  // 사이드바 기록과 같은 목록. 이름은 첫 사용자 메시지 앞부분이다
      var linked = ((t.links || {}).conversations || []).map(function (e) { return e.value; });
      var picked = pickChat.value;
      pickChat.textContent = "";
      var head = el("option", null, recentChats === null ? "대화 목록을 불러오는 중…" : "대화를 고르세요");
      head.value = ""; pickChat.appendChild(head);
      (recentChats || []).forEach(function (c) {
        if (linked.indexOf(c.id) !== -1) return;
        var d = c.last_ts ? new Date(c.last_ts * 1000) : null;
        var o = el("option", null, c.title + (d ? " · " + (d.getMonth() + 1) + "월 " + d.getDate() + "일" : ""));
        o.value = c.id; pickChat.appendChild(o);
      });
      pickChat.value = picked;
    }
    function loadChats() {
      if (!d.open || lk.value !== "conversations") return;
      fetch("/api/conversations?op=list&kind=chat&offset=0&limit=30", { credentials: "same-origin" })
        .then(function (r) { return r.json(); }).then(function (r) {
          if (r.error) throw new Error(r.error);
          recentChats = r.items || []; fillChats();
        }).catch(function () { toast("대화 목록을 불러오지 못했어요."); });
    }
    function showKind() {
      pickChat.hidden = lk.value !== "conversations";
      inputs.outputs.hidden = lk.value !== "outputs";
      inputs.urls.hidden = lk.value !== "urls";
    }
    lk.addEventListener("change", function () { linkKind = lk.value; showKind(); loadChats(); });
    d.addEventListener("toggle", loadChats);
    lrow.appendChild(pickChat); lrow.appendChild(inputs.outputs); lrow.appendChild(inputs.urls);
    lrow.appendChild(btn("small", "관련 사항 등록", null, function () {
      var kind = lk.value, field = kind === "conversations" ? pickChat : inputs[kind], v = field.value.trim();
      if (!v) { field.focus(); return; }
      field.value = "";
      addLinks(kind, [v]);
    }));
    fillChats(); showKind();
    if (d.open && recentChats === null) loadChats();
    d.appendChild(lrow);
    return d;
  }
  function changesFold(t) {  // AI가 바꾼 것(되돌리기)과 자동 기록 스위치
    var changes = L.shownChanges(t).reverse();  // 만든 일은 대화의 알림에서 되돌린다
    var hist = fold("log", "AI가 바꾼 것", "· " + changes.length + "건");
    var sw = el("label", "wc-switch"), cb = el("input"); cb.type = "checkbox"; cb.setAttribute("role", "switch");
    cb.checked = t.auto_record !== false;
    cb.addEventListener("change", function () {
      optimistic(function () { t.auto_record = cb.checked; }, "update", { id: t.id, auto_record: cb.checked });
    });
    sw.appendChild(cb); sw.appendChild(document.createTextNode(" 자동 기록"));
    hist.appendChild(sw);
    hist.appendChild(el("p", "wc-help", "켜 두면 이 카드와 연결된 대화에서 끝낸 일·새 할 일·막힘이 생길 때 AI가 답하기 전에 적어요. 꺼도 직접 시키면 적어요."));
    if (!changes.length) hist.appendChild(el("p", "hint", "AI가 바꾼 것이 아직 없어요."));
    changes.forEach(function (c) {  // 한 번의 기록이 한 줄 요약이고, 펴면 바뀐 줄이 보인다
      var line = el("div", "wc-change"), head = el("div", "h"), key = "chg-" + c.id;
      if (c.by !== "user") head.appendChild(pill("ai"));
      var det = el("details", "b"), sum = el("summary", null, L.changeSummary(c));
      det.open = !!folds[key];
      det.addEventListener("toggle", function () { folds[key] = det.open; });
      det.appendChild(sum);
      L.changeDetail(c, t).forEach(function (x) { det.appendChild(el("div", null, x)); });
      det.appendChild(el("div", "hint", L.relTime(c.at, nowSec())));
      head.appendChild(det);
      line.appendChild(head);
      var foot = el("div", "f");
      if (c.undone_at) foot.appendChild(el("span", "hint", "되돌림"));
      else {
        foot.appendChild(btn("link", "되돌리기", "이 변경 되돌리기", function () { send("undo", { id: t.id, change_id: c.id }); }));
        foot.appendChild(el("span", "hint wc-undo-what", L.undoPreview(c, t)));
      }
      line.appendChild(foot);
      hist.appendChild(line);
    });
    return hist;
  }
  function askFinish(t) {  // [끝났어요]: 남은 일이 있으면 한 번 묻는다(화면에서만). 완료는 기존 complete 경로
    var p = L.progress(t), left = p.total - p.done;
    function done() {
      var before = t.status;
      send("complete", { id: t.id }).then(function (r) {
        if (r) toast("끝냈어요.", { label: "되돌리기", run: function () { send("update", { id: t.id, status: before }); } });
      });
    }
    if (!left) { done(); return; }
    var back = el("div", "wc-ask-back"), box = el("div", "wc-ask-box");
    box.setAttribute("role", "alertdialog"); box.setAttribute("aria-modal", "true"); box.setAttribute("aria-labelledby", "wc-ask-title");
    var msg = el("p", null, "남은 일이 " + left + "개 있어요. 그래도 끝낼까요?"); msg.id = "wc-ask-title";
    box.appendChild(msg);
    var opener = document.activeElement;
    function close() { back.remove(); if (opener && opener.focus) opener.focus(); }
    var yes = btn("wc-yes", "끝내기", null, function () { close(); done(); }), no = btn("wc-no", "취소", null, close);
    box.appendChild(no); box.appendChild(yes);
    back.appendChild(box);
    back.addEventListener("keydown", function (e) {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); }
      else if (e.key === "Tab") { e.preventDefault(); (document.activeElement === no ? yes : no).focus(); }
    });
    $("wc-detail").appendChild(back);
    no.focus();
  }
  var shownId = null;
  function renderDetail() {
    var box = $("wc-detail"), t = openId ? find(openId) : null;
    if (openId !== shownId) { shownId = openId; folds = {}; editDone = false; doneFolded = false; logAll = false; linkKind = "conversations"; }
    root.classList.toggle("detail-open", !!t);
    box.hidden = !t;
    box.textContent = "";
    if (!t) return;
    var edited = t.user_edited || [];
    function mine(k) { return edited.indexOf(k) !== -1 ? " (내가 고침)" : ""; }
    var grip = el("div", "wc-grip"); grip.setAttribute("aria-hidden", "true"); box.appendChild(grip);
    sheetDrag(grip);
    var bar = el("div", "wc-dbar");
    var back = btn("wc-link wc-back", null, "목록으로", closeDetail);
    back.appendChild(icon("back", 18)); back.appendChild(el("span", null, "작업 목록"));
    bar.appendChild(back);
    var more = btn("icon-btn", null, "더 보기", function () { menu.hidden = !menu.hidden; more.setAttribute("aria-expanded", String(!menu.hidden)); });
    more.appendChild(icon("more", 22)); more.setAttribute("aria-expanded", "false");
    bar.appendChild(more);
    var menu = el("div", "wc-menu"); menu.hidden = true;
    if (t.trashed_at) menu.appendChild(btn(null, "휴지통에서 되살리기", null, function () { send("restore", { id: t.id }); }));
    else {
      if (t.status === "done") menu.appendChild(btn(null, "보관함에서 되살리기", null, function () { send("update", { id: t.id, status: "doing" }); }));
      menu.appendChild(btn(null, "휴지통으로", null, function () { trashCard(t); }));
    }
    bar.appendChild(menu);
    box.appendChild(bar);
    box.appendChild(inlineText(t.title, { tag: "h3", label: "제목" + mine("title"), max: 120, cls: "title",
      save: function (v) { send("update", { id: t.id, title: v }); } }));
    // 해당할 때만 한 줄 알림: 비슷한 카드
    var sim = prefs.dismissed.indexOf(t.id) === -1 ? L.similarCard(state.tasks, t) : null;
    if (sim) {
      var simBox = el("div", "wc-similar");
      simBox.appendChild(el("span", null, "비슷한 카드: " + sim.title));
      simBox.appendChild(btn(null, "합치기", "이 카드를 '" + sim.title + "'에 합치기", function () { mergeInto(t, sim); }));
      simBox.appendChild(btn("link", "그대로 두기", null, function () { dismissSimilar(t.id); }));
      box.appendChild(simBox);
    }
    // 상태 알약(누르면 바꾸기) + 갱신 시각
    var row = el("div", "wc-status-row"), key = L.statusKey(t), chip = el("label", "wc-status st-" + key);
    chip.appendChild(el("span", "tv-dot")).setAttribute("aria-hidden", "true");
    chip.appendChild(el("span", "v", STATUS[key]));
    chip.appendChild(icon("down", 14));
    var sel = el("select"); sel.setAttribute("aria-label", "상태 바꾸기, 지금 " + STATUS[key]);
    ["doing", "waiting", "todo"].forEach(function (s) { var o = el("option", null, STATUS[s]); o.value = s; sel.appendChild(o); });
    if (t.status === "done") { var od = el("option", null, STATUS.done); od.value = "done"; od.disabled = true; sel.appendChild(od); }
    sel.value = t.status;
    sel.addEventListener("change", function () { send("update", { id: t.id, status: sel.value }); });
    chip.appendChild(sel);
    row.appendChild(chip);
    row.appendChild(el("span", "hint", L.relTime(t.updated_at, nowSec()) + " 갱신"));
    box.appendChild(row);
    var stuck = key === "blocked" || key === "waiting" || t.status === "waiting" || (t.blocked || []).length > 0;
    if (stuck) box.appendChild(blockedSection(t));
    var top = topCard(t);
    if (top) box.appendChild(top);
    box.appendChild(todoSection(t));
    box.appendChild(logSection(t));
    var memo = section("내 메모" + mine("notes"), "wc-memo");
    memo.appendChild(notesBox(t));
    box.appendChild(memo);
    // 접는 칸
    var folded = el("div", "wc-folds");
    if (!stuck) {
      var add = fold("stuck", "막힘·기다림 적기", "");
      add.appendChild(blockedInput(t));
      folded.appendChild(add);
    }
    folded.appendChild(linksFold(t));
    var known = state.conversations || {};
    if (((t.links || {}).conversations || []).some(function (e) { return known[e.value]; }))
      folded.appendChild(btn("wc-link wc-talk", "대화 열기", "연결된 대화 열기", function () { talk(t); }));
    var goal = fold("goal", "목표" + mine("summary"), t.summary ? "· " + t.summary : "");
    goal.appendChild(inlineText(t.summary, { label: "목표", max: 300, placeholder: "한 줄 목표를 적어 보세요",
      save: function (v) { send("update", { id: t.id, summary: v }); } }));
    folded.appendChild(goal);
    folded.appendChild(criteriaSection(t));
    if (t.request) folded.appendChild(askedFold(t));
    folded.appendChild(changesFold(t));
    box.appendChild(folded);
    if (t.status !== "done" && !t.trashed_at) {
      var fin = btn("wc-finish", null, null, function () { askFinish(t); });
      fin.appendChild(icon("check", 20)); fin.appendChild(el("span", null, "끝났어요"));
      box.appendChild(fin);
    }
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
  var cmdComposing = imeGuard($("wc-cmd-q"));
  $("wc-cmd-q").addEventListener("keydown", function (e) {
    if (e.key === "ArrowDown") { e.preventDefault(); cmdSel = Math.min(cmdItems.length - 1, cmdSel + 1); renderCmd(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); cmdSel = Math.max(0, cmdSel - 1); renderCmd(); }
    else if (e.key === "Enter" && !cmdComposing(e) && cmdItems[cmdSel]) { e.preventDefault(); var x = cmdItems[cmdSel]; closeCmd(); x.run(); }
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
    renderSummary();
    renderBrief();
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
