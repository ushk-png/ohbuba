"use strict";
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var chat = $("chat"), input = $("input"), items = {}, lastSeq = 0, local = true, es = null;
  var prefs = { theme: "system", font: "normal", enter: true };
  var COMMANDS = [["/정리", "대화 원문을 비웁니다"], ["/검토", "검토합니다"], ["/상태", "현재 상태"],
                  ["/프로필", "프로필을 보거나 바꿉니다"], ["/지시", "지시를 추가합니다"]];

  function loadPrefs() {
    try { var raw = localStorage.getItem("ohbuba.prefs"); if (raw) Object.assign(prefs, JSON.parse(raw)); } catch (e) { /* 저장이 막히면 기본값 */ }
    applyPrefs();
  }
  function savePrefs() { try { localStorage.setItem("ohbuba.prefs", JSON.stringify(prefs)); } catch (e) { /* 무시 */ } }
  function applyPrefs() {
    document.body.className = "theme-" + prefs.theme + " font-" + prefs.font;
    $("set-theme").value = prefs.theme; $("set-font").value = prefs.font; $("set-enter").checked = prefs.enter;
  }

  function api(path, body) {
    return fetch(path, body === undefined ? { credentials: "same-origin" } : {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
    }).then(function (r) { return r.json().then(function (j) { j.httpStatus = r.status; return j; }); });
  }
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }
  function scrollDown() { chat.scrollTop = chat.scrollHeight; }

  function render(item) {
    var node;
    if (item.type === "user") { node = el("div", "msg me", item.text); }
    else if (item.type === "assistant") {
      node = el("div", "msg bot");
      var body = el("div", "body"); body.innerHTML = item.html;  // 서버가 이스케이프해 만든 HTML만 들어온다
      node.appendChild(body);
      if (item.status) node.appendChild(el("span", "status", item.status));
    } else if (item.type === "notice") { node = el("div", "notice " + (item.level || "info"), item.text); }
    else if (item.type === "card") { node = renderCard(item); }
    else return;
    node.dataset.seq = item.seq; items[item.seq] = { item: item, node: node };
    chat.appendChild(node); scrollDown();
  }

  function renderCard(c) {
    var node = el("div", "card " + (c.risk === "high" ? "high" : ""));
    node.appendChild(el("h3", "", "승인 요청 · " + c.title));
    node.appendChild(el("pre", "", c.command_text));
    node.appendChild(el("div", "meta", "예상 영향: " + c.impact + " · 되돌릴 수 있나: " + c.reversible));
    (c.reasons || []).forEach(function (r) { node.appendChild(el("div", "meta", "이유: " + r)); });
    if (c.dry_run) node.appendChild(el("pre", "", c.dry_run));
    node.appendChild(el("div", "meta", "확인 코드(해시) " + c.hash_prefix));
    var slot = el("div", "slot"); node.appendChild(slot); fillCard(node, c); return node;
  }

  function fillCard(node, c) {
    var slot = node.querySelector(".slot"); slot.textContent = "";
    if (c.state !== "pending") {
      var label = { approved: "승인됨", denied: "거절됨", expired: "만료됨(다시 요청하세요)", used: "처리됨" }[c.state] || c.state;
      slot.appendChild(el("div", "done", label)); return;
    }
    var left = Math.max(0, Math.round(c.expires_at - Date.now() / 1000));
    slot.appendChild(el("div", "meta", Math.ceil(left / 60) + "분 남음"));
    if (!c.can_approve) {
      slot.appendChild(el("div", "blocked", c.blocked_reason || "컴퓨터에서 승인"));
      var dis = el("button", "", "컴퓨터에서 승인"); dis.disabled = true; slot.appendChild(dis); return;
    }
    var confirmInput = null;
    if (c.confirm_chars) {
      var lab = el("label", "meta", "해시 앞 " + c.confirm_chars + "자 입력"); confirmInput = el("input"); confirmInput.maxLength = 16;
      confirmInput.autocomplete = "off"; lab.appendChild(confirmInput); slot.appendChild(lab);
    }
    var actions = el("div", "actions");
    var no = el("button", "", "거절"), yes = el("button", "ok", "승인");
    no.onclick = function () { decide(c, false, ""); };
    yes.onclick = function () { decide(c, true, confirmInput ? confirmInput.value : ""); };
    actions.appendChild(no); actions.appendChild(yes); slot.appendChild(actions);
  }

  function decide(c, approved, confirm) {
    api("/approve", { card_id: c.card_id, approved: approved, confirm: confirm }).then(function (r) {
      if (r.result === "approved" || r.result === "denied" || r.result === "expired" || r.result === "used") return;
      var entry = items[c.seq]; if (entry) { var s = entry.node.querySelector(".slot"); s.appendChild(el("div", "blocked", r.message || r.error || r.result)); }
    });
  }

  function applyUpdate(u) {
    var entry = items[u.seq]; if (!entry) return;
    Object.assign(entry.item, u);
    if (entry.item.type === "card") fillCard(entry.node, entry.item);
  }

  function connect() {
    es = new EventSource("/events?after=" + lastSeq);
    es.addEventListener("item", function (e) { var d = JSON.parse(e.data); lastSeq = Math.max(lastSeq, d.seq); if (!items[d.seq]) render(d); });
    es.addEventListener("update", function (e) { var d = JSON.parse(e.data); lastSeq = Math.max(lastSeq, +e.lastEventId || 0); applyUpdate(d); });
    es.addEventListener("progress", function (e) { var d = JSON.parse(e.data); lastSeq = Math.max(lastSeq, d.seq); setProgress(d.text); });
  }
  var progressNode = null;
  function setProgress(text) {
    if (!progressNode) { progressNode = el("div", "notice"); chat.appendChild(progressNode); }
    progressNode.textContent = text; chat.appendChild(progressNode); scrollDown();
    setTimeout(function () { if (progressNode && progressNode.textContent === text) { progressNode.remove(); progressNode = null; } }, 6000);
  }

  var staged = [], attachInfo = null;
  function renderChips() {
    var box = $("chips"); box.textContent = "";
    staged.forEach(function (f) {
      var chip = el("span", "chip", f.name + " "); var x = el("button", "chip-x", "×"); x.type = "button"; x.setAttribute("aria-label", f.name + " 빼기");
      x.onclick = function () { staged = staged.filter(function (s) { return s !== f; }); api("/unstage", { id: f.id }); renderChips(); };
      chip.appendChild(x); box.appendChild(chip);
    });
  }
  function upload(file) {
    var info = attachInfo || {};
    if (staged.length >= (info.max_files || 5)) { setProgress("한 메시지에 파일은 " + (info.max_files || 5) + "개까지입니다."); return; }
    if (info.max_file_mb && file.size > info.max_file_mb * 1024 * 1024) { setProgress("파일이 너무 큽니다(최대 " + info.max_file_mb + "MB): " + file.name); return; }
    fetch("/upload", { method: "POST", credentials: "same-origin", headers: { "X-File-Name": encodeURIComponent(file.name || "image.png") }, body: file })
      .then(function (r) { return r.json(); })
      .then(function (r) { if (r.error) { setProgress(r.error); return; } staged.push(r); renderChips(); })
      .catch(function () { setProgress("파일을 올리지 못했습니다."); });
  }
  function send() {
    var text = input.value.trim(); if (!text && !staged.length) return;
    var ids = staged.map(function (s) { return s.id; });
    input.value = ""; staged = []; renderChips(); autosize(); hideSlash();
    api(text.charAt(0) === "/" ? "/command" : "/message", { text: text, attachments: ids }).then(function (r) {
      if (r.error) setProgress(r.error);
    });
  }
  function loadAttachInfo() {
    api("/api/state").then(function (s) {
      attachInfo = s.attachments || null;
      if (attachInfo) $("attach-info").textContent = attachInfo.enabled
        ? "첨부: " + attachInfo.allowed.join(", ") + " · 파일당 " + attachInfo.max_file_mb + "MB, 한 메시지 " + attachInfo.max_files + "개 · " + attachInfo.keep_days + "일 보관. 첨부 내용은 모델 제공자(xAI)로 전달됩니다. 바꾸는 것은 이 컴퓨터의 config.yaml에서만."
        : "첨부: 꺼져 있습니다.";
      $("btn-attach").disabled = !(attachInfo && attachInfo.enabled);
    });
  }
  loadAttachInfo();
  $("btn-attach").onclick = function () { $("file-input").click(); };
  $("file-input").onchange = function (e) { Array.prototype.forEach.call(e.target.files, upload); e.target.value = ""; };
  document.addEventListener("dragover", function (e) { e.preventDefault(); });
  document.addEventListener("drop", function (e) {
    e.preventDefault(); if (e.dataTransfer && e.dataTransfer.files) Array.prototype.forEach.call(e.dataTransfer.files, upload);
  });
  input.addEventListener("paste", function (e) {
    var items = (e.clipboardData && e.clipboardData.files) || [];
    if (items.length) { e.preventDefault(); Array.prototype.forEach.call(items, upload); }
  });
  function autosize() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 160) + "px"; }
  function hideSlash() { $("slash").hidden = true; }
  function showSlash() {
    var v = input.value; if (v.charAt(0) !== "/" || v.indexOf(" ") >= 0) { hideSlash(); return; }
    var box = $("slash"); box.textContent = ""; box.hidden = false;
    COMMANDS.filter(function (c) { return c[0].indexOf(v) === 0; }).forEach(function (c) {
      var b = el("button", "", c[0] + "  " + c[1]); b.onclick = function () { input.value = c[0] + " "; hideSlash(); input.focus(); }; box.appendChild(b);
    });
    if (!box.children.length) hideSlash();
  }

  function refreshStatus() {
    if ($("panel-status").hidden) return;
    api("/api/state").then(function (s) {
      var body = $("status-body"); body.textContent = ""; var dl = el("dl");
      function row(k, v) { dl.appendChild(el("dt", "", k)); dl.appendChild(el("dd", "", v)); }
      row("현재 목표", s.goal || "없음");
      row("남은 단계", (s.remaining_steps || []).join(" → ") || "없음");
      row("최근 결정", (s.decisions || []).join(" / ") || "없음");
      row("오늘 환산 비용", s.spend_usd == null ? "상한 미적용" : "$" + s.spend_usd.toFixed(2) + " / $" + s.daily_cap_usd.toFixed(2));
      var pct = s.context_pct; var ctx = el("dd", pct != null && pct >= 70 ? "warn" : "", pct == null ? "알 수 없음" : pct + "%");
      dl.appendChild(el("dt", "", "맥락 사용률")); dl.appendChild(ctx);
      row("프로필·모델", (s.profile || "?") + " · " + (s.model || "?"));
      row("작업", (s.queue && s.queue.running ? "진행 중" : "대기 중") + " · 대기열 " + (s.queue ? s.queue.waiting : 0));
      row("승인 대기 카드", (s.pending_cards || []).map(function (c) { return c.title; }).join(", ") || "없음");
      row("채널", Object.keys(s.channels || {}).map(function (k) { return k + ": " + s.channels[k]; }).join(", ") || "-");
      row("최근 경고·오류", (s.warnings || []).join(" / ") || "없음");
      body.appendChild(dl); $("btn-stop").disabled = !(s.queue && s.queue.running);
    });
  }

  function toggle(id) {
    var p = $(id); var open = p.hidden; $("panel-status").hidden = true; $("panel-settings").hidden = true; p.hidden = !open;
    if (id === "panel-status") refreshStatus();
  }

  function init() {
    loadPrefs();
    api("/api/history").then(function (h) {
      if (h.error) { chat.appendChild(el("div", "notice error", h.error)); return; }
      h.items.forEach(render); lastSeq = h.last_seq; connect();
      if (!h.local) { $("btn-conn").disabled = true; $("conn-info").textContent = "연결 설정은 이 컴퓨터에서 변경하세요."; }
    });
    input.addEventListener("input", function () { autosize(); showSlash(); });
    input.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey && prefs.enter && !e.isComposing && matchMedia("(min-width:701px)").matches) { e.preventDefault(); send(); }
    });
    $("btn-send").onclick = send;
    $("btn-status").onclick = function () { toggle("panel-status"); };
    $("btn-settings").onclick = function () { toggle("panel-settings"); };
    Array.prototype.forEach.call(document.querySelectorAll("[data-close]"), function (b) { b.onclick = function () { $(b.dataset.close).hidden = true; }; });
    $("btn-stop").onclick = function () { api("/stop", {}); };
    $("btn-new").onclick = function () { api("/settings", { new: true }); };
    $("set-profile").onchange = function () { api("/settings", { profile: $("set-profile").value }); };
    $("set-theme").onchange = function () { prefs.theme = $("set-theme").value; savePrefs(); applyPrefs(); };
    $("set-font").onchange = function () { prefs.font = $("set-font").value; savePrefs(); applyPrefs(); };
    $("set-enter").onchange = function () { prefs.enter = $("set-enter").checked; savePrefs(); };
    $("btn-conn").onclick = function () {
      api("/api/connections").then(function (r) {
        var body = $("conn-body"); body.hidden = false;
        body.textContent = r.error ? r.error : JSON.stringify(r, null, 2);
      });
    };
    chat.addEventListener("click", function (e) {  // 코드 블록 복사
      var b = e.target; if (!b.classList || !b.classList.contains("copy")) return;
      var code = b.parentNode.querySelector("code").textContent;
      if (navigator.clipboard) navigator.clipboard.writeText(code).then(function () { b.textContent = "복사됨"; setTimeout(function () { b.textContent = "복사"; }, 1500); });
    });
    setInterval(refreshStatus, 3000);  // 상태 화면은 열려 있을 때만 갱신한다
  }
  init();
})();
