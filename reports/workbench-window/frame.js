// 미리보기 틀 안에서 도는 가짜 작업창(서버·외부 주소 없음). 자료는 모두 가짜다.
(function () {
  var MODE = document.body.dataset.mode || "wide", OPEN = document.body.dataset.open === "1";
  var SVG = "http://www.w3.org/2000/svg";
  var P = {
    search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/>', x: '<path d="M6 6l12 12M18 6L6 18"/>', back: '<path d="M15 5l-7 7 7 7"/>',
    chat: '<path d="M4 5h16v11H9l-5 4z"/>', file: '<path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5"/>', lock: '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
    pencil: '<path d="M4 20l1-4L16.5 4.5a2.1 2.1 0 0 1 3 3L8 19z"/>', go: '<path d="M9 6l6 6-6 6"/>', board: '<rect x="4" y="4" width="16" height="16" rx="2"/><path d="M4 10h16M10 10v10"/>', chevron: '<path d="M6 9l6 6 6-6"/>'
  };
  function ic(n, s) { return '<svg viewBox="0 0 24 24" width="' + (s || 16) + '" height="' + (s || 16) + '" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">' + P[n] + "</svg>"; }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }
  function $(id) { return document.getElementById(id); }

  var ST = { doing: "진행 중", blocked: "막힘", waiting: "기다리는 중", todo: "할 일", done: "끝남" };
  var ORDER = ["doing", "blocked", "waiting", "todo", "done"];
  var CONV = {  // 가짜 대화: 제목은 첫 질문의 앞부분
    c1: { q: "분기 보고서의 표를 정리하고 틀린 합계를 고쳐 줘", day: "12월 24일" },
    c2: { q: "합계가 왜 안 맞는지 확인해 줘", day: "12월 25일" },
    c3: null  // 지워진 대화
  };
  var CARDS = [
    { id: "k1", st: "doing", title: "분기 보고서 정리", next: "표 3의 합계를 원본과 다시 맞춘다", done: 3, total: 5,
      ask: "분기 보고서의 표를 정리하고 틀린 합계를 고쳐 줘. 원본 파일은 건드리지 말고 사본에서 해 줘.",
      crit: ["표의 합계가 원본과 같다", "표 이름이 한 가지 방식으로 적혀 있다", "고친 곳을 한 줄씩 적어 둔다"],
      steps: [["원본 사본 만들기", 1], ["표 이름 통일", 1], ["표 1·2 합계 맞추기", 1], ["표 3 합계 맞추기", 0], ["고친 곳 적기", 0]],
      conv: ["c1", "c2", "c3"], files: ["~/Documents/보고서/분기-3-사본.xlsx", "~/Documents/보고서/고친-곳.md"] },
    { id: "k2", st: "waiting", title: "여행 일정 비교", next: "답장이 오면 가격표에 넣는다", done: 1, total: 4,
      ask: "다음 달 여행 후보 두 곳의 일정과 비용을 비교해 줘.", crit: ["두 곳의 비용이 같은 표에 있다", "이동 시간이 적혀 있다"],
      steps: [["후보 두 곳 정하기", 1], ["가격 문의 보내기", 0], ["표 만들기", 0], ["추천 한 줄", 0]], conv: ["c2"], files: [] },
    { id: "k3", st: "blocked", title: "백업 폴더 정리", next: "정리할 폴더를 사용자가 정해 주어야 한다", done: 0, total: 3,
      ask: "오래된 백업 폴더를 정리해 줘.", crit: ["지운 폴더 목록이 남아 있다"], steps: [["폴더 목록 보기", 0], ["지울 것 고르기", 0], ["지우기", 0]], conv: ["c3"], files: ["~/Backups"] },
    { id: "k4", st: "todo", title: "독서 목록 만들기", next: "읽은 책 열 권을 먼저 적는다", done: 0, total: 2,
      ask: "올해 읽은 책을 목록으로 만들어 줘.", crit: ["책마다 읽은 달이 있다"], steps: [["읽은 책 적기", 0], ["달 붙이기", 0]], conv: [], files: [] },
    { id: "k5", st: "done", title: "가계부 월말 정리", next: "끝났어요", done: 4, total: 4,
      ask: "이번 달 가계부를 항목별로 정리해 줘.", crit: ["항목별 합계가 있다", "지난달과 비교한 줄이 있다"], steps: [["항목 나누기", 1], ["합계", 1], ["지난달 비교", 1], ["한 줄 요약", 1]], conv: ["c1"], files: ["~/Documents/가계부/12월.xlsx"] }
  ];
  var app = $("pv"), wb = $("wb"), stageTitle = $("stage-title"), toast = $("toast"), openId = null;

  function pill(st) { return '<span class="wc-pill st-' + st + '"><span class="tv-dot"></span>' + ST[st] + "</span>"; }
  function prog(c) { var p = c.total ? Math.round(c.done * 100 / c.total) : 0; return '<span class="wc-prog st-' + c.st + '"><span class="bar"><span style="width:' + p + '%"></span></span>' + c.done + "/" + c.total + "</span>"; }

  var filter = "all", query = "";
  function renderList() {
    var groups = ORDER.map(function (st) {
      var cs = CARDS.filter(function (c) { return c.st === st && (filter === "all" || filter === st) && (!query || (c.title + c.next).indexOf(query) >= 0); });
      if (!cs.length) return "";
      return '<div class="tv-group"><div class="tv-ghead st-' + st + '" style="cursor:default"><span class="tv-gic">' + ic("board", 14) + '</span><span class="tv-gname">' + ST[st] + '</span><span class="tv-gcount">' + cs.length + '개</span></div><ul class="tv-list">' +
        cs.map(function (c) {
          return '<li class="tv-li"><button type="button" class="tv-item st-' + c.st + '" data-id="' + c.id + '"><span class="tv-ic">' + ic("board", 16) + '</span><span class="tv-main"><span class="tv-name">' + esc(c.title) + '</span><span class="tv-desc">' + esc(c.next) + '</span></span><span class="tv-side">' + pill(c.st) + prog(c) + "</span></button></li>";
        }).join("") + "</ul></div>";
    }).join("");
    $("list").innerHTML = groups ? '<div class="tv-groups">' + groups + "</div>" : '<p class="tv-empty">맞는 작업카드가 없어요.</p>';
    $("count").textContent = CARDS.filter(function (c) { return (filter === "all" || filter === c.st) && (!query || (c.title + c.next).indexOf(query) >= 0); }).length + "개 보임";
    Array.prototype.forEach.call(document.querySelectorAll("#list .tv-item"), function (b) { b.onclick = function () { openCard(b.dataset.id); }; });
  }
  function chips() {
    var all = [["all", "전체"]].concat(ORDER.map(function (s) { return [s, ST[s]]; }));
    $("chips").innerHTML = '<span class="tv-chips-label">상태</span>' + all.map(function (a) {
      return '<button type="button" class="tv-chip' + (filter === a[0] ? " on" : "") + (a[0] !== "all" ? " tv-st-on" : "") + '" data-f="' + a[0] + '" aria-pressed="' + (filter === a[0]) + '">' + a[1] + "</button>";
    }).join("");
    Array.prototype.forEach.call(document.querySelectorAll("#chips .tv-chip"), function (b) { b.onclick = function () { filter = b.dataset.f; chips(); renderList(); }; });
  }

  function convRow(id) {
    var c = CONV[id];
    if (!c) return '<li class="tv-li"><div class="tv-item gone" role="listitem" aria-disabled="true"><span class="tv-ic" style="--tv-bg:var(--soft);--tv-fg:var(--muted)">' + ic("chat", 16) + '</span><span class="tv-main"><span class="tv-name">(지워진 대화)</span><span class="tv-desc">대화가 지워져 열 수 없어요</span></span></div></li>';
    var t = c.q.length > 20 ? c.q.slice(0, 20) + "…" : c.q;
    return '<li class="tv-li"><button type="button" class="tv-item" data-conv="' + id + '" aria-label="대화 열기: ' + esc(t) + ", " + c.day + '"><span class="tv-ic" style="--tv-bg:var(--tv-blue-bg);--tv-fg:var(--tv-blue-fg)">' + ic("chat", 16) + '</span><span class="tv-main"><span class="tv-name">' + esc(t) + '</span><span class="tv-desc">' + c.day + '</span></span><span class="wc-go">' + ic("go", 16) + "</span></button></li>";
  }
  function openCard(id) {
    var c = CARDS.filter(function (x) { return x.id === id; })[0]; if (!c) return; openId = id;
    var d = $("detail"); d.hidden = false;
    var rel = "";
    if (c.conv.length) rel += '<div class="tv-groups wc-rel"><div class="tv-group"><div class="tv-ghead" style="cursor:default"><span class="tv-gic" style="--tv-bg:var(--tv-blue-bg);--tv-fg:var(--tv-blue-fg)">' + ic("chat", 14) + '</span><span class="tv-gname">대화</span><span class="tv-gcount">' + c.conv.length + '개</span></div><ul class="tv-list">' + c.conv.map(convRow).join("") + "</ul></div></div>";
    if (c.files.length) rel += '<div class="tv-groups wc-rel" style="margin-top:.6rem"><div class="tv-group"><div class="tv-ghead" style="cursor:default"><span class="tv-gic" style="--tv-bg:var(--tv-teal-bg);--tv-fg:var(--tv-teal-fg)">' + ic("file", 14) + '</span><span class="tv-gname">파일</span><span class="tv-gcount">' + c.files.length + '개</span></div><ul class="tv-list">' + c.files.map(function (f) { return '<li class="tv-li"><div class="tv-item" style="cursor:default"><span class="tv-ic" style="--tv-bg:var(--tv-teal-bg);--tv-fg:var(--tv-teal-fg)">' + ic("file", 16) + '</span><span class="tv-main"><span class="tv-name" style="font-weight:400">' + esc(f) + "</span></span></div></li>"; }).join("") + "</ul></div></div>";
    if (!rel) rel = '<p class="wc-help">관련 자료가 아직 없어요.</p>';
    d.innerHTML = '<div class="wc-grip" aria-hidden="true"></div><div class="wc-dhead"><button type="button" class="icon-btn" id="back" aria-label="목록으로">' + ic("back", 18) + "</button><h3>" + esc(c.title) + "</h3>" + pill(c.st) + "</div>" +
      '<section class="wc-sec"><h4>' + ic("lock", 14) + ' 내가 요청한 것 <span class="wc-tag">읽기 전용 · 처음 요청 그대로</span></h4><blockquote class="wc-ask">' + esc(c.ask) + "</blockquote></section>" +
      '<section class="wc-sec"><h4>' + ic("pencil", 14) + ' 끝났다고 볼 기준 <span class="wc-tag edit">고칠 수 있어요</span></h4><ul class="wc-crit" id="crit"></ul>' +
      '<div class="wc-crit-add"><input type="text" id="crit-new" placeholder="기준 한 줄 추가" aria-label="기준 한 줄 추가"><button type="button" id="crit-add">추가</button></div>' +
      '<p class="wc-help">끝났는지 볼 때 이 기준을 씁니다. 처음 요청은 고치지 않고, 기준만 고칩니다.</p></section>' +
      '<section class="wc-sec"><button type="button" class="wc-next">' + esc(c.next) + '</button></section>' +
      '<section class="wc-sec"><h4>단계 ' + c.done + "/" + c.total + '</h4><ul class="wc-items">' + c.steps.map(function (s) { return '<li class="wc-item' + (s[1] ? " done" : "") + '"><span class="box">' + (s[1] ? "✓" : "") + '</span><span class="t">' + esc(s[0]) + "</span></li>"; }).join("") + "</ul></section>" +
      '<section class="wc-sec"><h4>관련 자료</h4>' + rel + "</section>" +
      '<p class="wc-day">12월 25일 · 가짜 자료입니다</p>';
    renderCrit(c);
    $("back").onclick = closeCard;
    $("crit-add").onclick = function () { var v = $("crit-new").value.trim(); if (v) { c.crit.push(v); $("crit-new").value = ""; renderCrit(c); } };
    Array.prototype.forEach.call(d.querySelectorAll("[data-conv]"), function (b) { b.onclick = function () { gotoConv(b.dataset.conv); }; });
  }
  function renderCrit(c) {
    var ul = $("crit"); ul.innerHTML = c.crit.map(function (t, i) { return '<li data-i="' + i + '"><span class="txt" tabindex="0" role="button" aria-label="기준 고치기: ' + esc(t) + '">' + esc(t) + '</span><button type="button" class="rm" aria-label="기준 지우기: ' + esc(t) + '">×</button></li>'; }).join("");
    Array.prototype.forEach.call(ul.querySelectorAll("li"), function (li) {
      var i = +li.dataset.i, txt = li.querySelector(".txt");
      function edit() { var inp = document.createElement("input"); inp.type = "text"; inp.value = c.crit[i]; txt.replaceWith(inp); inp.focus(); var done = function (ok) { if (ok && inp.value.trim()) c.crit[i] = inp.value.trim(); renderCrit(c); }; inp.onblur = function () { done(true); }; inp.onkeydown = function (e) { if (e.key === "Enter") done(true); if (e.key === "Escape") { inp.onblur = null; done(false); } }; }
      txt.onclick = edit; txt.onkeydown = function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); edit(); } };
      li.querySelector(".rm").onclick = function () { c.crit.splice(i, 1); renderCrit(c); };
    });
  }
  function closeCard() { $("detail").hidden = true; openId = null; }
  function gotoConv(id) {  // 누르면 그 대화로 간다(미리보기에서는 가운데 대화창의 제목이 바뀐다)
    var c = CONV[id]; if (!c || !stageTitle) return;
    stageTitle.textContent = c.q; $("stage-day").textContent = c.day;
    toast.textContent = "그 대화로 이동했어요: " + (c.q.length > 20 ? c.q.slice(0, 20) + "…" : c.q); toast.hidden = false; clearTimeout(gotoConv.t); gotoConv.t = setTimeout(function () { toast.hidden = true; }, 2600);
    if (MODE === "wide" && innerWidth <= 700) { wb.hidden = true; }  // 좁은 화면은 시트를 닫고 대화창이 보인다
  }

  // ---- 폭 조절 손잡이 ----
  var grip = $("grip"), MIN_W = 300, STAGE_MIN = 360;
  function defaultW() { return Math.min(720, innerWidth * 0.6); }
  function maxW() { return Math.max(MIN_W, app.clientWidth - STAGE_MIN); }
  function curW() { return wb.getBoundingClientRect().width; }
  function readout() { var w = Math.round(curW()), s = app.clientWidth - w; $("readout").textContent = "작업창 " + w + "px · 대화창 " + s + "px(최소 360px)"; if (grip) { grip.setAttribute("aria-valuenow", String(w)); grip.setAttribute("aria-valuemax", String(Math.round(maxW()))); } }
  function setW(w) { w = Math.round(Math.max(MIN_W, Math.min(maxW(), w))); wb.style.setProperty("--wb-w", w + "px"); readout(); }
  if (grip && MODE === "wide") {
    grip.setAttribute("aria-valuemin", String(MIN_W));
    grip.addEventListener("pointerdown", function (e) { grip.setPointerCapture(e.pointerId); grip.classList.add("drag"); e.preventDefault(); });
    grip.addEventListener("pointermove", function (e) { if (grip.hasPointerCapture(e.pointerId)) setW(app.getBoundingClientRect().right - e.clientX); });
    grip.addEventListener("pointerup", function (e) { grip.releasePointerCapture(e.pointerId); grip.classList.remove("drag"); });
    grip.addEventListener("dblclick", function () { wb.style.removeProperty("--wb-w"); setW(defaultW()); wb.style.removeProperty("--wb-w"); readout(); });
    grip.addEventListener("keydown", function (e) {
      var step = e.shiftKey ? 64 : 16, w = curW();
      if (e.key === "ArrowLeft") setW(w + step); else if (e.key === "ArrowRight") setW(w - step);
      else if (e.key === "Home") setW(MIN_W); else if (e.key === "End") setW(maxW()); else return;
      e.preventDefault();
    });
    addEventListener("resize", function () { if (wb.style.getPropertyValue("--wb-w")) setW(curW()); readout(); });
  }
  if (grip && MODE !== "wide") grip.remove();
  $("q").oninput = function () { query = this.value.trim(); renderList(); };
  chips(); renderList(); readout();
  if (OPEN) openCard("k1");
})();
