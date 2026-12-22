// 작업대(Rev 2.39 / Rev 2.49): 오른쪽 접이식 패널, 요약 붙여넣기, 초안 카드(확인·수정·취소), AI 메모, 상세 창.
// 사용자·외부 글은 textContent로만 그린다(이스케이프).
(function () {
  "use strict";
  var root = document.getElementById("workbench");
  if (!root) return;
  var $ = function (id) { return document.getElementById(id); };
  var csrf = "";
  var state = { tasks: [], drafts: [], current: null, ui: { collapsed: false, width: 360 }, busy: false, recent: [] };
  var filter = "all", openId = null, timer = null, editingDrafts = {};
  var STATUS = { doing: "진행 중", waiting: "기다림", todo: "할 일", done: "완료" };
  var SOURCE = { ohbuba: "어부바", external: "외부" };
  var FIELD_LABEL = { title: "제목", topic: "주제", summary: "현황", waiting_for: "기다림", notes: "메모" };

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
      if (poll && (typing() || (!r.error && r.busy === state.busy
          && JSON.stringify(r.recent) === JSON.stringify(state.recent)
          && JSON.stringify(r.drafts || []) === JSON.stringify(state.drafts || [])))) return r;
      return take(r);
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
  function postPaste(text) {
    return ensureCsrf().then(function () {
      return fetch("/api/workbench/paste", { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: text, csrf: csrf }) });
    }).then(function (r) { return r.json(); });
  }
  function take(r) {
    if (r.error) { $("wb-note").textContent = r.error; return r; }
    $("wb-note").textContent = "";
    state = r;
    if (!Array.isArray(state.drafts)) state.drafts = [];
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
  function titleOf(id) {
    var t = state.tasks.filter(function (x) { return x.id === id; })[0];
    return t ? t.title : "(삭제된 작업)";
  }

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
    var startX = e.clientX, startW = root.getBoundingClientRect().width;
    function move(ev) { root.style.width = Math.max(240, Math.min(900, Math.round(startW + startX - ev.clientX))) + "px"; }
    function up() {
      document.removeEventListener("mousemove", move); document.removeEventListener("mouseup", up);
      post("ui", { collapsed: false, width: Math.max(240, Math.min(900, Math.round(root.getBoundingClientRect().width))) });
    }
    document.addEventListener("mousemove", move); document.addEventListener("mouseup", up);
  });

  // ------------------------------------------------------------ 필터·새 작업·요약 붙여넣기
  $("wb-filter").addEventListener("click", function (e) {
    var f = e.target.getAttribute && e.target.getAttribute("data-f");
    if (!f) return;
    filter = f;
    Array.prototype.forEach.call($("wb-filter").children, function (b) { b.classList.toggle("on", b.getAttribute("data-f") === f); });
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
  if ($("wb-paste-btn")) {
    $("wb-paste-btn").addEventListener("click", function () { $("wb-paste").hidden = !$("wb-paste").hidden; });
  }
  if ($("wb-paste")) {
    $("wb-paste").addEventListener("submit", function (e) {
      e.preventDefault();
      var text = $("wb-paste-text").value;
      postPaste(text).then(function (r) {
        if (r.error) { $("wb-note").textContent = r.error; return; }
        $("wb-paste").reset();
        $("wb-paste").hidden = true;
        state = r;
        if (!Array.isArray(state.drafts)) state.drafts = [];
        $("wb-note").textContent = "요약을 외부 글로 전달했습니다. 초안 카드가 올라오면 확인해 주세요.";
        render();
      });
    });
  }

  // ------------------------------------------------------------ 초안 카드(확인·수정·취소)
  function renderDrafts() {
    var box = $("wb-drafts");
    if (!box) return;
    var drafts = state.drafts || [];
    box.hidden = !drafts.length;
    box.textContent = "";
    drafts.forEach(function (d) {
      var wrap = el("div", "wb-draft");
      var head = el("div", "row");
      head.appendChild(el("span", "wb-badge", d.kind === "update" ? "기존 작업 반영" : "새 작업 초안"));
      if (d.external_text) head.appendChild(el("span", "wb-badge wb-ext", "[외부 글]"));
      wrap.appendChild(head);
      if (d.kind === "update" && d.target_title) wrap.appendChild(el("div", "hint", "대상: " + d.target_title));
      var f = d.fields || {};
      var editing = !!editingDrafts[d.id];
      var inputs = {};
      if (editing) {
        ["title", "topic", "summary", "waiting_for"].forEach(function (k) {
          if (d.kind === "create" || k in f) {
            var lbl = el("label", "small", FIELD_LABEL[k]);
            var inp = el("input"); inp.type = "text"; inp.maxLength = (k === "title" || k === "topic") ? 120 : 300;
            inp.value = f[k] || "";
            inputs[k] = inp;
            wrap.appendChild(lbl); wrap.appendChild(inp);
          }
        });
      } else {
        if (f.title) wrap.appendChild(el("strong", null, f.title));
        if (f.topic) wrap.appendChild(el("div", "small", "주제: " + f.topic));
        if (f.summary) wrap.appendChild(el("div", "small", "현황: " + f.summary));
        if (f.waiting_for) wrap.appendChild(el("div", "small", "기다림: " + f.waiting_for));
      }
      if (d.reason) wrap.appendChild(el("div", "hint", d.reason));
      if (d.blocked_fields && d.blocked_fields.length) {
        var names = d.blocked_fields.map(function (k) { return FIELD_LABEL[k] || k; }).join(", ");
        wrap.appendChild(el("div", "hint", "사용자 수정 칸(" + names + ")은 덮어쓰지 않습니다."));
      }
      var btns = el("div", "row");
      var ok = el("button", "primary small", editing ? "수정 후 확인" : "확인"); ok.type = "button";
      ok.addEventListener("click", function () {
        var payload = { draft_id: d.id };
        if (editing) {
          var ov = {};
          Object.keys(inputs).forEach(function (k) { ov[k] = inputs[k].value; });
          payload.fields = ov;
        }
        delete editingDrafts[d.id];
        post("draft_confirm", payload);
      });
      var ed = el("button", "small", editing ? "편집 닫기" : "수정"); ed.type = "button";
      ed.addEventListener("click", function () { editingDrafts[d.id] = !editingDrafts[d.id]; renderDrafts(); });
      var cx = el("button", "small", "취소"); cx.type = "button";
      cx.addEventListener("click", function () { delete editingDrafts[d.id]; post("draft_cancel", { draft_id: d.id }); });
      btns.appendChild(ok); btns.appendChild(ed); btns.appendChild(cx);
      wrap.appendChild(btns);
      box.appendChild(wrap);
    });
  }

  // ------------------------------------------------------------ 작업 카드 목록
  function card(t) {
    var b = el("button", "wb-card" + (t.id === state.current ? " current" : ""));
    b.type = "button";
    b.appendChild(el("div", "t", t.title));
    if (t.summary) b.appendChild(el("div", "s", t.summary));
    if (t.status === "waiting" && t.waiting_for) b.appendChild(el("div", "s", "기다림: " + t.waiting_for));
    var m = el("div", "m");
    m.appendChild(el("span", "wb-badge", SOURCE[t.source] || t.source));
    if (t.external_text) m.appendChild(el("span", "wb-badge wb-ext", "외부 글"));
    if (t.completion_suggested && t.status !== "done") m.appendChild(el("span", "wb-badge wb-suggest", "완료로 보임"));
    var aiCount = (t.ai_notes || []).length;
    if (aiCount) m.appendChild(el("span", "wb-badge wb-ai", "AI 메모 " + aiCount));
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
    renderDrafts();
    var box = $("wb-list");
    box.textContent = "";
    var trash = $("wb-trash").checked;
    var list = state.tasks.filter(function (t) { return !!t.trashed_at === trash && (filter === "all" || t.source === filter); });
    if (!list.length) box.appendChild(el("p", "hint", trash ? "휴지통이 비었습니다." : "작업이 없습니다."));
    else if (trash) box.appendChild(group("휴지통", list, false));
    else if ($("wb-bytopic").checked) {
      var topics = {};
      list.forEach(function (t) { (topics[t.topic || "(주제 없음)"] = topics[t.topic || "(주제 없음)"] || []).push(t); });
      Object.keys(topics).sort().forEach(function (k) { box.appendChild(group(k, topics[k], false)); });
    } else byStatus(list, box);
    renderDetail();
  }

  // ------------------------------------------------------------ 상세 창
  function section(title, edited) {
    var s = el("div");
    s.appendChild(el("h4", null, edited ? title + " (사용자 수정)" : title));
    return s;
  }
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
    var id = t.id, edited = t.user_edited || [];
    function isEdited(k) { return edited.indexOf(k) !== -1; }
    // 1. 머리
    var head = el("div", "row");
    head.appendChild(el("strong", null, t.title));
    var close = el("button", null, "닫기"); close.type = "button";
    close.addEventListener("click", function () { openId = null; render(); });
    head.appendChild(close);
    box.appendChild(head);
    box.appendChild(el("div", "hint", [t.topic, SOURCE[t.source]].filter(Boolean).join(" · ")));
    if (t.completion_suggested && t.status !== "done") {
      var sg = el("div", "wb-suggest-box");
      sg.appendChild(el("span", "wb-badge wb-suggest", "완료로 보임"));
      sg.appendChild(document.createTextNode(t.completion_suggested_reason || "AI가 완료로 보인다고 표시했습니다. 완료는 [완료 처리] 버튼으로만 합니다."));
      box.appendChild(sg);
    }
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
      var wf = section("기다리는 것", isEdited("waiting_for")), wi = el("input"); wi.type = "text"; wi.maxLength = 300; wi.value = t.waiting_for;
      wi.addEventListener("change", function () { post("update", { id: id, waiting_for: wi.value }); });
      wf.appendChild(wi); box.appendChild(wf);
    }
    // 2. 현황
    var sum = section("현황", isEdited("summary")), si = el("input"); si.type = "text"; si.maxLength = 300; si.value = t.summary;
    si.addEventListener("change", function () { post("update", { id: id, summary: si.value }); });
    sum.appendChild(si); box.appendChild(sum);
    // 3. 할 일
    var todo = section("할 일 " + progress(t)), ul = el("ul");
    t.checklist.forEach(function (c, i) {
      var li = el("li"), cb = el("input"); cb.type = "checkbox"; cb.checked = !!c.checked;
      cb.addEventListener("change", function () { post("check_toggle", { id: id, index: i }); });
      var del = el("button", null, "×"); del.type = "button"; del.setAttribute("aria-label", "항목 삭제");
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
    // 4-1. AI 메모(구분 표시)
    var aiList = t.ai_notes || [];
    var aiSec = section("AI 메모 (" + aiList.length + ")");
    if (!aiList.length) aiSec.appendChild(el("div", "hint", "아직 AI 메모가 없습니다."));
    aiList.forEach(function (n) {
      var item = el("div", "wb-ai-note"), meta = el("div", "row small");
      meta.appendChild(el("span", "wb-badge wb-ai", "AI"));
      if (n.external_text) meta.appendChild(el("span", "wb-badge wb-ext", "[외부 글]"));
      if (n.completion_suggested) meta.appendChild(el("span", "wb-badge wb-suggest", "완료로 보임"));
      meta.appendChild(el("span", "hint", when(n.at)));
      item.appendChild(meta);
      item.appendChild(el("div", "small", n.text));
      aiSec.appendChild(item);
    });
    box.appendChild(aiSec);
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
    var notes = section("메모", isEdited("notes")), ta = el("textarea"); ta.maxLength = 4000; ta.rows = 4; ta.value = t.notes;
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
    // 8. 창 안 대화(이 작업으로 말하기)
    var chat = el("div", "wb-chat");
    if (t.id === state.current && state.recent.length) {
      state.recent.forEach(function (r) { chat.appendChild(el("div", "line", (r.role === "user" ? "나: " : "어부바: ") + r.text)); });
    }
    if (!t.trashed_at && t.status !== "done") {
      chat.appendChild(lineInput("이 작업으로 말하기", 500, function (v) {
        if (state.busy) { $("wb-note").textContent = "지금 다른 말이 돌아가는 중입니다."; return; }
        post("chat", { id: id }).then(function (r) {
          if (r.error) return;
          var input = $("msg");
          if (input && $("send")) { input.value = v; $("send").click(); }
        });
      }));
    }
    box.appendChild(chat);
  }

  read(false).catch(function () {});
  timer = setInterval(function () { if (!document.hidden) read(true).catch(function () {}); }, 4000);
  window.addEventListener("beforeunload", function () { if (timer) clearInterval(timer); });
})();
