"use strict";
/* 대화 기록 사이드바(Rev 2.12): 목록, 검색, 읽기 전용 열기, 이름 바꾸기·고정·삭제, 설정 화면의 휴지통과 색인.
   모든 글은 textContent로만 넣는다(과거 대화에 HTML이 있어도 실행되지 않는다). 서버 API는 /api/conversations. */
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var CHAN = { web: "웹", cli: "CLI", telegram: "Telegram", schedule: "예약" };
  // 채널 표시 그림(고정된 그림 경로, 사용자 글이 아님). 글자 이름도 함께 보여 색이나 그림만으로 구분하지 않는다
  var CHAN_ICON = {
    web: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3c3 3 3 15 0 18M12 3c-3 3-3 15 0 18",
    telegram: "M21 4 3 11l6 2 2 6 3-4 5 3z",
    schedule: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 7v5l3 2",
    cli: "M4 6h16v12H4zM8 10l3 2-3 2M13 15h3"
  };
  var STATE_TEXT = { running: "실행 중", approval: "승인 대기", error: "오류로 끝남" };
  var state = { chatNext: 0, chatMore: false, schedNext: 0, schedMore: false, schedOpen: null, query: "", searchNext: 0,
                searchMore: false, loading: false, current: "", timer: null, poll: null, viewId: "" };

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }
  // 화면 가운데에 뜨는 확인 창. window.confirm은 브라우저가 위쪽에 띄워서 직접 만든다(글은 textContent로만)
  function ask(message, okText) {
    return new Promise(function (resolve) {
      var back = el("div", "oh-confirm-back"), box = el("div", "oh-confirm");
      box.setAttribute("role", "alertdialog"); box.setAttribute("aria-modal", "true");
      var actions = el("div", "oh-actions"), no = el("button", "", "취소"), yes = el("button", "primary", okText || "삭제");
      no.type = "button"; yes.type = "button";
      function done(v) { document.removeEventListener("keydown", key, true); back.remove(); resolve(v); }
      function key(e) { if (e.key === "Escape") { e.preventDefault(); done(false); } }
      no.onclick = function () { done(false); }; yes.onclick = function () { done(true); };
      back.onclick = function (e) { if (e.target === back) done(false); };
      document.addEventListener("keydown", key, true);
      actions.appendChild(no); actions.appendChild(yes);
      box.appendChild(el("p", "", message)); box.appendChild(actions); back.appendChild(box);
      document.body.appendChild(back); no.focus();
    });
  }
  function get(params) {
    var q = Object.keys(params).filter(function (k) { return params[k] !== "" && params[k] != null; })
      .map(function (k) { return encodeURIComponent(k) + "=" + encodeURIComponent(params[k]); }).join("&");
    if (window.OhbubaSessionOver) return new Promise(function () {});  // 세션이 끝났으면 요청하지 않는다
    return fetch("/api/conversations?" + q, { credentials: "same-origin" }).then(parse);
  }
  function post(body) {
    if (window.OhbubaSessionOver) return new Promise(function () {});
    return fetch("/api/conversations", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body) }).then(parse);
  }
  function parse(r) {
    return r.json().then(function (j) {
      j.httpStatus = r.status;
      if (r.status === 401) document.dispatchEvent(new CustomEvent("ohbuba-session-ended", { detail: j.error }));  // 세션 끝남 안내는 app.js가 한 번만 보인다
      return j;
    });
  }
  function note(text) { var n = $("sb-note"); if (n) { n.textContent = text || ""; n.setAttribute("role", "status"); } }
  function when(ts) {
    var d = new Date(ts * 1000), now = new Date();
    return d.toDateString() === now.toDateString() ? d.toLocaleTimeString("ko-KR", { hour: "2-digit", minute: "2-digit" })
      : d.toLocaleDateString("ko-KR", { month: "numeric", day: "numeric" });
  }
  function svgIcon(d, size) {
    var ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg"), path = document.createElementNS(ns, "path");
    svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("fill", "none"); svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.8"); svg.setAttribute("stroke-linecap", "round"); svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true"); svg.setAttribute("focusable", "false");
    if (size) { svg.setAttribute("width", String(size)); svg.setAttribute("height", String(size)); }
    path.setAttribute("d", d); svg.appendChild(path); return svg;
  }
  // 채널 이름표: 기록에 이미 있는 값(messages.channel, kind)을 읽기만 한다. 예약 실행은 kind가 scheduled다
  function channelList(item) {
    var list = (item.channels || []).slice();
    if (item.kind === "scheduled" && list.indexOf("schedule") < 0) list.push("schedule");
    return list;
  }
  function chanChips(item) {
    var box = el("span", "sb-chans");
    channelList(item).forEach(function (c) {
      var chip = el("span", "sb-chan");
      chip.appendChild(svgIcon(CHAN_ICON[c] || CHAN_ICON.web, 12));
      chip.appendChild(document.createTextNode(CHAN[c] || c));
      box.appendChild(chip);
    });
    return box;
  }

  // ------------------------------------------------------------ 목록
  var GROUP_ORDER = ["고정", "오늘", "어제", "지난 7일", "이전"];
  function renderRows(container, items, groupSeen) {
    var seen = {};
    items.forEach(function (item) {  // 같은 제목이 여러 개면 두 번째부터 (2), (3)을 붙여 구분한다
      seen[item.title] = (seen[item.title] || 0) + 1;
      item.shown_title = seen[item.title] > 1 ? item.title + " (" + seen[item.title] + ")" : item.title;
    });
    items.forEach(function (item) {
      if (item.group && !groupSeen[item.group]) { groupSeen[item.group] = true; container.appendChild(el("div", "sb-head", item.group)); }
      container.appendChild(row(item));
    });
  }
  function row(item) {
    var wrap = el("div", "sb-item" + (item.multi ? " multi" : ""));  // 대화가 둘 이상(상한 2)이면 "승인 대기"를 눈에 띄게
    var b = el("button", "sb-row" + (item.current ? " current" : ""));
    b.type = "button"; b.dataset.id = item.id;
    var title = el("span", "sb-title"); title.appendChild(el("span", "sb-dot " + (item.status || ""))); title.appendChild(document.createTextNode((item.pinned ? "📌 " : "") + (item.shown_title || item.title)));
    if (item.status && STATE_TEXT[item.status]) title.title = STATE_TEXT[item.status];
    b.appendChild(title);
    var sub = el("span", "sb-sub");
    if (item.status && STATE_TEXT[item.status]) sub.appendChild(el("span", "sb-state " + item.status, STATE_TEXT[item.status]));  // 점(색)만으로 알리지 않고 글자 이름표를 함께 보인다(제목이 길어 잘려도 보이도록 아랫줄)
    sub.appendChild(document.createTextNode(when(item.last_ts)));
    if (channelList(item).length) sub.appendChild(chanChips(item)); else sub.appendChild(document.createTextNode(" · 기록 채널 없음"));
    b.appendChild(sub);
    b.onclick = function () { selectRow(item.id); };
    wrap.appendChild(b);
    var menu = el("button", "sb-menu-btn", "⋯");  // 터치 화면에서만 보인다(CSS). 이름·고정·삭제 줄을 펼치고 접는다
    menu.type = "button"; menu.setAttribute("aria-label", "대화 메뉴"); menu.setAttribute("aria-expanded", "false");
    menu.onclick = function (e) { e.stopPropagation(); menu.setAttribute("aria-expanded", String(wrap.classList.toggle("open"))); };
    wrap.appendChild(menu);
    var actions = el("div", "sb-actions");
    var ICONS = {  // 고정된 그림 경로(사용자 글이 아님). 마크업 문자열 없이 DOM으로 만든다
      rename: "m5 19 1-4L15.5 5.5a2 2 0 0 1 3 3L9 18z",
      pin: "M9 4h6l-1 6 3 3H7l3-3zM12 13v7",
      del: "M5 7h14M10 7V5h4v2M7 7l1 12h8l1-12"
    };
    function icon(d) { return svgIcon(d); }
    [["이름 바꾸기", "rename", function () { rename(item); }], [item.pinned ? "고정 해제" : "고정", "pin", function () { pin(item); }], ["삭제", "del", function () { del(item); }]].forEach(function (a) {
      var x = el("button", a[1] === "del" ? "sb-del" : ""); x.type = "button"; x.title = a[0]; x.setAttribute("aria-label", a[0]);
      x.appendChild(icon(ICONS[a[1]]));
      x.onclick = function (e) { e.stopPropagation(); a[2](); }; actions.appendChild(x);
    });
    wrap.appendChild(actions);
    return wrap;
  }
  function loadList(reset) {
    if (state.query) return;
    if (reset) { state.chatNext = 0; state.schedNext = 0; }
    var list = $("sb-list");
    return get({ op: "list", kind: "chat", offset: 0, limit: reset ? Math.max(50, state.chatNext) : 50 }).then(function (r) {
      if (r.error) { note(r.error); return; }
      state.current = r.current; state.chatNext = r.next; state.chatMore = r.more;
      var scroll = list.scrollTop; list.textContent = "";
      var seen = {}; renderRows(list, r.items, seen);
      if (r.more) { var more = el("button", "sb-more", "더 보기"); more.type = "button"; more.onclick = loadMore; list.appendChild(more); }
      if (!r.items.length) list.appendChild(el("p", "hint", "아직 대화가 없습니다."));
      var head = el("div", "sb-head toggle", (state.schedOpen === null ? r.scheduled_collapsed : !state.schedOpen) ? "▸ 예약 실행" : "▾ 예약 실행");
      head.onclick = function () { state.schedOpen = !(state.schedOpen === null ? !r.scheduled_collapsed : state.schedOpen); loadList(true); };
      list.appendChild(head);
      if (state.schedOpen === null ? !r.scheduled_collapsed : state.schedOpen) loadScheduled(list);
      list.scrollTop = scroll;
      reindexNote(r.reindex);
    }, function () { note("대화 목록을 불러오지 못했습니다."); });
  }
  function loadScheduled(list) {
    return get({ op: "list", kind: "scheduled", offset: 0, limit: 50 }).then(function (r) {
      if (r.error) return;
      if (!r.items.length) list.appendChild(el("p", "hint", "예약 실행 대화가 없습니다."));
      r.items.forEach(function (item) { item.group = ""; list.appendChild(row(item)); });
      if (r.more) list.appendChild(el("p", "hint", "더 오래된 예약 대화는 검색으로 찾으세요."));
    });
  }
  function loadMore() {
    if (state.loading || !state.chatMore) return;
    state.loading = true;
    get({ op: "list", kind: "chat", offset: state.chatNext, limit: 50 }).then(function (r) {
      state.loading = false; if (r.error) { note(r.error); return; }
      var list = $("sb-list"), btn = list.querySelector(".sb-more"); if (btn) btn.remove();
      var seen = {}; Array.prototype.forEach.call(list.querySelectorAll(".sb-head"), function (h) { seen[h.textContent] = true; });
      var anchor = Array.prototype.filter.call(list.querySelectorAll(".sb-head.toggle"), function () { return true; })[0];
      var tmp = document.createElement("div"); renderRows(tmp, r.items, seen);
      while (tmp.firstChild) list.insertBefore(tmp.firstChild, anchor || null);
      state.chatNext = r.next; state.chatMore = r.more;
      if (r.more) { var more = el("button", "sb-more", "더 보기"); more.type = "button"; more.onclick = loadMore; list.insertBefore(more, anchor || null); }
    }, function () { state.loading = false; });
  }
  function reindexNote(p) {
    if (p && p.running) note("검색 색인을 만드는 중… " + p.done + "/" + p.total);
    else if (($("sb-note") || {}).textContent.indexOf("색인") === 0) note("");
  }

  // ------------------------------------------------------------ 동작
  function rename(item) {
    var t = window.prompt("새 제목", item.title); if (t === null || !t.trim()) return;
    post({ op: "rename", id: item.id, title: t }).then(function (r) { note(r.error || ""); refresh(); });
  }
  function pin(item) { post({ op: "pin", id: item.id, pinned: !item.pinned }).then(function () { refresh(); }); }
  function del(item) {
    ask("이 대화를 삭제합니다. 7일 안에는 복구할 수 있습니다. 영구 삭제해도 기억, 감사 기록, 작업 장부, 검색 기록에 남은 내용은 지워지지 않습니다.").then(function (ok) {
      if (!ok) return;
      post({ op: "delete", id: item.id }).then(function (r) { note(r.error || r.message || ""); if (state.viewId === item.id) closeView(); refresh(); });
    });
  }
  function newChat() {
    post({ op: "new" }).then(function (r) { note(r.error || ""); if (!r.error) closePanels(); closeView(); refresh(); if (window.matchMedia("(max-width:700px)").matches) setOpen(false); });
  }
  function goHome() {  // 위쪽 이름: 열린 판과 읽기 보기를 닫고, 대화에 내용이 있으면 [새 대화]. 작업 중이면 지금 대화에 남는다
    if (window.OhbubaPanels) window.OhbubaPanels.closeAll();
    closeView(); closeDrawer();
    var chat = window.OhbubaChat;
    if (!chat || !chat.hasMessages()) return;
    return post({ op: "new" }).then(function (r) {
      if (r.error) chat.say(r.busy ? "작업이 끝나거나 중지하면 새 대화로 갈 수 있어요" : r.error);
      refresh();
    });
  }
  function continueChat(id, messages) {  // 이어가기: 대화를 바꾸고, 지난 메시지를 채팅 화면에 다시 보인다(안 그리면 초기 화면처럼 보인다)
    id = typeof id === "string" ? id : state.viewId; if (!id) return;
    messages = messages || state.viewMessages || [];
    var startedAt = Date.now();
    return post({ op: "continue", id: id }).then(function (r) {
      note(r.error || "");
      if (!r.error) { closeView(); closePanels(); if (window.OhbubaChat) window.OhbubaChat.showPast(messages, startedAt); if (window.matchMedia("(max-width:700px)").matches) setOpen(false); }
      refresh();
      return r.error || "";
    });
  }
  function selectRow(id) {  // 목록에서 고르면 그 대화창으로 바로 간다(읽기 보기 없이). 휴지통 대화만 읽기 보기에서 복구한다
    return get({ op: "open", id: id }).then(function (r) {  // 돌려주는 값: 못 옮겼으면 이유(작업창이 알린다)
      if (r.error) { note(r.error); return r.error; }
      if (r.conversation.deleted_ts) { openView(id); return ""; }
      if (r.current) {  // 이미 지금 대화: 화면에 대화가 있으면 그대로 두고, 비어 있으면(다시 열었을 때) 지난 메시지를 다시 그린다
        closeView(); closePanels(); closeDrawer();
        if (window.OhbubaChat) window.OhbubaChat.showIfEmpty(r.messages);
        return "";
      }
      if (r.busy) { openView(id); return ""; }  // 실행 중에는 옮기지 않고 읽기만 한다(작업은 건드리지 않음)
      return continueChat(id, r.messages);
    });
  }

  // ------------------------------------------------------------ 읽기 전용 보기
  function openView(id, focusId) {
    get({ op: "open", id: id }).then(function (r) {
      if (r.error) { note(r.error); return; }
      state.viewId = id; state.viewMessages = r.messages;
      $("cv-title").textContent = r.conversation.title;
      $("cv-meta").textContent = (r.conversation.channels || []).map(function (c) { return CHAN[c] || c; }).join(", ") + " · 메시지 " + r.messages.length + "개" +
        (r.conversation.deleted_ts ? " · 휴지통에 있음" : "") + (r.current ? " · 지금 대화" : "");
      var body = $("cv-body"); body.textContent = "";
      r.messages.forEach(function (m) {
        var d = el("div", "cv-msg " + m.role); d.dataset.mid = m.id;
        d.appendChild(el("time", "", new Date(m.ts * 1000).toLocaleString("ko-KR") + " · " + (m.role === "user" ? "사용자" : "답변")));
        d.appendChild(document.createTextNode(m.text)); body.appendChild(d);
      });
      var wc = $("cv-workcards");
      if (wc && window.OhbubaWorkcards) window.OhbubaWorkcards.fill(wc, r.workcards, r.workcards_gone);
      state.view = { id: id, busy: !!r.busy, why: r.busy_why || "", multi: !!r.multi, deleted: !!r.conversation.deleted_ts, current: !!r.current };
      setContinue();
      closePanels();  // 가운데에는 하나만 보인다
      $("conv-view").hidden = false;
      closeDrawer();  // 좁은 화면: 서랍이 읽기 보기를 가리지 않게 닫는다
      var target = focusId ? body.querySelector('[data-mid="' + focusId + '"]') : null;
      if (target) { target.classList.add("focus"); target.scrollIntoView({ block: "center" }); } else { $("conv-view").scrollTop = 0; }
    });
  }
  function closeView() { state.viewId = ""; $("conv-view").hidden = true; }
  function setContinue() {  // [이어서 대화]를 쓸 수 있는지와 못 쓰는 이유
    var v = state.view, go = $("cv-continue"), busy = v.busy && !v.deleted && !v.current;
    var why = busy ? (v.why || "작업이 실행 중이라 이동할 수 없어요. 끝나거나 중지하면 이동할 수 있어요") : "";  // 동시 대화면 서버가 이유를 정한다
    go.disabled = v.busy || v.deleted || v.current;
    go.title = why || (v.deleted ? "먼저 복구하세요." : (v.current ? "이미 이 대화입니다." : ""));
    $("cv-why").textContent = why; $("cv-why").hidden = !why;
  }
  function closePanels() { if (window.OhbubaPanels) window.OhbubaPanels.closeMain(); }  // 판을 닫는 코드는 app.js 한 곳에 있다

  // ------------------------------------------------------------ 검색
  function hitSub(h) {  // 검색 결과 줄: 웹은 날짜만, 다른 채널은 이름을 덧붙인다
    return new Date(h.ts * 1000).toLocaleDateString("ko-KR") + (h.channel === "web" ? "" : " · " + (CHAN[h.channel] || "-")) +
      (h.kind === "scheduled" ? " · 예약" : "");
  }
  function filters() {
    var days = $("sb-days").value, p = { op: "search", q: state.query, channel: $("sb-channel").value, trash: $("sb-trash").checked ? "1" : "" };
    if (days === "custom") { p.from = $("sb-from").value; p.to = $("sb-to").value; } else if (days) p.days = days;
    return p;
  }
  function search(more) {
    var list = $("sb-list");
    var p = filters(); p.offset = more ? state.searchNext : 0;
    get(p).then(function (r) {
      if (r.error) { note(r.error); return; }
      if (!more) list.textContent = "";
      var old = list.querySelector(".sb-more"); if (old) old.remove();
      if (!more && !r.items.length) list.appendChild(el("p", "hint", "일치하는 대화가 없습니다."));
      r.items.forEach(function (h) {
        var b = el("button", "sb-hit"); b.type = "button";
        b.appendChild(el("span", "sb-title", (h.deleted ? "🗑 " : "") + h.title));
        b.appendChild(el("span", "sb-sub", hitSub(h)));
        var snip = el("span", "sb-sub"); snip.appendChild(document.createTextNode(h.before)); snip.appendChild(el("mark", "", h.match)); snip.appendChild(document.createTextNode(h.after));
        b.appendChild(snip); b.onclick = function () { openView(h.conversation_id, h.message_id); }; list.appendChild(b);
      });
      state.searchNext = (more ? state.searchNext : 0) + r.items.length; state.searchMore = r.more;
      if (r.more) { var m = el("button", "sb-more", "더 보기"); m.type = "button"; m.onclick = function () { search(true); }; list.appendChild(m); }
      if (!r.fts) note("빠른 검색 색인(FTS5 trigram)을 쓸 수 없어 느린 방식으로 찾고 있습니다.");
      else reindexNote(r.reindex);
    });
  }
  function onQuery() {
    clearTimeout(state.timer);
    state.timer = setTimeout(function () {
      state.query = $("sb-q").value.trim(); $("sb-filters").hidden = !state.query;
      if (state.query) search(false); else loadList(true);
    }, 300);
  }

  // ------------------------------------------------------------ 열고 닫기
  function setOpen(open) {
    $("sidebar").hidden = !open;
    try { localStorage.setItem("ohbuba.sidebar", open ? "open" : "closed"); } catch (e) { /* 저장이 막혀도 동작한다 */ }
    if (open) { refresh(); startPoll(); } else stopPoll();
  }
  function startPoll() { stopPoll(); state.poll = setInterval(function () { if (!document.hidden && !state.query) refresh(); }, 10000); }
  function stopPoll() { if (state.poll) clearInterval(state.poll); state.poll = null; }
  var pending = null;
  function refresh() { clearTimeout(pending); pending = setTimeout(function () { if (!$("sidebar").hidden && !state.query) loadList(true); }, 150); }

  function init() {
    var stored = null; try { stored = localStorage.getItem("ohbuba.sidebar"); } catch (e) { stored = null; }
    var narrow = window.matchMedia("(max-width:700px)").matches;
    setOpen(stored ? stored === "open" && !narrow : !narrow);
    $("btn-sidebar").onclick = function () { setOpen($("sidebar").hidden); };
    $("sb-close").onclick = function () { setOpen(false); };
    $("sb-backdrop").onclick = function () { setOpen(false); };  // 좁은 화면: 서랍 바깥을 누르면 닫는다
    $("sb-new").onclick = newChat;
    $("btn-home").onclick = $("sb-home").onclick = goHome;
    $("sb-q").oninput = onQuery;
    ["sb-days", "sb-channel", "sb-trash", "sb-from", "sb-to"].forEach(function (id) {
      $(id).onchange = function () { $("sb-range").hidden = $("sb-days").value !== "custom"; if (state.query) search(false); };
    });
    document.addEventListener("ohbuba-run", function (e) {  // 작업이 끝나면 단추가 살아난다
      var v = state.view; if (!v) return;
      if (!v.multi) { v.busy = e.detail; setContinue(); return; }
      get({ op: "open", id: v.id }).then(function (r) {  // 동시 대화: 도는 작업 하나만으로는 막히지 않는다. 서버에 다시 묻는다
        if (r.error || state.view !== v) return;
        v.busy = !!r.busy; v.why = r.busy_why || ""; setContinue();
      });
    });
    $("cv-close").onclick = closeView; $("cv-continue").onclick = function () { continueChat(); };
    $("sb-list").addEventListener("scroll", function (e) {
      var l = e.target; if (!state.query && l.scrollTop + l.clientHeight >= l.scrollHeight - 40) loadMore();
    });
  }

  // ------------------------------------------------------------ 설정 화면: 대화 기록 묶음의 도구
  function appendSettingsTools(body) {
    var box = el("div", "set-row"); box.appendChild(el("div", "set-name", "저장 위치와 용량"));
    var info = el("div", "hint", "불러오는 중…"); box.appendChild(info);
    var re = el("button", "", "검색 색인 다시 만들기"); re.type = "button"; box.appendChild(re);
    var prog = el("div", "hint"); box.appendChild(prog); body.appendChild(box);
    var trash = el("div", "set-row"); trash.appendChild(el("div", "set-name", "휴지통"));
    trash.appendChild(el("div", "hint", "삭제한 대화는 설정한 일수 동안 여기에 있다가 영구 삭제됩니다. 영구 삭제는 되돌릴 수 없습니다."));
    var tl = el("div", ""); trash.appendChild(tl);
    var empty = el("button", "danger", "휴지통 비우기(영구 삭제)"); empty.type = "button"; trash.appendChild(empty); body.appendChild(trash);
    function load() {
      get({ op: "stats" }).then(function (r) {
        if (r.error) { info.textContent = r.error; return; }
        info.textContent = "~/.ohbuba/state.db · 대화 " + r.conversations + "개(휴지통 " + r.in_trash + "개) · 메시지 " + r.messages + "개 · " + Math.round((r.size_bytes || 0) / 1024) + "KB"
          + (r.fts ? "" : " · 빠른 검색 색인(FTS5 trigram)을 쓸 수 없어 느린 방식으로 찾습니다");
        var p = r.reindex || {}; prog.textContent = p.running ? "색인 만드는 중… " + p.done + "/" + p.total : "";
        re.disabled = !!p.running; if (p.running) setTimeout(load, 1000);
      });
      get({ op: "trash" }).then(function (r) {
        tl.textContent = "";
        if (!(r.items || []).length) tl.appendChild(el("p", "hint", "휴지통이 비어 있습니다."));
        (r.items || []).forEach(function (it) {
          var line = el("div", "row"); line.appendChild(el("span", "", it.title + " · " + when(it.deleted_ts)));
          var back = el("button", "", "복구"); back.type = "button"; back.onclick = function () { post({ op: "restore", id: it.id }).then(function () { load(); refresh(); }); };
          var gone = el("button", "", "영구 삭제"); gone.type = "button";
          gone.onclick = function () { ask("이 대화를 영구 삭제합니다. 되돌릴 수 없습니다.", "영구 삭제").then(function (ok) { if (ok) post({ op: "purge", id: it.id }).then(function () { load(); }); }); };
          line.appendChild(back); line.appendChild(gone); tl.appendChild(line);
        });
        empty.hidden = !(r.items || []).length;
      });
    }
    re.onclick = function () { post({ op: "reindex" }).then(function (r) { prog.textContent = r.error || "색인을 다시 만드는 중입니다."; setTimeout(load, 500); }); };
    empty.onclick = function () {
      ask("휴지통의 모든 대화를 영구 삭제합니다. 되돌릴 수 없습니다.", "모두 영구 삭제").then(function (ok) { if (ok) post({ op: "empty_trash" }).then(function () { load(); }); });
    };
    load();
  }

  function closeDrawer() { if (window.matchMedia("(max-width:700px)").matches) $("sidebar").hidden = true; }
  window.OhbubaHistory = { open: selectRow, closeView: closeView, closeDrawer: closeDrawer, refresh: refresh, appendSettingsTools: appendSettingsTools, newChat: newChat, init: init };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init); else init();
})();
