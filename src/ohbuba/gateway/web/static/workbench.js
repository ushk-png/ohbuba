// 작업대(Rev 2.39): 오른쪽 접이식 패널, 카드 목록, 상세 창, 창 안 대화. 사용자 글은 textContent로만 그린다(이스케이프).
(function () {
  "use strict";
  var root = document.getElementById("workbench");
  if (!root) return;
  var $ = function (id) { return document.getElementById(id); };
  var csrf = "", state = { tasks: [], current: null, ui: { collapsed: false, width: 360 }, busy: false, recent: [] };
  var filter = "all", openId = null, timer = null;
  var STATUS = { doing: "진행 중", waiting: "기다림", todo: "할 일", done: "완료" };
  var SOURCE = { ohbuba: "어부바", external: "외부" };

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function ensureCsrf() {
    if (csrf) return Promise.resolve();
    return fetch("/api/connections", { credentials: "same-origin" }).then(function (r) { return r.json(); })
      .then(function (x) { if (x.csrf) csrf = x.csrf; });
  }
  function typing() {
    var a = document.activeElement;
    return !!a && root.contains(a) && (a.tagName === "INPUT" || a.tagName === "TEXTAREA");
  }
  function read(poll) {
    return ensureCsrf().then(function () {
      return fetch("/api/workbench", { credentials: "same-origin", headers: { "X-OhBuba-CSRF": csrf } });
    }).then(function (r) { return r.json(); }).then(function (r) {
      if (poll && (typing() || (!r.error && r.busy === state.busy && JSON.stringify(r.recent) === JSON.stringify(state.recent)))) return r;
      return take(r);  // 주기 확인은 입력 중이거나 바뀐 것이 없으면 다시 그리지 않는다
    });
  }
  function post(op, extra) {
    var body = extra || {};
    body.op = op;
    return ensureCsrf().then(function () {
      body.csrf = csrf;
      return fetch("/api/workbench", { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    }).then(function (r) { return r.json(); }).then(take);
  }
  function take(r) {
    if (r.error) { $("wb-note").textContent = r.error; return r; }
    $("wb-note").textContent = "";
    state = r;
    render();
    return r;
  }
  function when(ts) {
    if (!ts) return "";
    var d = new Date(ts * 1000);
    return (d.getMonth() + 1) + "/" + d.getDate() + " " + String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
  }
  function progress(t) {
    var done = t.checklist.filter(function (c) { return c.checked; }).length;
    return t.checklist.length ? done + "/" + t.checklist.length : "";
  }
  function safeUrl(v) { return /^https?:\/\//i.test(v) ? v : null; }

  // ------------------------------------------------------------ 패널(접기·너비, 서버에 기억)
  function applyUi() {
    root.classList.toggle("collapsed", !!state.ui.collapsed);
    $("wb-toggle").setAttribute("aria-expanded", state.ui.collapsed ? "false" : "true");
    if (!state.ui.collapsed) root.style.width = state.ui.width + "px";
  }
  $("wb-toggle").addEventListener("click", function () {
    post("ui", { collapsed: !state.ui.collapsed, width: state.ui.width });
  });
  $("wb-resize").addEventListener("mousedown", function (e) {
    e.preventDefault();
    var startX = e.clientX, startW = root.offsetWidth;
    function move(ev) { root.style.width = Math.max(240, Math.min(900, startW + startX - ev.clientX)) + "px"; }
    function up() {
      document.removeEventListener("mousemove", move);
      document.removeEventListener("mouseup", up);
      post("ui", { collapsed: false, width: Math.round(root.offsetWidth) });
    }
    document.addEventListener("mousemove", move);
    document.addEventListener("mouseup", up);
  });

  // ------------------------------------------------------------ 목록
  $("wb-filter").addEventListener("click", function (e) {
    var f = e.target.getAttribute && e.target.getAttribute("data-f");
    if (!f) return;
    filter = f;
    Array.prototype.forEach.call(this.children, function (b) { b.classList.toggle("on", b.getAttribute("data-f") === f); });
    render();
  });
  $("wb-bytopic").addEventListener("change", render);
  $("wb-trash").addEventListener("change", render);
  $("wb-new-btn").addEventListener("click", function () { $("wb-new").hidden = !$("wb-new").hidden; });
  $("wb-new").addEventListener("submit", function (e) {
    e.preventDefault();
    post("create", { title: $("wb-new-title").value, topic: $("wb-new-topic").value, source: $("wb-new-source").value })
      .then(function (r) { if (!r.error) { $("wb-new").reset(); $("wb-new").hidden = true; } });
  });

  function card(t) {
    var b = el("button", "wb-card" + (t.id === state.current ? " current" : ""));
    b.type = "button";
    b.appendChild(el("div", "t", t.title));
    if (t.summary) b.appendChild(el("div", "s", t.summary));
    if (t.status === "waiting" && t.waiting_for) b.appendChild(el("div", "s", "기다림: " + t.waiting_for));
    var m = el("div", "m");
    m.appendChild(el("span", "wb-badge", SOURCE[t.source] || t.source));
    var bits = [t.topic, progress(t), when(t.updated_at)].filter(Boolean);
    m.appendChild(document.createTextNode(bits.join(" · ")));
    b.appendChild(m);
    b.addEventListener("click", function () { openId = t.id; render(); });
    return b;
  }
  function group(title, tasks, collapsed) {
    var g = el("div", "wb-group");
    if (collapsed) {
      var d = el("details");
      d.appendChild(el("summary", null, title + " (" + tasks.length + ")"));
      tasks.forEach(function (t) { d.appendChild(card(t)); });
      g.appendChild(d);
    } else {
      g.appendChild(el("h3", null, title + " (" + tasks.length + ")"));
      tasks.forEach(function (t) { g.appendChild(card(t)); });
    }
    return g;
  }
  function byStatus(list, box) {
    ["doing", "waiting", "todo"].forEach(function (s) {
      var xs = list.filter(function (t) { return t.status === s; });
      if (xs.length) box.appendChild(group(STATUS[s], xs, false));
    });
    var months = {};
    list.filter(function (t) { return t.status === "done"; }).forEach(function (t) {
      var d = new Date((t.done_at || t.updated_at) * 1000), k = d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0");
      (months[k] = months[k] || []).push(t);
    });
    Object.keys(months).sort().reverse().forEach(function (k) { box.appendChild(group("완료 " + k, months[k], true)); });
  }
  function render() {
    applyUi();
    var list = state.tasks.filter(function (t) {
      return ($("wb-trash").checked ? !!t.trashed_at : !t.trashed_at) && (filter === "all" || t.source === filter);
    });
    list.sort(function (a, b) { return b.updated_at - a.updated_at; });
    var box = $("wb-list");
    box.textContent = "";
    if (!list.length) box.appendChild(el("p", "hint", $("wb-trash").checked ? "휴지통이 비었습니다." : "작업이 없습니다."));
    else if ($("wb-bytopic").checked) {
      var topics = {};
      list.forEach(function (t) { (topics[t.topic || "(주제 없음)"] = topics[t.topic || "(주제 없음)"] || []).push(t); });
      Object.keys(topics).sort().forEach(function (k) { box.appendChild(group(k, topics[k], false)); });
    } else byStatus(list, box);
    renderDetail();
  }

  // ------------------------------------------------------------ 상세 창
  function section(title) { var s = el("div"); s.appendChild(el("h4", null, title)); return s; }
  function lineInput(placeholder, max, onAdd) {
    var row = el("div", "row"), input = el("input"), add = el("button", null, "추가");
    input.type = "text"; input.maxLength = max; input.placeholder = placeholder; add.type = "button";
    var pasted = false;
    input.addEventListener("paste", function () { pasted = true; });
    function go() { if (input.value.trim()) onAdd(input.value, pasted); }
    add.addEventListener("click", go);
    input.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); go(); } });
    row.appendChild(input); row.appendChild(add);
    return row;
  }
  function renderDetail() {
    var box = $("wb-detail");
    var t = state.tasks.filter(function (x) { return x.id === openId; })[0];
    box.hidden = !t;
    box.textContent = "";
    if (!t) return;
    var id = t.id;
    // 1. 머리
    var head = el("div", "row");
    head.appendChild(el("strong", null, t.title));
    var close = el("button", null, "닫기"); close.type = "button";
    close.addEventListener("click", function () { openId = null; render(); });
    head.appendChild(close);
    box.appendChild(head);
    box.appendChild(el("div", "hint", [t.topic, SOURCE[t.source]].filter(Boolean).join(" · ")));
    var ctl = el("div", "row"), sel = el("select");
    sel.setAttribute("aria-label", "상태");
    ["todo", "doing", "waiting"].forEach(function (s) { var o = el("option", null, STATUS[s]); o.value = s; sel.appendChild(o); });
    if (t.status === "done") { var o = el("option", null, STATUS.done); o.value = "done"; o.disabled = true; sel.appendChild(o); }
    sel.value = t.status;
    sel.addEventListener("change", function () { post("update", { id: id, status: sel.value }); });
    ctl.appendChild(sel);
    var focus = el("button", null, t.id === state.current ? "지금 작업 중" : "지금 이 작업으로"); focus.type = "button";
    focus.disabled = t.id === state.current || !!t.trashed_at || t.status === "done";
    focus.addEventListener("click", function () { post("focus", { id: id }); });
    ctl.appendChild(focus);
    box.appendChild(ctl);
    if (t.status === "waiting") {
      var wf = section("기다리는 것"), wi = el("input"); wi.type = "text"; wi.maxLength = 300; wi.value = t.waiting_for;
      wi.addEventListener("change", function () { post("update", { id: id, waiting_for: wi.value }); });
      wf.appendChild(wi); box.appendChild(wf);
    }
    // 2. 현황
    var sum = section("현황"), si = el("input"); si.type = "text"; si.maxLength = 300; si.value = t.summary;
    si.addEventListener("change", function () { post("update", { id: id, summary: si.value }); });
    sum.appendChild(si); box.appendChild(sum);
    // 3. 할 일
    var todo = section("할 일 " + progress(t)), ul = el("ul");
    t.checklist.forEach(function (c, i) {
      var li = el("li"), cb = el("input"), del = el("button", "small", "삭제");
      cb.type = "checkbox"; cb.checked = c.checked; del.type = "button";
      cb.addEventListener("change", function () { post("check_toggle", { id: id, index: i }); });
      del.addEventListener("click", function () { post("check_delete", { id: id, index: i }); });
      li.appendChild(cb); li.appendChild(el("span", null, c.text)); li.appendChild(del); ul.appendChild(li);
    });
    todo.appendChild(ul);
    todo.appendChild(lineInput("할 일 추가", 200, function (v) { post("check_add", { id: id, text: v }); }));
    box.appendChild(todo);
    // 4. 한 일
    var log = section("한 일"), lu = el("ul");
    if (t.source === "external") log.appendChild(el("div", "hint", "기록 없음(수동)"));
    t.log.forEach(function (e) { lu.appendChild(el("li", null, when(e.at) + " " + e.text)); });
    log.appendChild(lu);
    log.appendChild(lineInput("한 일 한 줄", 300, function (v, pasted) { post("log_add", { id: id, text: v, external_text: pasted }); }));
    box.appendChild(log);
    // 5. 연결(링크는 사용자가 누를 때만 열린다)
    var links = section("연결"), names = { conversations: "대화", outputs: "산출물", tasks: "관련 작업", urls: "외부 링크" };
    Object.keys(names).forEach(function (k) {
      (t.links[k] || []).forEach(function (e) {
        var row = el("div", "row small");
        row.appendChild(el("span", "wb-badge", names[k]));
        var url = k === "urls" ? safeUrl(e.value) : null;
        if (url) { var a = el("a", null, e.value); a.href = url; a.target = "_blank"; a.rel = "noopener noreferrer"; row.appendChild(a); }
        else row.appendChild(el("span", null, k === "tasks" ? titleOf(e.value) : e.value));
        links.appendChild(row);
      });
    });
    var lk = el("select"); lk.setAttribute("aria-label", "연결 종류");
    ["urls", "outputs", "tasks"].forEach(function (k) { var o = el("option", null, names[k]); o.value = k; lk.appendChild(o); });
    var lrow = lineInput("http(s) 링크, ~/… 경로, 작업 id", 300, function (v) { post("link_add", { id: id, kind: lk.value, value: v }); });
    lrow.insertBefore(lk, lrow.firstChild);
    links.appendChild(lrow);
    box.appendChild(links);
    // 6. 메모
    var notes = section("메모"), ta = el("textarea"); ta.maxLength = 4000; ta.rows = 4; ta.value = t.notes;
    ta.addEventListener("change", function () { post("update", { id: id, notes: ta.value }); });
    notes.appendChild(ta); box.appendChild(notes);
    // 7. 바닥
    var foot = el("div", "row");
    if (t.trashed_at) {
      var rs = el("button", null, "복원"); rs.type = "button";
      rs.addEventListener("click", function () { post("restore", { id: id }); });
      foot.appendChild(rs);
    } else {
      var tr = el("button", null, "삭제(휴지통으로)"); tr.type = "button";
      tr.addEventListener("click", function () { post("trash", { id: id }); });
      foot.appendChild(tr);
      if (t.status !== "done") {
        var dn = el("button", "primary", "완료 처리"); dn.type = "button";
        dn.addEventListener("click", function () { post("complete", { id: id }); });
        foot.appendChild(dn);
      }
    }
    box.appendChild(foot);
    if (!t.trashed_at && t.status !== "done") box.appendChild(chat(t));
  }
  function titleOf(tid) {
    var x = state.tasks.filter(function (t) { return t.id === tid; })[0];
    return x ? x.title : tid;
  }

  // ------------------------------------------------------------ 창 안 대화(같은 엔진, 같은 기록)
  function chat(t) {
    var box = el("div", "wb-chat");
    if (t.id === state.current) {
      (state.recent || []).forEach(function (m) {
        box.appendChild(el("div", "line", (m.role === "user" ? "나: " : "어부바: ") + m.text));
      });
    }
    var ta = el("textarea"); ta.rows = 2; ta.maxLength = 8000; ta.placeholder = state.busy ? "실행 중" : "이 작업에 대해 말하기";
    ta.disabled = !!state.busy;
    var row = el("div", "row"), send = el("button", "primary", state.busy ? "실행 중" : "보내기"), go = el("button", null, "대화창에서 이어가기");
    send.type = "button"; go.type = "button"; send.disabled = !!state.busy;
    send.addEventListener("click", function () {
      var text = ta.value.trim();
      if (!text || state.busy) return;
      send.disabled = true;
      post("chat", { id: t.id }).then(function (r) {
        if (r.error) { send.disabled = false; return null; }
        return fetch("/message", { method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: text }) })
          .then(function (x) { return x.json(); }).then(function (x) {
            if (x.error) $("wb-note").textContent = x.error;
            return read();
          });
      });
    });
    go.addEventListener("click", function () { var input = document.getElementById("input"); if (input) input.focus(); });
    row.appendChild(send); row.appendChild(go);
    box.appendChild(ta); box.appendChild(row);
    return box;
  }

  read().catch(function () {});
  timer = setInterval(function () { if (openId && !state.ui.collapsed && !document.hidden) read(true).catch(function () {}); }, 5000);
  window.addEventListener("beforeunload", function () { clearInterval(timer); });
})();
