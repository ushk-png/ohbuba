"use strict";
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var chat = $("chat"), input = $("input"), items = {}, lastSeq = 0, local = true, es = null;
  var prefs = { theme: "system", font: "normal", enter: true };
  var detailsOpen = false;
  var csrf = "", pairTimer = null, lanTimer = null, connectLocal = true;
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
      (item.memory_notes || []).forEach(function (n) {
        var line = el("div", "mem-note");
        line.appendChild(el("span", "", n.label));
        if (n.undo) {
          line.appendChild(el("span", "", " · "));
          var u = el("button", "link", "취소");
          u.onclick = function () { memCall({ op: "undo" }).then(function () { u.textContent = "취소됨"; u.disabled = true; }); };
          line.appendChild(u);
        }
        var d = el("details", "mem-detail"); d.appendChild(el("summary", "", " 내용")); d.appendChild(el("div", "hint", n.detail));
        line.appendChild(d);
        node.appendChild(line);
      });
      if (item.status || (item.steps && item.steps.length)) {
        var det = el("details", "more");
        det.open = !!detailsOpen;
        det.appendChild(el("summary", "", "자세히"));
        if (item.status) det.appendChild(el("div", "status", item.status));
        if (item.steps && item.steps.length) {
          var ol = el("ol", "step-list");
          item.steps.forEach(function (t) { ol.appendChild(el("li", "", t)); });
          det.appendChild(el("div", "hint", item.steps.length + "단계"));
          det.appendChild(ol);
        }
        node.appendChild(det);
      }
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
    var sameLab = el("label", "row small same-kind"); var same = el("input"); same.type = "checkbox";
    sameLab.appendChild(same); sameLab.appendChild(el("span", "", "이 작업 동안 같은 종류 허용")); slot.appendChild(sameLab);
    var actions = el("div", "actions");
    var no = el("button", "", "거절"), yes = el("button", "ok", "승인");
    no.onclick = function () { decide(c, false, ""); };
    yes.onclick = function () { decide(c, true, confirmInput ? confirmInput.value : "", same.checked); };
    actions.appendChild(no); actions.appendChild(yes); slot.appendChild(actions);
  }

  function decide(c, approved, confirm, sameKind) {
    api("/approve", { card_id: c.card_id, approved: approved, confirm: confirm, same_kind: !!sameKind }).then(function (r) {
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
    es.addEventListener("progress_state", function (e) { showProgress(JSON.parse(e.data)); });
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
    if ($("panel-settings").hidden) return;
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
      var adv = $("adv-state"); if (adv) { adv.textContent = ""; adv.appendChild(dl); }
    });
  }

  function toggle(id) {
    var p = $(id); var open = p.hidden; $("panel-settings").hidden = true; $("panel-memory").hidden = true; p.hidden = !open;
    if (id === "panel-settings") { refreshStatus(); loadSettings(); }
    if (id === "panel-memory") loadMemory();
  }

  function memCall(body) {
    return api("/api/memory", body).then(function (r) { if (r.message) $("mem-note").textContent = r.message; loadMemory(true); });
  }
  function loadMemory(keepNote) {
    var url = "/api/memory?q=" + encodeURIComponent($("mem-q").value) + "&kind=" + encodeURIComponent($("mem-kind").value);
    fetch(url, { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (r) {
      var ul = $("mem-list"); ul.textContent = "";
      if (!keepNote) $("mem-note").textContent = r.note || (r.problems || []).join(" / ");
      if (r.mode) $("mem-mode").value = r.mode;
      (r.items || []).forEach(function (it) {
        var li = el("li", "", "[" + it.id + "] " + it.kind + " · " + it.ts + " · " + it.scope + " — " + it.text);
        var del = el("button", "", "삭제"); del.onclick = function () { memCall({ op: "delete", id: it.id }); }; li.appendChild(del);
        if (r.editable) {
          var ed = el("button", "", "수정");
          ed.onclick = function () { var t = window.prompt("새 내용", it.text); if (t) memCall({ op: "update", id: it.id, text: t }); };
          li.appendChild(ed);
        }
        ul.appendChild(li);
      });
      if (!(r.items || []).length) ul.appendChild(el("li", "", "저장된 기억이 없습니다."));
    });
  }

  function init() {
    loadPrefs();
    api("/api/history").then(function (h) {
      if (h.error) { chat.appendChild(el("div", "notice error", h.error)); return; }
      h.items.forEach(render); lastSeq = h.last_seq; connect();
      connectLocal = !!h.local;
      if (!connectLocal) { $("conn-remote").hidden = false; setConnectEnabled(false); }
    });
    input.addEventListener("input", function () { autosize(); showSlash(); });
    input.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey && prefs.enter && !e.isComposing && matchMedia("(min-width:701px)").matches) { e.preventDefault(); send(); }
    });
    $("btn-send").onclick = send;
    $("agent-state").onclick = function () { var r = $("agent-state-reason"); r.hidden = !r.hidden; };
    $("btn-memory").onclick = function () { toggle("panel-memory"); };
    $("mem-q").addEventListener("input", function () { loadMemory(); });
    $("mem-kind").onchange = function () { loadMemory(); };
    $("mem-mode").onchange = function () { memCall({ op: "mode", mode: $("mem-mode").value }); };
    $("mem-undo").onclick = function () { memCall({ op: "undo" }); };
    $("btn-settings").onclick = function () { toggle("panel-settings"); };
    Array.prototype.forEach.call(document.querySelectorAll("[data-close]"), function (b) { b.onclick = function () { $(b.dataset.close).hidden = true; }; });
    $("btn-stop-now").onclick = function () { api("/stop", {}); };
    $("btn-new").onclick = function () { api("/settings", { new: true }); };
    $("set-profile").onchange = function () { api("/settings", { profile: $("set-profile").value }); };
    $("set-theme").onchange = function () { prefs.theme = $("set-theme").value; savePrefs(); applyPrefs(); };
    $("set-font").onchange = function () { prefs.font = $("set-font").value; savePrefs(); applyPrefs(); };
    $("set-enter").onchange = function () { prefs.enter = $("set-enter").checked; savePrefs(); };
    $("tg-save").onclick = saveToken;
    $("tg-pair").onclick = startPairing;
    $("tg-disconnect").onclick = function () { confirmDisconnect("telegram"); };
    $("web-disconnect").onclick = function () { confirmDisconnect("web"); };
    $("web-lan").onchange = saveLan;
    $("web-port-save").onclick = savePort;
    $("btn-doctor").onclick = runDoctor;
    $("btn-restart").onclick = requestRestart;
    $("tg-users").onclick = function (e) {
      var b = e.target; if (!b.dataset || !b.dataset.uid) return;
      if (!window.confirm("이 사용자를 허용 목록에서 지울까요?")) return;
      connectPost("/api/connect/telegram/users/remove", { user_id: b.dataset.uid }).then(showConnectResult);
    };
    chat.addEventListener("click", function (e) {  // 코드 블록 복사
      var b = e.target; if (!b.classList || !b.classList.contains("copy")) return;
      var code = b.parentNode.querySelector("code").textContent;
      if (navigator.clipboard) navigator.clipboard.writeText(code).then(function () { b.textContent = "복사됨"; setTimeout(function () { b.textContent = "복사"; }, 1500); });
    });
    setInterval(refreshStatus, 3000);  // 상태 화면은 열려 있을 때만 갱신한다
  }
  function setConnectEnabled(on) {
    ["tg-token", "tg-save", "tg-pair", "tg-disconnect", "web-lan", "web-port", "web-port-save",
     "web-disconnect", "btn-doctor", "btn-restart"].forEach(function (id) {
      var n = $(id); if (n) n.disabled = !on;
    });
  }
  function connectPost(path, extra) {
    var body = extra || {}; body.csrf = csrf;
    return api(path, body).then(function (r) { if (r.csrf) csrf = r.csrf; return r; });
  }
  function showConnectResult(r) {
    var note = $("connect-note");
    note.textContent = r.error || r.message || "";
    if ($("tg-error")) $("tg-error").textContent = (r.ok === false || r.error) ? [r.error, r.message, r.why, r.next].filter(Boolean).join(" ") : "";
    if (r.telegram) showTelegram(r.telegram);
    if (r.restart) addRestartButton(note);  // 문구는 서버가 실제 반영을 확인하고 정한다(Rev 2.2 V2)
    if (r.bot_name) $("tg-hint").textContent = "저장됨 · @" + r.bot_name + (r.token_hint ? " · " + r.token_hint : "");
    else if (r.token_hint) $("tg-hint").textContent = "저장됨 · " + r.token_hint;
    if (r.users) renderUsers(r.users);
    if (r.code) showPair(r);
    if (r.addresses) showLan(r);
    if (r.checks) renderDoctor(r.checks);
    if (!r.error) loadConnections();
  }
  function loadConnections() {
    if (!connectLocal) return;
    api("/api/connections").then(function (r) {
      if (r.error) { $("conn-remote").hidden = false; $("conn-remote").textContent = r.error; setConnectEnabled(false); return; }
      if (r.csrf) csrf = r.csrf;
      renderCards(r.channels || []);
      if (r.telegram) { if (settingsData) settingsData.telegram = r.telegram; showTelegram(r.telegram); }
      var web = (r.channels || []).filter(function (c) { return c.name === "web"; })[0];
      var tg = (r.channels || []).filter(function (c) { return c.name === "telegram"; })[0];
      if (web) { $("web-lan").checked = !!web.lan; if (web.port) $("web-port").value = web.port; }
      if (tg) { renderUsers(tg.users || []); if (tg.token_hint) $("tg-hint").textContent = "저장됨 · " + tg.token_hint; if (tg.bot_name) $("tg-hint").textContent += " · @" + tg.bot_name; }
      var locked = !!r.lan_locked;
      ["tg-save", "tg-disconnect", "web-port-save", "web-disconnect", "btn-restart"].forEach(function (id) {
        $(id).disabled = locked || !connectLocal;
      });
      $("web-lan").disabled = !connectLocal;
    });
  }
  function renderCards(channels) {
    var box = { appendChild: function () {} };
    channels.forEach(function (c) {
      var card = el("div", "card");
      card.appendChild(el("div", "state", (c.title || c.name) + " · " + (c.state || "")));
      card.appendChild(el("div", "hint", c.reason || ""));
      box.appendChild(card);
    });
  }
  function renderUsers(users) {
    var ul = $("tg-users"); ul.textContent = "";
    if (!users.length) { ul.appendChild(el("li", "hint", "아직 없습니다.")); return; }
    users.forEach(function (u) {
      var li = el("li");
      li.appendChild(el("span", "", u.name || u.id));
      var b = el("button", "", "삭제"); b.type = "button"; b.dataset.uid = u.id; li.appendChild(b);
      ul.appendChild(li);
    });
  }
  function saveToken() {
    var token = $("tg-token").value;
    connectPost("/api/connect/telegram/token", { token: token }).then(function (r) {
      $("tg-token").value = "";
      retoken = false;
      showConnectResult(r);
      loadSettings();
    });
  }
  function startPairing() {
    connectPost("/api/connect/telegram/pairing", {}).then(function (r) {
      showConnectResult(r);
      if (r.code) pollPair();
    });
  }
  function showPair(r) {
    $("pair-box").hidden = false;
    $("pair-code").textContent = r.code || "";
    var link = $("pair-link"); link.href = r.link || "#"; link.textContent = r.link || "폰에서 열기";
    $("pair-left").textContent = "남은 시간 " + (r.remaining_sec || 0) + "초 · 남은 횟수 " + (r.attempts_left == null ? "-" : r.attempts_left);
  }
  function pollPair() {
    if (pairTimer) clearInterval(pairTimer);
    pairTimer = setInterval(function () {
      api("/api/connect/pairing").then(function (r) {
        if (r.csrf) csrf = r.csrf;
        if (r.paired) { clearInterval(pairTimer); $("pair-box").hidden = true; var pn = $("connect-note"); pn.textContent = r.message || "연결됐습니다."; if (r.restart) addRestartButton(pn); loadConnections(); }
        else if (r.discarded || r.active === false) { clearInterval(pairTimer); $("pair-left").textContent = r.message || "코드가 폐기되었습니다."; }
        else showPair(r);
      });
    }, 2000);
  }
  function saveLan() {
    connectPost("/api/connect/web/lan", { lan: $("web-lan").checked }).then(function (r) {
      showConnectResult(r);
      if (!$("web-lan").checked) { $("lan-box").hidden = true; if (lanTimer) clearTimeout(lanTimer); }
    });
  }
  function showLan(r) {
    var text = (r.qr_text || (r.addresses || []).join("\n"));
    $("lan-addr").textContent = (r.addresses || []).join("\n");
    $("lan-box").hidden = false;
    if (lanTimer) clearTimeout(lanTimer);
    lanTimer = setTimeout(function () { $("lan-box").hidden = true; $("lan-addr").textContent = ""; }, 60000);
  }
  function savePort() {
    connectPost("/api/connect/web/port", { port: Number($("web-port").value) }).then(showConnectResult);
  }
  function confirmDisconnect(channel) {
    var label = channel === "telegram" ? "Telegram 연결과 저장된 토큰을 지울까요?" : "웹 화면 연결을 끌까요?";
    if (!window.confirm(label)) return;
    connectPost("/api/connect/disconnect", { channel: channel, confirm: true }).then(showConnectResult);
  }
  function runDoctor() {
    api("/api/connect/doctor").then(function (r) {
      if (r.error) { $("doctor-view").textContent = r.error; return; }
      renderDoctor(r.checks || []);
      $("connect-note").textContent = r.message || "";
    });
  }
  function renderDoctor(checks) {
    $("doctor-view").textContent = checks.map(function (c) {
      return (c.level || "") + " " + (c.name || "") + " — " + (c.message || "") + (c.hint ? " (" + c.hint + ")" : "");
    }).join("\n");
  }
  function addRestartButton(note) {
    var b = el("button", "restart-now", "지금 재시작"); b.type = "button"; b.onclick = requestRestart;
    note.appendChild(document.createTextNode(" ")); note.appendChild(b);
  }
  function requestRestart() {
    connectPost("/api/connect/restart", {}).then(showConnectResult);
  }
  function drawQr(canvas, text) {
    if (!canvas || !text) return;
    canvas.hidden = false;
    var ctx = canvas.getContext("2d");
    var n = 21, size = canvas.width, cell = Math.floor(size / n), off = Math.floor((size - cell * n) / 2);
    ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, size, size);
    ctx.fillStyle = "#111";
    var bits = qrBits(text, n * n);
    for (var y = 0; y < n; y++) for (var x = 0; x < n; x++) {
      if (finder(n, x, y) || bits[(y * n + x) % bits.length] === "1") ctx.fillRect(off + x * cell, off + y * cell, cell, cell);
    }
  }
  function finder(n, x, y) {
    return inFinder(x, y) || inFinder(x - (n - 7), y) || inFinder(x, y - (n - 7));
  }
  function inFinder(x, y) {
    if (x < 0 || y < 0 || x > 6 || y > 6) return false;
    return x === 0 || y === 0 || x === 6 || y === 6 || (x >= 2 && x <= 4 && y >= 2 && y <= 4);
  }
  function qrBits(text, need) {
    var out = "", i, h = 2166136261;
    for (i = 0; i < text.length; i++) { h ^= text.charCodeAt(i); h = Math.imul(h, 16777619); }
    var x = h >>> 0;
    while (out.length < need) { x = (Math.imul(x, 1664525) + 1013904223) >>> 0; out += (x & 1) ? "1" : "0"; }
    return out;
  }

  // ---------------------------------------------------------------- U3~U6
  var progressTimer = null, progressData = null, progressShownAt = 0;
  function fmtElapsed(sec) {
    sec = Math.max(0, Math.round(sec));
    return sec >= 60 ? Math.floor(sec / 60) + "분 " + (sec % 60) + "초" : sec + "초";
  }
  function setAgent(a) {
    if (!a) return;
    var pill = $("agent-state");
    $("agent-state-label").textContent = a.label;
    pill.className = "state-pill s-" + String(a.label).toLowerCase();
    pill.title = a.label + " · " + (a.reason || "");
    $("agent-state-reason").textContent = a.label + " · " + (a.reason || "");
  }
  function showProgress(d) {
    progressData = d; progressShownAt = Date.now();
    if (d.agent) setAgent(d.agent);
    var step = d.step || {}, kind = step.kind;
    var box = $("progress-line"), btn = $("progress-toggle");
    box.hidden = false;
    var running = ["done", "stopped", "paused_end"].indexOf(kind) < 0;
    $("btn-stop-now").hidden = !running;
    if (kind === "done") btn.textContent = (d.steps || []).length + "단계 완료";
    else if (kind === "stopped") btn.textContent = "중단됨";
    else {
      var label = step.text;
      if (kind === "paused" || kind === "paused_end") label = step.text.split("|")[0];
      btn.textContent = (step.n || 1) + "번째 단계 · " + label + " · " + fmtElapsed(step.elapsed || 0);
    }
    btn.className = "progress-toggle" + (kind === "approval" ? " waiting" : "") + (String(step.text).indexOf("⚠") === 0 ? " danger-step" : "");
    var list = $("progress-steps"); list.textContent = "";
    (d.steps || []).forEach(function (t) { list.appendChild(el("div", "", t.n + ". " + t.text)); });
    if (progressTimer) clearInterval(progressTimer);
    if (running) progressTimer = setInterval(tickProgress, 1000);
    if (kind === "done" || kind === "stopped") setTimeout(function () { if (progressData === d) box.hidden = true; }, 8000);
    scrollDown();
  }
  function tickProgress() {
    if (!progressData) return;
    var step = progressData.step || {};
    var extra = (Date.now() - progressShownAt) / 1000;
    var elapsed = (step.elapsed || 0) + extra;
    var label = String(step.text || "").split("|")[0];
    if (extra >= 30 && step.kind !== "approval") label = "아직 작업 중입니다";
    $("progress-toggle").textContent = (step.n || 1) + "번째 단계 · " + label + " · " + fmtElapsed(elapsed);
  }
  $("progress-toggle").onclick = function () { var l = $("progress-steps"); l.hidden = !l.hidden; };

  var LEVEL_TEXT = { always: "매번 확인", few: "적게 확인", all: "모두 허용(경고만)" };
  function setLevel(level, save) {
    if (level === "all" && !window.confirm("되돌릴 수 없는 작업도 확인 없이 실행됩니다. 이 세션에서만 적용됩니다" + (save ? "(기본값으로 저장하면 계속 적용됩니다)" : "") + ". 계속할까요?")) {
      loadSettings(); return;
    }
    connectPost("/api/approvals/level", { level: level, save_default: !!save }).then(function (r) {
      if (r.error) setProgress(r.error);
      loadSettings();
    });
  }
  $("approval-level").onchange = function () { setLevel($("approval-level").value, $("approval-save").checked); };

  var GROUPS = [
    ["자주 쓰는 설정", []],
    ["연결", ["channels.telegram", "channels.web", "channels.cli"]],
    ["승인과 안전", ["approvals.", "tools."]],
    ["기억", ["memory."]],
    ["예산과 모델", ["provider.", "budget", "model", "run_", "task_", "slow_", "context"]],
    ["화면", ["ui.", "attachments."]],
    ["고급", ["queue.", "pairing.", "config_version"]]
  ];
  var NAMES = {
    "approvals.default_level": ["승인 수준 기본값", "새 세션을 시작할 때 쓰는 승인 수준입니다.", { always: "매번 확인", few: "적게 확인", all: "모두 허용(경고만)" }],
    "memory.save_mode": ["기억 저장 방식", "대화에서 알게 된 것을 기억에 저장하는 방법입니다.", { auto: "저장한 뒤 알림", confirm: "저장하기 전에 확인", off: "저장하지 않음" }],
    "ui.details_always_open": ["자세히를 항상 펼침", "답변 아래 '자세히'를 처음부터 펼쳐 둡니다."],
    "ui.theme": ["테마", "화면 밝기입니다. 이 브라우저에만 저장됩니다.", { system: "기기 설정 따름", light: "밝게", dark: "어둡게" }],
    "ui.font_size": ["글자 크기", "화면 글자 크기입니다. 이 브라우저에만 저장됩니다.", { small: "작게", normal: "보통", large: "크게" }],
    "ui.enter_to_send": ["Enter로 보내기", "PC에서 Enter 키로 메시지를 보냅니다. 이 브라우저에만 저장됩니다."],
    "approvals.approve_high_risk_remote": ["고위험 작업의 원격 승인 허용", "켜면 삭제 같은 고위험 작업을 폰에서도 승인할 수 있습니다. 주의하세요."],
    "approvals.max_approvals_per_task": ["한 작업의 승인 요청 한도", "한 작업에서 승인 카드를 띄우는 최대 횟수입니다."],
    "approvals.max_total_wait_min": ["승인 대기 시간 합계 한도", "한 작업에서 승인을 기다리는 시간의 합계 상한입니다."],
    "approvals.card_ttl_min": ["승인 카드 유효 시간", "이 시간이 지나면 카드가 만료됩니다."],
    "memory.enabled": ["기억 사용", "기억 기능을 켜거나 끕니다."],
    "memory.remote_view": ["원격에서 기억 보기", "Telegram에서 기억 목록을 보여 줄지 정합니다."],
    "attachments.enabled": ["파일 첨부", "대화에 파일을 붙일 수 있게 합니다."],
    "channels.web.lan": ["같은 와이파이에서 접속", "다른 기기에서 웹 화면을 열 수 있게 합니다."],
    "channels.web.port": ["웹 화면 포트", "웹 화면이 쓰는 포트 번호입니다."],
    "provider.on_quota_exhausted": ["사용량 소진 시 동작", "사용량이 다 떨어졌을 때 멈출지 끝낼지 정합니다.", { pause: "일시 정지(/재개로 이어 감)", stop: "멈춤" }]
  };
  var UNITS = { _min: "분", _sec: "초", _mb: "MB", _days: "일", _tokens: "토큰", _chars: "자" };
  var FREQ = ["approvals.default_level", "memory.save_mode", "channels.telegram.enabled", "ui.details_always_open"];
  var LOCAL_PREFS = { "ui.theme": "theme", "ui.font_size": "font", "ui.enter_to_send": "enter" };
  var settingsData = null, currentGroup = "자주 쓰는 설정";

  function groupOf(key) {
    for (var i = 1; i < GROUPS.length; i++) {
      if (GROUPS[i][1].some(function (p) { return key.indexOf(p) === 0; })) return GROUPS[i][0];
    }
    return "고급";
  }
  var WORDS = { enabled: "사용", allowed_user_ids: "허용 사용자", max_message_parts: "긴 답 나누기 최대 조각 수", locked: "잠금",
    host: "접속 주소", port: "포트", lan: "같은 와이파이 접속", confirm_hash_chars: "원격 승인 확인 코드 길이",
    confirm_timeout_sec: "확인 코드 입력 대기 시간", wait_counts_toward_run_limit: "승인 대기 시간을 실행 시간에 포함",
    delete_exempt_session_created: "이번 작업에서 만든 파일 삭제는 확인 생략", max_attempts_429: "요청 과다 시 재시도 횟수",
    max_attempts_5xx: "서버 오류 시 재시도 횟수", max_attempts_timeout: "시간 초과 시 재시도 횟수", base_delay_sec: "재시도 대기 시작 값",
    max_retry_wait_sec: "재시도 대기 합계 상한", pause_notify: "일시 정지 알림", require_evidence: "기억 저장 시 근거 인용 요구",
    max_entry_chars: "기억 한 항목 글자 수 상한", max_entries: "기억 항목 수 상한", max_saves_per_day: "하루 기억 저장 횟수 상한",
    load_budget_tokens: "시작할 때 불러올 기억 예산", session_index: "지난 대화 검색 기록", index_tool_output: "도구 출력도 검색 기록에 포함",
    session_retention_days: "대화 기록 보관 기간", search_max_calls_per_request: "한 요청의 지난 대화 검색 횟수",
    search_max_tokens: "지난 대화 검색 결과 크기 상한", max_waiting: "작업 대기열 길이", code_digits: "페어링 코드 자리수",
    code_ttl_min: "페어링 코드 유효 시간", max_attempts: "페어링 코드 시도 횟수", max_file_mb: "첨부 파일당 크기 한도",
    max_files_per_message: "한 메시지의 첨부 수 한도", keep_days: "첨부 보관 기간", extract_max_chars: "첨부 글자 추출 상한", allowed: "허용 첨부 형식" };
  function fallbackName(key) {
    var leaf = key.split(".").pop();
    return WORDS[leaf] || "기타 설정";
  }
  function unitOf(key) {
    for (var u in UNITS) if (key.slice(-u.length) === u) return UNITS[u];
    return "";
  }
  function saveChange(key, value) {
    if (LOCAL_PREFS[key]) { prefs[LOCAL_PREFS[key]] = value; savePrefs(); applyPrefs(); $("connect-note").textContent = "이 브라우저에 저장했습니다."; return; }
    var changes = {}; changes[key] = value;
    connectPost("/api/config", { changes: changes }).then(function (r) {
      var note = $("connect-note"); note.textContent = r.error || r.message || "";
      if (r.restart) addRestartButton(note);
      (r.pending_keys || []).forEach(function (k) { restartPending[k] = true; });
      (r.applied_keys || []).forEach(function (k) { delete restartPending[k]; });
      if (key === "ui.details_always_open") detailsOpen = !!value;
      loadSettings();
    });
  }
  var restartPending = {};  // 저장했지만 실행 중인 서버에 아직 반영되지 않은 항목(서버가 확인해 알려 줌)
  function settingRow(key, value) {
    var meta = NAMES[key] || [fallbackName(key), ""];
    var row = el("div", "set-row");
    var name = el("div", "set-name", meta[0] === "기타 설정" ? key : meta[0]);
    row.appendChild(name);
    if (meta[1]) row.appendChild(el("div", "hint", meta[1]));
    var ctl;
    if (typeof value === "boolean") {
      ctl = el("input"); ctl.type = "checkbox"; ctl.checked = value;
      ctl.onchange = function () { saveChange(key, ctl.checked); };
      var lab = el("label", "row"); lab.appendChild(ctl); lab.appendChild(el("span", "", value ? "켜짐" : "꺼짐")); row.appendChild(lab);
    } else if (meta[2]) {
      ctl = el("select");
      Object.keys(meta[2]).forEach(function (v) { var o = el("option", "", meta[2][v]); o.value = v; ctl.appendChild(o); });
      ctl.value = value;
      ctl.onchange = function () { saveChange(key, ctl.value); };
      row.appendChild(ctl);
    } else if (typeof value === "number") {
      ctl = el("input"); ctl.type = "number"; ctl.value = value;
      var b = el("button", "", "저장"); b.onclick = function () { saveChange(key, Number(ctl.value)); };
      var wrap = el("div", "row"); wrap.appendChild(ctl); if (unitOf(key)) wrap.appendChild(el("span", "hint", unitOf(key))); wrap.appendChild(b); row.appendChild(wrap);
    } else {
      row.appendChild(el("div", "", Array.isArray(value) ? value.join(", ") : String(value)));
    }
    if (restartPending[key]) {  // 재시작이 필요한 항목은 그 옆에 사실과 [지금 재시작]을 둔다
      var rh = el("div", "hint restart-hint", "저장됨, 재시작 후 적용. 재시작이 필요합니다.");
      addRestartButton(rh); row.appendChild(rh);
    }
    if (currentGroup === "고급") row.appendChild(el("div", "key-name", key));
    row.dataset.key = key;
    return row;
  }
  function renderSettings() {
    var nav = $("set-nav"); nav.textContent = "";
    GROUPS.forEach(function (g) {
      var b = el("button", "set-tab" + (g[0] === currentGroup ? " on" : ""), g[0]); b.type = "button";
      b.onclick = function () { currentGroup = g[0]; renderSettings(); };
      nav.appendChild(b);
    });
    var body = $("set-body");
    ["tg-block", "web-block", "adv-block"].forEach(function (id) { $(id).hidden = true; body.parentNode.appendChild($(id)); });
    body.textContent = "";
    if (!settingsData) return;
    var values = settingsData.values || {};
    var keys = Object.keys(values).filter(function (k) { return k !== "config_version"; });
    var shown = currentGroup === "자주 쓰는 설정" ? FREQ.filter(function (k) { return k in values; })
      : keys.filter(function (k) { return groupOf(k) === currentGroup && k.indexOf("channels.telegram") !== 0 && k.indexOf("channels.web") !== 0; });
    if (currentGroup === "자주 쓰는 설정" || currentGroup === "연결") {
      var tg = settingsData.telegram || {};
      var card = el("div", "set-row");
      card.appendChild(el("div", "set-name", "Telegram 연결"));
      card.appendChild(el("div", "tg-state s-" + String(tg.label || "off").toLowerCase(), (tg.label || "Off") + " · " + (tg.reason || "")));
      var go = el("button", tg.label === "On" ? "" : "primary", tg.label === "On" ? "연결 관리" : "연결하기");
      go.onclick = function () { currentGroup = "연결"; renderSettings(); };
      card.appendChild(go);
      if (currentGroup === "자주 쓰는 설정") body.appendChild(card);
    }
    shown.forEach(function (k) {
      if (k === "channels.telegram.enabled") return;
      var v = LOCAL_PREFS[k] ? prefs[LOCAL_PREFS[k]] : values[k];
      body.appendChild(settingRow(k, v));
    });
    if (currentGroup === "화면") {
      ["ui.theme", "ui.font_size", "ui.enter_to_send"].forEach(function (k) { if (shown.indexOf(k) < 0) body.appendChild(settingRow(k, prefs[LOCAL_PREFS[k]])); });
    }
    if (currentGroup === "연결") {
      body.appendChild($("tg-block")); $("tg-block").hidden = false;
      body.appendChild($("web-block")); $("web-block").hidden = false;
      loadConnections();
    }
    if (currentGroup === "고급") {
      body.appendChild($("adv-block")); $("adv-block").hidden = false;
      body.appendChild(el("div", "key-name", "설정 파일 버전: " + values.config_version));
      refreshStatus();
    }
  }
  function loadSettings() {
    api("/api/config").then(function (r) {
      if (r.error) return;
      settingsData = r;
      detailsOpen = !!(r.values && r.values["ui.details_always_open"]);
      if (r.level) $("approval-level").value = r.level;
      renderSettings();
    });
    api("/api/connections").then(function (r) { if (settingsData) { settingsData.telegram = r.telegram; renderSettings(); } showTelegram(r.telegram); });
  }
  function showTelegram(tg) {
    if (!tg) return;
    $("tg-state").textContent = tg.label + " · " + tg.reason;
    $("tg-state").className = "tg-state s-" + String(tg.label).toLowerCase();
    $("tg-next").textContent = tg.next ? "다음에 할 일: " + tg.next : "";
    Array.prototype.forEach.call($("tg-steps").children, function (li) {
      li.className = Number(li.dataset.step) === tg.step ? "now" : (Number(li.dataset.step) < tg.step ? "done" : "");
    });
    $("tg-token-row").hidden = !!tg.has_token && !retoken;
    $("tg-pair").hidden = !(tg.has_token && !tg.users && !tg.locked);
    $("tg-unlock").hidden = !tg.locked;
  }
  var retoken = false;
  $("tg-retoken").onclick = function () { retoken = true; $("tg-token-row").hidden = false; $("tg-token").focus(); };
  $("tg-reconnect").onclick = function () { connectPost("/api/connect/telegram/reconnect", {}).then(function (r) { showConnectResult(r); loadSettings(); }); };
  $("tg-unlock").onclick = function () { connectPost("/api/connect/telegram/unlock", {}).then(function (r) { showConnectResult(r); loadSettings(); }); };

  setInterval(function () { api("/api/state").then(function (s) { if (s.agent && (!progressData || $("progress-line").hidden || ["done", "stopped"].indexOf((progressData.step || {}).kind) >= 0)) setAgent(s.agent); }); }, 3000);
  loadSettings();
  init();
})();
