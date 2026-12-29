"use strict";
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var chat = $("chat"), input = $("input"), items = {}, lastSeq = 0, local = true, es = null;
  var prefs = { theme: "system", font: "normal", enter: true };
  var csrf = "", pairTimer = null, lanTimer = null, connectLocal = true;
  var COMMANDS = [];  // 입력창의 `/` 제안. 서버의 명령 등록부에서 받는다(/api/commands)

  // 답 없는 승인 카드 알림: 서버가 카드에 alerted를 붙이면 소리·브라우저 알림을 한 번 내고, 답할 때까지 제목에 표시한다
  var BASE_TITLE = document.title, alertOn = false, audio = null, rung = {};
  function unlockAudio() {  // 브라우저는 사용자가 한 번 누른 뒤에만 소리를 낸다
    try { if (!audio) audio = new (window.AudioContext || window.webkitAudioContext)(); if (audio.state === "suspended") audio.resume(); }
    catch (e) { /* 소리를 못 내면 제목 표시와 알림만 */ }
  }
  document.addEventListener("pointerdown", unlockAudio);
  document.addEventListener("keydown", unlockAudio);
  function askNotify() {  // 처음 보낼 때 한 번만 묻는다
    if (!alertOn || typeof Notification === "undefined" || Notification.permission !== "default") return;
    try { if (localStorage.getItem("ohbuba.notifyAsked")) return; localStorage.setItem("ohbuba.notifyAsked", "1"); Notification.requestPermission(); }
    catch (e) { /* 알림을 못 쓰면 제목 표시와 소리만 */ }
  }
  function waitingAlert() {
    return Object.keys(items).some(function (k) { var i = items[k].item; return i.type === "card" && i.state === "pending" && i.alerted; });
  }
  function markTitle() { document.title = waitingAlert() ? "(!) 승인 대기 · " + BASE_TITLE : BASE_TITLE; }
  function ring(card) {
    if (card.state !== "pending" || rung[card.card_id]) return;
    rung[card.card_id] = true;
    if (audio && audio.state === "running") {
      [0, 0.25].forEach(function (at) {
        var osc = audio.createOscillator(), gain = audio.createGain();
        osc.frequency.value = 880; gain.gain.value = 0.15; osc.connect(gain); gain.connect(audio.destination);
        osc.start(audio.currentTime + at); osc.stop(audio.currentTime + at + 0.15);
      });
    }
    if (typeof Notification !== "undefined" && Notification.permission === "granted") {
      try {
        var note = new Notification("OhBuba 승인 대기", { body: "승인 카드가 응답을 기다립니다.", tag: card.card_id });
        note.onclick = function () { window.focus(); note.close(); };
      } catch (e) { /* 일부 모바일 브라우저는 이 방식의 알림이 없다 */ }
    }
  }

  function loadPrefs() {
    try { var raw = localStorage.getItem("ohbuba.prefs"); if (raw) Object.assign(prefs, JSON.parse(raw)); } catch (e) { /* 저장이 막히면 기본값 */ }
    applyPrefs();
  }
  function savePrefs() { try { localStorage.setItem("ohbuba.prefs", JSON.stringify(prefs)); } catch (e) { /* 무시 */ } }
  function applyPrefs() {
    document.body.className = "theme-" + prefs.theme + " font-" + prefs.font;
    $("set-theme").value = prefs.theme; $("set-font").value = prefs.font; $("set-enter").checked = prefs.enter;
  }

  function api(path, body) {  // 응답이 오면 연결됨, fetch 자체가 실패하면(서버 꺼짐·네트워크 끊김) "연결 끊김"을 보인다
    if (window.OhbubaSessionOver) return new Promise(function () {});  // 세션이 끝났으면 요청하지 않는다(거부만 계속 쌓이므로). 다시 열면 다시 시작한다
    return fetch(path, body === undefined ? { credentials: "same-origin" } : {
      method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
    }).then(function (r) {
      setOffline(false);
      return r.json().then(function (j) { j.httpStatus = r.status; if (r.status === 401) sessionEnded(j.error); return j; });
    },
      function (e) { setOffline(true); throw e; });
  }
  function ask(message, okText) { return window.OhbubaUI.confirm(message, okText); }  // 가운데 확인 창(ui.js)
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }
  function scrollDown() { chat.scrollTop = chat.scrollHeight; }

  // 작업 횟수·파일 목록·패치처럼 코드가 붙인 작업 기록은 "작업 내역"에 접는다. 실패·보안 거부·알림 줄은 그대로 보인다
  var WORK_LINE = /^(이번 작업에서 실제로 한 일: |만든 파일: |파일 그대로 내보내기 필요\(|부산물\(컴파일|변경 패치\()/;
  function workLog(body) {
    var box = body.querySelector("details.work-log");
    if (!box) { box = el("details", "work-log"); box.appendChild(el("summary", "", "작업 내역")); body.appendChild(box); }
    return box;
  }
  function foldWork(body) {
    var patch = false, moved = [];
    // 통과한 검사 이름 줄은 접고, 시험을 돌렸는지 알려 주는 줄은 남긴다
    var head = body.firstElementChild, list = head && head.nextElementSibling;
    if (list && list.matches("ul") && /^검사 통과/.test(head.textContent)) {
      var passed = Array.prototype.filter.call(list.children, function (li) { return /^[a-z_]+: 통과$/.test(li.textContent); });
      if (passed.length) {
        var names = el("ul", "");
        passed.forEach(function (li) { names.appendChild(li); });
        moved.push(names);
        if (!list.children.length) list.remove();
      }
    }
    Array.prototype.slice.call(body.children).forEach(function (n) {
      var text = n.textContent;
      if (n.matches("p") && text.indexOf("변경 패치(") === 0) patch = true;
      if (patch) moved.push(n);
      else if (n.matches("p.meta-line") && WORK_LINE.test(text) && !/실패 [1-9]|시간 초과|실행하지 않음/.test(text)) moved.push(n);
    });
    if (!moved.length) return;
    var untouched = moved.some(function (n) { return n.matches("p") && n.textContent.indexOf("원본에는 아무것도 바뀌지 않았습니다") >= 0; });
    if (patch) body.appendChild(el("p", "meta-line", (untouched ? "원본은 아직 바뀌지 않았습니다. " : "") + "합치는 법은 작업 내역에 있습니다."));
    var box = workLog(body);
    moved.forEach(function (n) { box.appendChild(n); });
  }
  // 접힌 근거 목록·작업 내역의 글도 복사·저장에 들어가도록 잠깐 펼치고 읽는다
  function answerText(body) {
    var closed = Array.prototype.slice.call(body.querySelectorAll("details.cites:not([open]), details.work-log:not([open])"));
    closed.forEach(function (d) { d.open = true; });
    var text = body.innerText;
    closed.forEach(function (d) { d.open = false; });
    return text;
  }

  // 본문의 근거 번호를 누르면 그 답의 근거 목록을 펼치고 해당 줄을 보여 준다
  chat.addEventListener("click", function (e) {
    var ref = e.target.closest && e.target.closest(".cite-ref button");
    if (!ref) return;
    var list = ref.closest(".body").querySelector("details.cites");
    if (!list) return;
    list.open = true;
    Array.prototype.forEach.call(list.querySelectorAll("li"), function (li) { li.classList.toggle("picked", li.dataset.cite === ref.dataset.cite); });
    var row = list.querySelector("li.picked");
    if (row) row.scrollIntoView({ block: "nearest" });
  });

  function svgIcon(name) {  // 선 아이콘(SVG)은 index.html의 틀을 복사해 쓴다
    return $("chat-icons").content.querySelector('[data-i="' + name + '"]').cloneNode(true);
  }
  function noticeIcon(node) { node.insertBefore(svgIcon("info"), node.firstChild); }
  function cardIcon(node) {  // 승인·알림 카드 제목 앞의 아이콘 원(종류는 띠 색과 아이콘으로만 구분)
    var h = node.querySelector("h3"); if (!h) return;
    var dot = el("span", "card-ic");
    dot.appendChild(svgIcon(node.classList.contains("auto-card") ? "auto" : node.classList.contains("high") ? "high" : "ask"));
    h.insertBefore(dot, h.firstChild);
  }

  // 작업 줄의 글에서 알약 글자를 만든다: "작업 3개 · 파일 읽음, 수정"
  function stepsLabel(texts) {
    function has(re) { return texts.some(function (t) { return re.test(t); }); }
    var files = [], others = [];
    if (has(/파일 읽/)) files.push("읽음");
    if (has(/파일 찾/)) files.push("찾기");
    if (has(/파일 (고치|수정)/)) files.push("수정");
    if (has(/파일 지우|삭제/)) files.push("삭제");
    if (files.length) others.push("파일 " + files.join(", "));
    if (has(/명령/)) others.push("명령 실행");
    if (has(/웹 페이지/)) others.push("웹 열기");
    return "작업 " + texts.length + "개" + (others.length ? " · " + others.join(", ") : "");
  }
  // 이번 답에 앞선 작업 줄 묶음(마지막 말 이후)을 답 아래 한 줄로 옮긴다
  function takeSteps() {
    var found = [], n = chat.lastElementChild;
    while (n && !n.classList.contains("msg")) { if (n.classList.contains("steps-group")) found.unshift(n); n = n.previousElementSibling; }
    if (!found.length) return null;
    var group = found[0], list = group.querySelector(".steps-list");
    found.slice(1).forEach(function (g) {
      Array.prototype.slice.call(g.querySelector(".steps-list").children).forEach(function (w) { list.appendChild(w); });
      g.remove();
    });
    var summary = group.querySelector("summary");
    summary.textContent = stepsLabel(Array.prototype.map.call(list.querySelectorAll(".work"), function (w) { return w.textContent; }));
    summary.insertBefore(svgIcon("steps"), summary.firstChild);
    group.open = false;
    return group;
  }

  // 답 아래 한 줄: 작업 알약 · 복사 · 다시 만들기 · ⋯(파일로 저장) · 기억 저장됨
  function messageActions(node, body, steps) {
    var foot = el("div", "answer-foot"), bar = el("div", "msg-actions");
    if (steps) bar.appendChild(steps);
    function iconAct(name, label, fn) {
      var b = el("button", "icon-act"); b.type = "button"; b.setAttribute("aria-label", label); b.title = label;
      b.appendChild(svgIcon(name)); b.onclick = function () { fn(b); }; bar.appendChild(b);
    }
    iconAct("copy", "복사", function (b) {
      if (navigator.clipboard) navigator.clipboard.writeText(answerText(body)).then(function () {
        function show(name, label) { b.textContent = ""; b.appendChild(svgIcon(name)); b.setAttribute("aria-label", label); b.title = label; }
        show("auto", "복사됨"); setTimeout(function () { show("copy", "복사"); }, 1500);
      });
    });
    iconAct("again", "다시 만들기", function () {
      var prev = node.previousElementSibling;
      while (prev && !(prev.classList && prev.classList.contains("me"))) prev = prev.previousElementSibling;
      if (!prev) return;
      input.value = prev.textContent; autosize(); input.focus();  // 보내기는 직접 누른다
    });
    var more = el("details", "foot-more"), sum = el("summary", "icon-act"); sum.setAttribute("aria-label", "더 보기"); sum.title = "더 보기";
    sum.appendChild(svgIcon("more")); more.appendChild(sum);
    var menu = el("div", "foot-menu"), save = el("button", "", "파일로 저장"); save.type = "button";
    save.onclick = function () {
      var url = URL.createObjectURL(new Blob([answerText(body)], { type: "text/markdown" }));
      var a = document.createElement("a"); a.href = url; a.download = "ohbuba-answer.md"; document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(url);
      more.open = false;
    };
    menu.appendChild(save); more.appendChild(menu);
    more.addEventListener("keydown", function (e) { if (e.key === "Escape" && more.open) { e.stopPropagation(); more.open = false; sum.focus(); } });
    bar.appendChild(more); foot.appendChild(bar);
    return foot;
  }

  // A2 6.5: 카드 없이 한 일의 요약. 기본은 접혀 있고 약한 꼬리표 푸시와 건너뛴 일은 접혀 있어도 보인다.
  // 휴지통으로 옮긴 줄에는 복구 버튼(서버가 만든 /휴지통 복원 명령을 그대로 보낸다)
  function renderAutoSummary(rows) {
    var box = el("div", "auto-summary");
    rows.filter(function (r) { return r.top; }).forEach(function (r) {
      box.appendChild(el("div", "auto-top", r.kind + ": " + r.text));
    });
    var d = el("details", "auto-detail"); d.open = false;
    d.appendChild(el("summary", "", "자동 처리 요약 " + rows.length + "건"));
    var table = el("table", "auto-table");
    rows.forEach(function (r) {
      var tr = el("tr", "");
      tr.appendChild(el("td", "", r.kind));
      tr.appendChild(el("td", "", r.text));
      var cell = el("td", "");
      if (r.restore && /^\/휴지통 복원 [0-9a-f]+$/.test(r.restore)) {
        var b = el("button", "small", "복구"); b.type = "button";
        b.onclick = function () { b.disabled = true; api("/command", { text: r.restore }).then(function () { b.textContent = "복구함"; }); };
        cell.appendChild(b);
      }
      tr.appendChild(cell);
      table.appendChild(tr);
    });
    d.appendChild(table);
    box.appendChild(d);
    return box;
  }

  function renderVerifyFooter(footer) {
    if (!footer || !footer.items || !footer.items.length) return null;
    var box = el("div", "verify-foot");
    var multi = footer.items.length > 1;
    var reasons = footer.reasons || ["잘못 이해하거나 빠뜨림", "결과가 틀림", "방법이 나쁨", "느리거나 승인이 많음", "말투나 형식"];
    footer.items.forEach(function (it) {
      var row = el("div", "verify-line");
      if (multi) row.appendChild(el("span", "verify-no", "#" + it.item_no));
      row.appendChild(el("span", "verify-type", it.type_name || "미정"));
      var stCls = it.status === "확인됨" ? "is-ok" : (it.status === "모델 검사만 통과" ? "is-model" : "is-unv");
      row.appendChild(el("span", "verify-status " + stCls, it.status || "미확인"));
      if (it.reason) row.appendChild(el("span", "verify-reason", it.reason));
      if (it.knowhow_count) row.appendChild(el("span", "verify-kh", "노하우 " + it.knowhow_count));
      box.appendChild(row);
    });
    // 평가는 답 전체에 한 번. 같은 값이 모든 항목에 저장된다
    var picked0 = footer.items[0].rating;
    if (footer.items.some(function (it) { return it.rating !== picked0; })) picked0 = "";
    var acts = el("div", "verify-acts");
    var bGood = el("button", "verify-btn" + (picked0 === "good" ? " is-picked" : ""), "좋았어요");
    bGood.type = "button";
    var bBad = el("button", "verify-btn" + (picked0 === "bad" ? " is-picked" : ""), "아쉬워요");
    bBad.type = "button";
    var savedNote = el("span", "verify-saved", "");
    var badBox = el("div", "verify-bad-box"); badBox.hidden = true;
    var checks = [];
    var list = el("div", "verify-bad-reasons");
    reasons.forEach(function (r) {
      var lbl = el("label", "verify-bad-opt");
      var cb = document.createElement("input"); cb.type = "checkbox"; cb.value = r;
      checks.push(cb);
      lbl.appendChild(cb); lbl.appendChild(el("span", "", r));
      list.appendChild(lbl);
    });
    badBox.appendChild(list);
    // 붙였던 노하우: "방법이 나쁨"을 고르면 해당하는 것을 고를 수 있다
    var applied = footer.applied || [], knowChecks = [];
    var knowBox = el("div", "verify-bad-reasons verify-kh-pick"); knowBox.hidden = true;
    if (applied.length) {
      knowBox.appendChild(el("div", "verify-kh", "붙였던 노하우 중 해당하는 것"));
      applied.forEach(function (a) {
        var lbl = el("label", "verify-bad-opt");
        var cb = document.createElement("input"); cb.type = "checkbox"; cb.value = a.ref;
        knowChecks.push(cb);
        lbl.appendChild(cb); lbl.appendChild(el("span", "", a.text));
        knowBox.appendChild(lbl);
      });
      checks.forEach(function (c) {
        if (c.value === "방법이 나쁨") c.onchange = function () { knowBox.hidden = !c.checked; };
      });
      badBox.appendChild(knowBox);
    }
    var noteRow = el("div", "verify-bad-row");
    var noteIn = document.createElement("input"); noteIn.type = "text"; noteIn.className = "verify-bad-note";
    noteIn.placeholder = "한 줄 이유 (선택)"; noteIn.maxLength = 200; noteIn.setAttribute("aria-label", "아쉬웠던 이유 한 줄");
    var bSave = el("button", "small", "저장"); bSave.type = "button";
    noteRow.appendChild(noteIn); noteRow.appendChild(bSave);
    badBox.appendChild(noteRow);
    function sendRating(rating, pickedReasons, noteText, pickedKnowhow) {
      bGood.disabled = true; bBad.disabled = true; bSave.disabled = true;
      Promise.all(footer.items.map(function (it) {
        return connectPost("/api/rating", {
          run_id: footer.run_id, item_id: it.item_id || 0, rating: rating,
          reasons: pickedReasons || [], note: noteText || "",
          knowhow: applied.length ? (pickedKnowhow || []) : undefined
        }).then(function (r) { if (!r || !r.ok) throw new Error((r && r.error) || "평가를 저장하지 못했습니다"); it.rating = rating; });
      })).then(function () {
        bGood.disabled = false; bBad.disabled = false; bSave.disabled = false;
        bGood.classList.toggle("is-picked", rating === "good");
        bBad.classList.toggle("is-picked", rating === "bad");
        savedNote.textContent = rating === "good" ? "기록됨" : (rating === "bad" ? "이유 기록됨" : "");
      }, function (e) {
        bGood.disabled = false; bBad.disabled = false; bSave.disabled = false;
        savedNote.textContent = (e && e.message) || "평가를 저장하지 못했습니다";
      });
    }
    bGood.onclick = function () { badBox.hidden = true; sendRating("good", [], ""); };
    bBad.onclick = function () {
      badBox.hidden = !badBox.hidden;
      if (!badBox.hidden) sendRating("bad", [], "");
    };
    bSave.onclick = function () {
      var picked = checks.filter(function (c) { return c.checked; }).map(function (c) { return c.value; });
      sendRating("bad", picked, noteIn.value.trim(),
        knowChecks.filter(function (c) { return c.checked; }).map(function (c) { return c.value; }));
      badBox.hidden = true;
    };
    acts.appendChild(bGood); acts.appendChild(bBad);
    var pick = footer.deeper ? deeperButton(footer, acts) : null;
    acts.appendChild(savedNote);
    box.appendChild(acts); if (pick) box.appendChild(pick); box.appendChild(badBox);
    return box;
  }

  // [더 깊게]: 답당 하나. 기어를 고르고, 항목이 여럿이면 어느 항목인지 고른다. 보내는 글에는 기어와 항목 번호만 넣는다
  function deeperButton(footer, acts) {
    var rows = footer.items, gears = footer.gears || [1];
    var go = el("button", "verify-btn", "더 깊게"); go.type = "button"; acts.appendChild(go);
    var pick = el("div", "verify-bad-reasons"); pick.hidden = true;
    function ask(gear, no, button) {
      var text = (gear === 1 ? "더 깊게 봐 줘" : "기어 " + gear + "으로 해 줘") + (no ? " (항목 " + no + ")" : "");
      var body = { text: text, attachments: [] };
      if (runActive && midrunApply) body.when = "after";  // 하던 일이 있으면 끝난 뒤에
      go.disabled = true; if (button) button.disabled = true;
      api("/message", body).then(function (r) {
        if (r.error || ["run", "queued", "midrun"].indexOf(r.result) < 0) {
          go.disabled = false; if (button) button.disabled = false;
          setProgress(r.error || "메시지를 받지 못했습니다. 다시 보내세요."); return;
        }
        pick.hidden = true;
      }, function () { go.disabled = false; if (button) button.disabled = false; setProgress("서버와 연결이 끊겨 보내지 못했습니다."); });
    }
    function choose(label, onClick) {
      var b = el("button", "small", label); b.type = "button";
      b.onclick = function () { onClick(b); };
      pick.appendChild(b);
    }
    function items(gear) {
      if (rows.length < 2) { ask(gear, 0); return; }
      pick.textContent = "";
      rows.forEach(function (it) { choose("#" + it.item_no + " " + (it.goal || it.type_name || ""), function (b) { ask(gear, it.item_no, b); }); });
      pick.hidden = false;
    }
    function levels() {
      pick.textContent = "";
      gears.forEach(function (g) {
        var label = g === 1 ? "기어 1(깊게)" : g === 2 ? "기어 2" : "기어 3 (상한 " + (footer.gear3 || "") + ")";
        choose(label, function () { items(g); });
      });
    }
    go.onclick = function () {
      if (!pick.hidden) { pick.hidden = true; return; }
      if (gears.length > 1) { levels(); pick.hidden = false; } else items(gears[0]);
    };
    return pick;
  }

  // 답을 보낸 뒤의 검토: "검증 중" → 지적이 있으면 "추가 확인"과 [보강하기](설계서 6단계)
  function fillCheck(box, item) {
    box.textContent = "";
    var v = item.verify;
    if (!v) { if (item.footer && item.footer.verifying) box.appendChild(el("span", "verify-status is-model", "검증 중")); return; }
    (v.lines || []).forEach(function (line) { box.appendChild(el("div", "answer-check-line", line)); });
    if (!v.reinforce) return;
    var go = el("button", "verify-btn", "보강하기"); go.type = "button"; box.appendChild(go);
    go.onclick = function () {
      var body = { text: "지적한 부분만 보강해 줘", attachments: [] };
      if (runActive && midrunApply) body.when = "after";
      go.disabled = true;
      api("/message", body).then(function (r) {
        if (r.error || ["run", "queued", "midrun"].indexOf(r.result) < 0) { go.disabled = false; setProgress(r.error || "메시지를 받지 못했습니다. 다시 보내세요."); }
      }, function () { go.disabled = false; setProgress("서버와 연결이 끊겨 보내지 못했습니다."); });
    };
  }

  function loadTypeStats() {
    var box = $("type-stats-view");
    if (!box) return;
    box.textContent = "불러오는 중…";
    fetch("/api/type_stats", { credentials: "same-origin", headers: { "X-OhBuba-CSRF": csrf } })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        box.textContent = "";
        var rows = (data && data.types) || [];
        if (!rows.length) {
          box.appendChild(el("p", "hint", "아직 쌓인 확인·평가 기록이 없습니다."));
          return;
        }
        rows.forEach(function (t) {
          var card = el("div", "ts-card");
          var head = el("div", "ts-head");
          head.appendChild(el("strong", "ts-name", t.type_name));
          head.appendChild(el("span", "ts-count", t.total + "건"));
          var rateText = t.completion_rate === null || t.completion_rate === undefined
            ? "완료율 — (코드 확인 대상 없음)"
            : "완료율 " + Math.round(t.completion_rate * 100) + "% (" + t.checkable_verified + "/" + t.checkable + ")";
          head.appendChild(el("span", "ts-rate", rateText));
          card.appendChild(head);
          var st = el("div", "ts-row",
            "확인 상태 · 확인됨 " + t.verified + " · 모델 검사만 " + t.model_only + " · 미확인 " + t.unverified);
          var rt = el("div", "ts-row",
            "평가 · 좋았어요 " + t.good + " · 아쉬워요 " + t.bad + " · 중립 " + t.neutral);
          card.appendChild(st); card.appendChild(rt);
          var reasons = t.bad_reasons || {};
          var rKeys = Object.keys(reasons);
          if (rKeys.length) {
            var rLine = rKeys.map(function (k) { return k + " " + reasons[k]; }).join(" · ");
            card.appendChild(el("div", "ts-row ts-reasons", "아쉬웠던 이유 · " + rLine));
          }
          box.appendChild(card);
        });
        appendMethodSegments(box, (data && data.methods) || []);
      }, function () { box.textContent = "유형별 현황을 불러오지 못했습니다."; });
  }

  // 방법별 신호. 설정 번호가 다르면 합치지 않고 번호마다 한 줄, 바뀐 곳을 표시한다(방법 비교를 켰을 때)
  function appendMethodSegments(box, methods) {
    if (!methods.length) return;
    box.appendChild(el("p", "hint", "방법별 신호(설정 번호가 다르면 견주지 않아요)"));
    methods.forEach(function (m) {
      var card = el("div", "ts-card");
      card.appendChild(el("strong", "ts-name", m.name));
      m.segments.forEach(function (s, i) {
        if (i) card.appendChild(el("div", "ts-row ts-change", "── 여기서 설정이 바뀌었어요 ──"));
        card.appendChild(el("div", "ts-row", "설정 " + s.config_no + " · " + s.total + "건 · 좋았어요 " + s.good + " · 확인됨 " + s.verified +
          " · 아쉬워요 " + s.bad + " · 유형 바꿈 " + s.type_changed + " · 다시 시킴 " + s.redo + " · 거절 " + s.denied));
      });
      box.appendChild(card);
    });
  }

  function render(item) {
    var node;
    if (item.type === "user") { node = el("div", "msg me", item.text); }
    else if (item.type === "assistant") {
      node = el("div", "msg bot");
      var body = el("div", "body"); body.innerHTML = item.html;  // 서버가 이스케이프해 만든 HTML만 들어온다
      var walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT), first = walker.nextNode();
      if (first && /^오류: 사용자가 중지함/.test(first.nodeValue)) {  // 사용자가 직접 누른 중지는 오류가 아니다
        first.nodeValue = first.nodeValue.replace("오류: 사용자가 중지함", "중지했습니다");
        node.classList.add("stopped");
      }
      node.appendChild(body);
      foldWork(body);
      if (item.auto_summary && item.auto_summary.length) node.appendChild(renderAutoSummary(item.auto_summary));
      if (item.outcome === "paused") node.appendChild(resumeButton());
      else if (item.outcome === "time_limit") api("/api/state").then(function (s) { if (s.resume) node.appendChild(resumeButton()); });
      if (item.footer) { var vf = renderVerifyFooter(item.footer); if (vf) node.appendChild(vf); }
      var check = el("div", "answer-check"); fillCheck(check, item); node.appendChild(check);
      var foot = messageActions(node, body, takeSteps());
      node.appendChild(foot);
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
        foot.appendChild(line);
      });
    } else if (item.type === "work") {  // 주요 진행 한 줄(파일 수정, 명령 실행 등). 호출 수·시간·금액은 보여 주지 않는다
      node = el("div", "work", item.text);
    } else if (item.type === "notice" && /^(자동 모드로|묻지 않고|요청하신 대로) 진행합니다: /.test(item.text || "")) {
      node = renderAutoCard(item.text);  // 자동 모드: 묻지 않고 넘어간 작업은 카드 모양의 기록으로만 보인다
    } else if (item.type === "notice") {
      node = el("div", "notice " + (item.level || "info"), item.text);
      if (item.level !== "error") noticeIcon(node);
      if (item.undo) {  // 말로 바꾼 설정: 이전 값으로 되돌리는 한 번 클릭 버튼
        var undo = el("button", "small", "되돌리기"); undo.type = "button";
        undo.onclick = function () { undo.disabled = true; api("/command", { text: item.undo }); };
        node.appendChild(undo);
      }
    }
    else if (item.type === "stopcard") { node = renderStopCard(item); }
    else if (item.type === "prohibit_undo") { node = renderUndoCard(item); }
    else if (item.type === "move_batch") { node = renderMoveBatch(item); }
    else if (item.type === "card") { node = renderCard(item); }
    else if (item.type === "noticecard") { node = el("div", "noticecard"); fillNoticeCard(node, item); }
    else return;
    if (node.classList.contains("card")) cardIcon(node);
    node.dataset.seq = item.seq; items[item.seq] = { item: item, node: node };
    if ((item.type === "assistant" || item.type === "notice") && node.textContent.indexOf("새 대화를 열면 바로 쓸 수 있어요") !== -1
        && window.OhbubaHistory) {  // 외부 앱 설치·검토 직후: 새 대화를 여는 단추
      var fresh = el("button", "small", "새 대화"); fresh.type = "button"; fresh.onclick = function () { window.OhbubaHistory.newChat(); };
      node.appendChild(fresh);
    }
    if (item.type === "work") {
      var list = workList(), prev = list.lastElementChild, base = function (t) { return t.replace(/ \(\d+번째\)$/, ""); };
      if (prev && prev.classList.contains("work") && base(prev.textContent) === base(item.text) && prev.textContent !== item.text) {
        prev.textContent = item.text; items[item.seq] = { item: item, node: prev }; scrollDown(); return;  // 같은 줄이 이어지면 새 줄 대신 "(N번째)"로 고친다
      }
      list.appendChild(node);
      var grp = list.parentNode, count = grp.querySelectorAll(".work").length;
      grp.querySelector("summary").textContent = "작업 과정 · " + count + "단계";  // 누르면 아래로 펼쳐진다(팝업 아님)
    } else chat.appendChild(node);
    if (item.type === "card") syncPendingCardQueue();
    if (item.type === "assistant") refreshFiles();
    scrollDown();
    if (item.type === "card") { markTitle(); updateSettingsAlert(); api("/api/state").then(syncRoster); if (window.OhbubaHistory) window.OhbubaHistory.refresh(); }
  }
  function workList() {  // 이어지는 작업 줄은 한 묶음(접을 수 있음)
    var last = chat.lastElementChild;
    if (last && last === progressNode) last = last.previousElementSibling;
    if (!last || !last.classList.contains("steps-group")) {
      last = el("details", "steps-group"); last.open = true;
      last.appendChild(el("summary", "", "작업 과정")); last.appendChild(el("div", "steps-list"));
      chat.appendChild(last);
    }
    return last.querySelector(".steps-list");
  }

  // 중지하면 열려 있던 승인 카드는 더 쓸 수 없다. 버튼을 없애고 "중단됨"으로 바꾼다
  function closeOpenCards() {
    Array.prototype.forEach.call(document.querySelectorAll("#chat .card .slot"), function (slot) {
      if (!slot.querySelector("button")) return;
      slot.textContent = ""; slot.appendChild(el("div", "done", "중단됨(실행하지 않았습니다)"));
    });
  }

  function syncPendingCardQueue() {  // 승인 카드는 한 장씩 보여 주고 기다리는 수를 함께 표시(5단계 다)
    var cards = Array.prototype.slice.call(document.querySelectorAll("#chat .card[data-card-state='pending']"));
    var waiting = Math.max(0, cards.length - 1);
    cards.forEach(function (node, idx) {
      node.classList.toggle("card-queued", idx > 0);
      var badge = node.querySelector(".card-waiting-badge");
      if (badge) {
        badge.hidden = idx > 0 || waiting <= 0;
        if (!badge.hidden) badge.textContent = "기다리는 카드 " + waiting + "장";
      }
    });
  }
  function renderMoveBatch(m) {  // 파일 이동 목록과 [중지]·[전체 되돌리기] 카드(5단계 다)
    var node = el("div", "card move-batch-card");
    fillMoveBatch(node, m);
    return node;
  }
  function fillMoveBatch(node, m) {
    node.textContent = "";
    var entries = m.entries || [], moved = entries.filter(function (e) { return e.status === "moved"; }).length;
    var skipped = entries.filter(function (e) { return e.status !== "moved" && e.status !== "planned" && e.status !== "undone"; }).length;
    node.appendChild(el("h3", "", "파일 이동 · " + (m.status || "running")));
    node.appendChild(el("div", "meta", "총 " + entries.length + "개 · 이동 " + moved + "개 · 건너뜀/충돌 " + skipped + "개"));
    var ul = el("ul", "move-list");
    entries.slice(0, 20).forEach(function (e) {
      var li = el("li", "move-item move-st-" + (e.status || "planned"));
      li.textContent = "[" + (e.status || "planned") + "] " + e.src + " -> " + e.dst + (e.reason ? " (" + e.reason + ")" : "");
      ul.appendChild(li);
    });
    if (entries.length > 20) ul.appendChild(el("li", "move-item", "… 외 " + (entries.length - 20) + "건"));
    node.appendChild(ul);
    var acts = el("div", "move-actions"), note = el("div", "hint");
    function press(button, path) {  // 이 두 요청도 CSRF 확인 값이 필요하다
      button.disabled = true;
      function failed(text) { note.textContent = text || "처리하지 못했어요."; button.disabled = false; }
      connectPost(path, { batch_id: m.batch_id }).then(function (r) { if (!r.ok) failed(r.error); }, function () { failed(); });
    }
    var stopBtn = el("button", "small", "중지"); stopBtn.type = "button";
    stopBtn.disabled = m.status !== "running";
    stopBtn.onclick = function () { press(stopBtn, "/api/moves/stop"); };
    var undoBtn = el("button", "small", "전체 되돌리기"); undoBtn.type = "button";
    undoBtn.disabled = moved === 0 || m.status === "undone";
    undoBtn.onclick = function () { press(undoBtn, "/api/moves/undo"); };
    acts.appendChild(stopBtn); acts.appendChild(undoBtn);
    node.appendChild(acts); node.appendChild(note);
  }
  function renderAutoCard(text) {  // 서버가 보낸 알림 글("…진행합니다: 제목\n  명령\n  위험: …\n  요청 출처: …")을 카드 모양으로 바꾼다(글자만 쓴다)
    var lines = String(text).split("\n").map(function (l) { return l.trim(); }), head = lines[0] || "";
    var auto = head.indexOf("자동 모드로") === 0, node = el("div", "card auto-card");
    node.appendChild(el("h3", "", (auto ? "자동 승인됨 · " : head.indexOf("묻지 않고") === 0 ? "묻지 않고 진행했어요 · " : "요청하신 대로 진행했어요 · ") + head.replace(/^[^:]*: /, "")));
    if (lines[1]) node.appendChild(el("pre", "", lines[1]));
    lines.slice(2).forEach(function (l) { if (l) node.appendChild(el("div", "meta", l)); });
    return node;
  }
  function renderCard(c) {
    if (c.skill_review) return renderSkillCard(c);
    if (c.knowhow) return renderKnowhowCard(c);
    if (c.plan_grant) return renderPlanGrantCard(c);
    var node = el("div", "card " + (c.risk === "high" ? "high" : ""));
    if (c.mismatch) node.appendChild(el("div", "warn", "⚠ " + c.mismatch));
    if (c.conversation_label) node.appendChild(el("div", "meta conv-line", "대화: " + c.conversation_label));  // 대화가 둘 이상일 때만 온다
    node.dataset.cardState = c.state || "pending";
    var waitBadge = el("div", "meta card-waiting-badge", "");
    waitBadge.hidden = !(c.waiting_cards > 0);
    if (c.waiting_cards > 0) waitBadge.textContent = "기다리는 카드 " + c.waiting_cards + "장";
    node.appendChild(waitBadge);
    node.appendChild(el("h3", "", "승인 요청 · " + c.title));
    var plain = c.plain || (/작업 세트 상한/.test(c.title) ? "대화가 길어져 AI에게 더 많은 내용을 보냅니다. 비용이 조금 더 듭니다. 모르겠으면 승인해도 됩니다(작업 폴더 밖에는 영향이 없습니다)." : "");
    if (plain) node.appendChild(el("div", "card-plain", plain));
    if (c.risk_text) node.appendChild(el("div", "meta risk", "위험 표시: " + c.risk_text));
    node.appendChild(el("pre", "", c.command_text));
    if (c.redacted) node.appendChild(el("div", "meta", "비밀 값처럼 보이는 부분은 가렸습니다."));
    var more = el("details", "card-more"); more.appendChild(el("summary", "", "자세히 보기(영향, 출처, 확인 코드)"));
    more.appendChild(el("div", "meta", "예상 영향: " + c.impact + " · 되돌릴 수 있나: " + c.reversible));
    if (c.origin_text) more.appendChild(el("div", "meta", "요청 출처: " + c.origin_text));
    (c.reasons || []).forEach(function (r) { more.appendChild(el("div", "meta", "이유: " + r)); });
    more.appendChild(el("div", "meta", "확인 코드(해시) " + c.hash_prefix));
    if ((c.diff || []).length) {
      node.appendChild(el("div", "meta", "변경 미리보기"));
      node.appendChild(el("pre", "diff", c.diff.join("\n") + (c.diff_more ? "\n… 외 " + c.diff_more + "줄(자세히)" : "")));
    }
    if (c.dry_run) node.appendChild(el("pre", "", c.dry_run));
    if (c.model_note) node.appendChild(el("div", "meta note", "모델의 설명(참고): " + c.model_note));
    node.appendChild(el("div", "meta card-ask", "이 작업을 해도 되는지 확인하세요. 무엇인지 모르겠으면 거절하세요."));
    node.appendChild(more);
    var slot = el("div", "slot"); node.appendChild(slot); fillCard(node, c); return node;
  }

  // 스킬 검토 카드(2-E). 위험 힌트 띠는 맨 위에 고정하고 승인 버튼 바로 위에 한 번 더 보인다. 색만이 아니라 아이콘과 글자로 구분한다
  function hintBand(r, cls) {
    var hints = r.hints || [], warn = hints.filter(function (h) { return h.level === "경고"; }).length;
    var band = el("div", "hint-band " + (hints.length ? (warn ? "lvl-warn" : "lvl-caution") : "lvl-none") + (cls ? " " + cls : ""));
    band.setAttribute("role", hints.length ? "alert" : "status");
    band.appendChild(el("span", "hb-icon", hints.length ? (warn ? "⚠" : "ⓘ") : "✓"));
    band.appendChild(el("span", "hb-text", r.band));
    return band;
  }
  // 노하우 저장 카드: 한 줄을 고쳐서 바로 승인한다
  function renderKnowhowCard(c) {
    var k = c.knowhow, node = el("div", "card");
    if ((c.reasons || []).length > 1) node.appendChild(el("div", "warn", "⚠ " + c.reasons[1]));
    node.appendChild(el("h3", "", "노하우 저장 · " + k.where));
    node.appendChild(el("div", "meta", k.when));
    if (k.source) node.appendChild(el("div", "meta", "출처: " + k.source));
    var ta = el("textarea", "knowhow-text"); ta.value = k.text; ta.rows = 2; ta.maxLength = 200;
    ta.setAttribute("aria-label", "저장할 노하우(고칠 수 있습니다)"); node.appendChild(ta);
    node.appendChild(el("div", "slot")); fillKnowhowCard(node, c); return node;
  }
  function fillKnowhowCard(node, c) {
    var slot = node.querySelector(".slot"), ta = node.querySelector(".knowhow-text"); slot.textContent = "";
    if (c.state !== "pending") {
      ta.disabled = true;
      slot.appendChild(el("div", "done", ({ approved: "저장을 승인함", denied: "거절됨", expired: "만료됨", stopped: "중단됨" })[c.state] || c.state)); return;
    }
    if (!c.can_approve) { slot.appendChild(el("div", "blocked", c.blocked_reason || "이 컴퓨터에서 승인해 주세요")); ta.disabled = true; return; }
    var row = el("div", "row"), no = el("button", "danger", "거절"), yes = el("button", "ok", "저장");
    no.onclick = function () { decide(c, false, "", "", "alt"); };
    yes.onclick = function () { decide(c, true, "", "", "", "", [], [], ta.value.trim()); };
    row.appendChild(no); row.appendChild(yes); slot.appendChild(row);
  }
  function renderPlanGrantCard(c) {
    var pg = c.plan_grant, node = el("div", "card");
    node.appendChild(el("div", "warn", "⚠ " + (pg.warning || "")));
    node.appendChild(el("h3", "", "승인 요청 · 계획 단위 승인"));
    node.appendChild(el("div", "meta", "작업 폴더: " + (pg.workspace || "") + " · 최대 " + (pg.max_minutes || 240) + "분 / " + (pg.max_runs || 200) + "회"));
    var list = el("div", "pg-groups");
    (pg.groups || []).forEach(function (g) {
      var lbl = el("label", "check");
      var cb = document.createElement("input");
      cb.type = "checkbox";
      cb.value = g.id;
      cb.checked = !!g.default_checked;
      lbl.appendChild(cb);
      lbl.appendChild(document.createTextNode(" " + g.label + " — " + g.detail));
      list.appendChild(lbl);
    });
    node.appendChild(list);
    node.appendChild(el("div", "slot"));
    fillPlanGrantCard(node, c);
    return node;
  }
  function fillPlanGrantCard(node, c) {
    var slot = node.querySelector(".slot"); slot.textContent = "";
    if (c.state !== "pending") {
      slot.appendChild(el("div", "done", ({ approved: "승인됨", denied: "거절됨", expired: "만료됨", stopped: "중지됨" })[c.state] || c.state));
      return;
    }
    var row = el("div", "row");
    var ok = el("button", "primary", "선택한 명령군 허용");
    var no = el("button", "danger", "거절(명령마다 묻기)");
    ok.onclick = function () {
      var checked = Array.prototype.slice.call(node.querySelectorAll(".pg-groups input[type=checkbox]:checked")).map(function (i) { return i.value; });
      sendApprove(c, true, "", "", [], "approve", "", checked);
    };
    no.onclick = function () { sendApprove(c, false, "", "", [], "deny", "", []); };
    row.appendChild(ok); row.appendChild(no);
    slot.appendChild(row);
  }
  function renderSkillCard(c) {
    var r = c.skill_review, node = el("div", "card skill-card");
    node.appendChild(hintBand(r, "sticky"));
    var isTool = r.kind === "도구";
    if (r.rows) return renderRowsCard(c, r, node);  // 외부 앱 설치·도구 검토 카드
    node.appendChild(el("h3", "", (isTool ? "도구 검토 · " : "스킬 검토 · ") + r.name + " (" + r.mode_label + ")"));
    if (!r.requested) node.appendChild(el("div", "warn strong", "⚠ " + r.request_text));
    if (isTool && r.no_sandbox) node.appendChild(el("div", "warn strong", "⚠ " + r.no_sandbox));
    var dl = el("dl", "skill-meta");
    var rows = isTool ?
      [["종류", r.kind], ["모델에게 보이는 이름", r.model_name], ["설명", r.description], ["쓰지 말 상황", r.not_for],
       ["실효 위험", r.effective_risk], ["선언한 위험", r.declared_risk], ["입력", r.inputs], ["경로 인자", r.path_params],
       ["실행 명령", r.command], ["넘기는 환경 변수", r.env], ["네트워크", r.network], ["예약·원격", r.schedule_remote],
       ["시간 제한", r.timeout], ["신규·수정", r.mode_label], ["비슷한 도구", r.similar_text],
       ["이번 메시지의 만들기 요청", r.requested ? "있음" : "없음"]] :
      [["종류", r.kind], ["설명", r.description], ["목록 한 줄", r.summary]].concat(r.summary_change ? [["목록 한 줄 바뀜", r.summary_change]] : []).concat([["쓰지 말 상황", r.not_for]], r.apps ? [["쓰는 외부 앱", r.apps]] : [], [["신규·수정", r.mode_label],
       ["비슷한 스킬", r.similar_text], ["이번 메시지의 만들기 요청", r.requested ? "있음" : "없음"]]);
    rows.concat(
      r.source ? [["가져온 곳", r.source + " · 해시 " + String(r.source_hash || "").slice(0, 12)]] : []).forEach(function (kv) {
      dl.appendChild(el("dt", "", kv[0])); dl.appendChild(el("dd", "", kv[1] || ""));
    });
    node.appendChild(dl);
    var hints = r.hints || [];
    if (hints.length) {
      var hl = el("ul", "hint-list");
      hints.forEach(function (h) {
        var li = el("li"), b = el("button", "link", (h.level === "경고" ? "⚠ 경고" : "ⓘ 주의") + " · " + h.file + " " + h.line + "줄: " + h.why);
        b.type = "button";
        b.onclick = function () { var t = node.querySelector('[data-line="' + h.file + ":" + h.line + '"]'); if (t) { t.scrollIntoView({ block: "center" }); t.classList.add("flash"); } };
        li.appendChild(b); hl.appendChild(li);
      });
      node.appendChild(hl);
    }
    if (r.diff) { node.appendChild(el("div", "meta", "이전 승인 버전과의 차이")); node.appendChild(el("pre", "diff", r.diff)); }
    var full = el("details", "skill-full"); full.appendChild(el("summary", "", "전문 펼치기"));
    Object.keys(r.files || {}).sort().forEach(function (rel) {
      full.appendChild(el("div", "meta", rel));
      var pre = el("pre", "numbered");
      String(r.files[rel]).split("\n").forEach(function (line, i) {
        var row = el("span", "ln"); row.dataset.line = rel + ":" + (i + 1);
        row.appendChild(el("span", "no", String(i + 1))); row.appendChild(document.createTextNode(line + "\n")); pre.appendChild(row);
      });
      full.appendChild(pre);
    });
    node.appendChild(full);
    if (hints.length) full.open = true;  // 힌트를 누르면 그 줄로 가야 하므로 힌트가 있으면 펼쳐 둔다
    if (isTool) {
      var risks = el("div", "warn"); risks.appendChild(el("div", "", "남은 위험"));
      var ul = el("ul"); (r.remaining_risks || []).forEach(function (t) { ul.appendChild(el("li", "", t)); }); risks.appendChild(ul);
      node.appendChild(risks);
      if (r.new_conversation) node.appendChild(el("div", "meta", r.new_conversation));
    }
    node.appendChild(el("div", "meta", "확인 코드(해시) " + c.hash_prefix));
    var slot = el("div", "slot"); node.appendChild(slot); fillSkillCard(node, c); return node;
  }
  function renderRowsCard(c, r, node) {  // 코드가 만든 (이름, 값) 줄과 남은 위험, 전문(app.yaml)
    node.appendChild(el("h3", "", r.kind + " · " + r.name + " (" + r.mode_label + ")"));
    (r.warnings || []).forEach(function (w) { node.appendChild(el("div", "warn strong", "⚠ " + w)); });
    if (r.no_sandbox) node.appendChild(el("div", "warn strong", "⚠ " + r.no_sandbox));
    var dl = el("dl", "skill-meta");
    r.rows.forEach(function (kv) { dl.appendChild(el("dt", "", kv[0])); dl.appendChild(el("dd", "", kv[1] || "")); });
    node.appendChild(dl);
    Object.keys(r.files || {}).sort().forEach(function (rel) {
      var full = el("details", "skill-full"); full.appendChild(el("summary", "", rel + " 펼치기"));
      full.appendChild(el("pre", "", String(r.files[rel]))); node.appendChild(full);
    });
    var risks = el("div", "warn"); risks.appendChild(el("div", "", "남은 위험"));
    var ul = el("ul"); (r.remaining_risks || []).forEach(function (t) { ul.appendChild(el("li", "", t)); }); risks.appendChild(ul);
    node.appendChild(risks);
    if (r.new_conversation) node.appendChild(el("div", "meta", r.new_conversation));
    node.appendChild(el("div", "meta", "확인 코드(해시) " + c.hash_prefix));
    var slot = el("div", "slot"); node.appendChild(slot); fillSkillCard(node, c); return node;
  }
  function fillSkillCard(node, c) {
    var slot = node.querySelector(".slot"), r = c.skill_review; slot.textContent = "";
    if (c.state !== "pending") {
      var label = { approved: "승인됨", denied: "처리됨(수정 요청 또는 거절)", expired: "만료됨(설정 → 도구와 예약 → 스킬과 도구의 [검토]로 다시 열 수 있습니다)", used: "처리됨" }[c.state] || c.state;
      slot.appendChild(el("div", "done", label)); return;
    }
    if (!c.can_approve) {
      slot.appendChild(el("div", "blocked", c.blocked_reason || "이 컴퓨터에서 검토해 주세요"));
      var dis = el("button", "", "이 컴퓨터에서 검토"); dis.disabled = true; slot.appendChild(dis); return;
    }
    var reasonLab = el("label", "meta", "수정 요청 이유(모델에게 데이터로 전달) "); var reasonIn = el("input");
    reasonIn.maxLength = 300; reasonIn.autocomplete = "off"; reasonLab.appendChild(reasonIn); slot.appendChild(reasonLab);
    slot.appendChild(hintBand(r, "again"));
    var actions = el("div", "actions");
    var rej = el("button", "", "거절"), chg = el("button", "", "수정 요청"), yes = el("button", "ok", "승인");
    // 도구의 읽기 확인 상자는 선택이다(체크하면 실효 위험을 읽기로 낮춘다). 승인에 꼭 눌러야 하는 상자는 없다
    var boxes = {};
    (r.checks_optional || []).forEach(function (key) {
      var row = el("label", "row small"), cb = el("input"); cb.type = "checkbox"; boxes[key] = cb;
      row.appendChild(cb); row.appendChild(el("span", "", r.read_check_text));
      slot.insertBefore(row, slot.querySelector(".hint-band.again"));
    });
    if ((r.tool_checks || []).length) {  // 외부 앱 도구 검토: 도구마다 "읽기 전용, 묻지 않음"
      var group = el("div", "batch-items");
      group.appendChild(el("div", "warn", r.tool_checks_note));
      r.tool_checks.forEach(function (t) {
        var row = el("label", "row small"), cb = el("input"); cb.type = "checkbox"; cb.checked = !!t.checked; boxes[t.key] = cb;
        row.appendChild(cb); row.appendChild(el("span", "", "읽기 전용, 묻지 않음: " + t.label)); group.appendChild(row);
      });
      slot.insertBefore(group, slot.querySelector(".hint-band.again"));
    }
    function picked() { return Object.keys(boxes).filter(function (k) { return boxes[k].checked; }); }
    if (r.kind === "스킬") {  // F3 [모델 의견 보기]: 누를 때만 모델 1번. 의견은 일반 글자로만 보이고 판정·해시·승인 버튼과 무관
      var opBox = el("div", "opinion-box"), opBtn = el("button", "small", "모델 의견 보기"), opBusy = false;
      opBtn.type = "button";
      opBtn.onclick = function () {
        if (opBusy) return;  // 진행 중이면 무시(호출이 겹쳐 늘지 않게)
        opBusy = true; opBtn.disabled = true; opBox.textContent = "모델을 1번 호출합니다(예상 호출 1회).";
        (csrf ? Promise.resolve() : api("/api/connections").then(function (x) { if (x.csrf) csrf = x.csrf; }))
          .then(function () { return connectPost("/api/skills", { op: "opinion", id: r.draft_id }); })
          .then(function (x) {
            opBox.textContent = "";
            if (x.error) { opBox.appendChild(el("div", "warn", x.error)); return; }
            opBox.appendChild(el("div", "meta", x.header));
            opBox.appendChild(el("pre", "opinion", x.opinion || ""));
          }, function () { opBox.textContent = "모델 의견을 받지 못했습니다."; })
          .then(function () { opBusy = false; opBtn.disabled = false; });
      };
      slot.appendChild(opBtn); slot.appendChild(opBox);
    }
    rej.onclick = function () { decide(c, false, "", false, "alt"); };
    chg.onclick = function () { if (!reasonIn.value.trim()) { reasonIn.focus(); reasonIn.placeholder = "이유를 적어 주세요"; return; } decide(c, false, "", false, "", reasonIn.value); };
    yes.onclick = function () { decide(c, true, "", "", "", "", [], picked()); };
    actions.appendChild(rej); actions.appendChild(chg); actions.appendChild(yes); slot.appendChild(actions);
  }

  function fillCard(node, c) {
    if (c.skill_review) return fillSkillCard(node, c);
    if (c.knowhow) return fillKnowhowCard(node, c);
    if (c.plan_grant) return fillPlanGrantCard(node, c);
    var slot = node.querySelector(".slot"); slot.textContent = "";
    if (c.state !== "pending") {
      var label = { approved: "승인됨", denied: "거절됨", expired: "만료됨. 같은 요청을 다시 보내면 새 카드가 뜹니다", used: "이미 닫힌 카드입니다. 실행하지 않았습니다.", stopped: "중단됨(실행하지 않았습니다)" }[c.state] || c.state;
      slot.appendChild(el("div", "done", label)); return;
    }
    var leftEl = el("div", "meta card-left"); leftEl.dataset.expires = String(c.expires_at); showLeft(leftEl);
    slot.appendChild(leftEl);
    if (!c.can_approve) {
      slot.appendChild(el("div", "blocked", c.blocked_reason || "컴퓨터에서 승인"));
      var dis = el("button", "", "컴퓨터에서 승인"); dis.disabled = true; slot.appendChild(dis); return;
    }
    var confirmInput = null;
    if (c.confirm_chars) {
      var lab = el("label", "meta", "해시 앞 " + c.confirm_chars + "자 입력"); confirmInput = el("input"); confirmInput.maxLength = 16;
      confirmInput.autocomplete = "off"; lab.appendChild(confirmInput); slot.appendChild(lab);
    }
    var checks = [];  // 묶음 카드: 항목마다 체크(풀면 그 항목은 하지 않는다)
    if ((c.items || []).length) {
      var list = el("div", "batch-items");
      c.items.forEach(function (it) {
        var row = el("label", "row small"); var cb = el("input"); cb.type = "checkbox"; cb.checked = true; checks.push(cb);
        row.appendChild(cb); row.appendChild(el("span", "", it.label)); list.appendChild(row);
        if (it.preview) list.appendChild(el("pre", "diff", it.preview));
      });
      slot.appendChild(list);
    }
    var reasonLab = el("label", "meta", "거절하는 이유(선택, 모델에게 참고로만 전달됩니다) "); var reasonIn = el("input");
    reasonIn.maxLength = 300; reasonIn.autocomplete = "off"; reasonLab.appendChild(reasonIn); slot.appendChild(reasonLab);
    var actions = el("div", "actions");
    var no = el("button", "", "거절"), yes = el("button", "ok", "허용");
    if (c.no_label) no.textContent = c.no_label;
    if (c.ok_label) yes.textContent = c.ok_label;
    no.onclick = function () { decide(c, false, "", false, "", reasonIn.value); };
    yes.onclick = function () { decide(c, true, confirmInput ? confirmInput.value : "", "", "", "", excludedOf(checks)); };
    actions.appendChild(no);
    if (c.alt) { var alt = el("button", "alt", c.alt); alt.onclick = function () { decide(c, false, "", false, "alt"); }; actions.appendChild(alt); }
    actions.appendChild(yes); slot.appendChild(actions);
    var NAMES = { session: "이번 대화 허용", folder: "이 폴더 허용(30일)", global: "모든 폴더 허용(90일)" };
    if ((c.remember_scopes || []).length) {  // 규칙 버튼: 똑같은 명령은 처음부터 "이번 대화", 나머지는 여러 번 허용한 뒤
      var onlySession = c.remember_scopes.length === 1 && c.remember_scopes[0] === "session";
      var rules = el("div", "actions"); rules.appendChild(el("span", "meta", onlySession
        ? "똑같은 명령을 이 대화가 끝날 때까지(새 대화를 시작하거나 OhBuba를 다시 시작할 때까지) 묻지 않게 할까요? "
        : "자주 허용하셨어요. 같은 요청을 다시 묻지 않게 할까요? "));
      rules.appendChild(el("span", "hint", "폴더 허용은 새 대화에서도 유지돼요."));
      c.remember_scopes.forEach(function (sc) {
        var b = el("button", "small", NAMES[sc] || sc);
        b.onclick = function () {
          function go() { decide(c, true, confirmInput ? confirmInput.value : "", sc, "", "", excludedOf(checks)); }
          if (sc !== "global") return go();
          ask("모든 폴더에서 같은 요청을 묻지 않게 됩니다. 계속할까요?").then(function (ok) { if (ok) go(); });
        };
        rules.appendChild(b);
      });
      slot.appendChild(rules);
    }
  }

  function showLeft(node) {  // 남은 시간은 그릴 때와 30초마다 다시 센다(만료되면 서버가 카드를 '만료됨'으로 바꾼다)
    var left = Math.max(0, Math.round(Number(node.dataset.expires) - Date.now() / 1000));
    node.textContent = left > 0 ? Math.ceil(left / 60) + "분 남음" : "곧 만료됩니다";
  }
  setInterval(function () { Array.prototype.forEach.call(document.querySelectorAll(".card-left"), showLeft); }, 30000);
  function excludedOf(checks) { var out = []; checks.forEach(function (cb, i) { if (!cb.checked) out.push(i); }); return out; }
  function decide(c, approved, confirm, remember, choice, reason, excluded, checks, text) {
    var entry = items[c.seq], slot = entry && entry.node.querySelector(".slot");
    var locked = slot ? Array.prototype.filter.call(slot.querySelectorAll("button"), function (b) { return !b.disabled; }) : [];
    locked.forEach(function (b) { b.disabled = true; });  // 답이 올 때까지 단추를 잠근다(두 번 눌러 두 번 보내지 않게)
    if (slot) slot.appendChild(el("div", "meta card-busy", "처리 중…"));
    function unlock() {
      locked.forEach(function (b) { b.disabled = false; });
      var busy = slot && slot.querySelector(".card-busy"); if (busy) busy.remove();
    }
    api("/approve", { card_id: c.card_id, approved: approved, confirm: confirm, remember: remember || "", excluded: excluded || [], choice: choice || "", reason: reason || "", checks: checks || [], text: text || "" }).then(function (r) {
      if (r.result === "approved" || r.result === "denied" || r.result === "expired" || r.result === "used") return;  // 카드는 서버의 갱신으로 다시 그려진다
      unlock();
      if (slot) slot.appendChild(el("div", "blocked", r.message || r.error || r.result));
    }, unlock);
  }

  // 멈춤 제안 카드(2F-50 PR-2): 숫자와 글은 서버(코드)가 계산해 보낸 것만 그린다. 단추는 카드 번호와 동작 이름만 보낸다
  function renderStopCard(item) { var node = el("div", "stopcard"); fillStopCard(node, item); return node; }
  function fillStopCard(node, item) {
    node.textContent = "";
    node.setAttribute("role", "group"); node.setAttribute("aria-label", "멈춤 제안");
    node.appendChild(el("div", "stopcard-title", item.title || ""));
    var note = el("div", "hint");
    var pending = item.state === "pending";
    if (item.result) note.textContent = item.result;
    else if (item.can_raise) note.textContent = item.before + " → " + item.after + (item.capped ? " (이 값이 상한이에요)" : "");
    else note.textContent = item.note || "";
    if (item.can_raise || item.result || item.note) node.appendChild(note);
    var row = el("div", "stopcard-actions");
    function press(op, extra) {
      Array.prototype.forEach.call(row.querySelectorAll("button"), function (b) { b.disabled = true; });
      connectPost("/api/stopcard", Object.assign({ id: item.card_id, op: op }, extra || {})).then(function (r) {
        if (!r.ok) { note.textContent = r.message || r.error || "처리하지 못했어요."; node.appendChild(note); }
        Array.prototype.forEach.call(row.querySelectorAll("button"), function (b) { b.disabled = false; });
      }, function () { Array.prototype.forEach.call(row.querySelectorAll("button"), function (b) { b.disabled = false; }); });
    }
    function button(text, op, cls, extra) { var b = el("button", cls || "small", text); b.type = "button"; b.onclick = function () { press(op, extra); }; row.appendChild(b); }
    if (pending && item.can_raise) { button("늘려서 계속", "apply", "primary", { resume: true }); button("그대로 두기", "dismiss"); }
    else if (pending) button("확인", "dismiss");
    else if (item.state === "applied") button("원래대로", "undo");
    if (row.children.length) node.appendChild(row);
  }
  // 금지한 파일을 셸 명령이 바꿨을 때(작업 설계서 3단계): 알리고 [되돌리기]만 준다. 단추는 항목 번호만 보낸다
  function renderUndoCard(item) {
    var node = el("div", "stopcard"); node.setAttribute("role", "group"); node.setAttribute("aria-label", "금지한 파일 변경");
    node.appendChild(el("div", "stopcard-title", item.title || ""));
    node.appendChild(el("div", "hint", (item.files || []).join(", ")));
    var note = el("div", "hint"), row = el("div", "stopcard-actions"), b = el("button", "small", "되돌리기"); b.type = "button";
    b.onclick = function () {
      b.disabled = true;
      connectPost("/api/prohibit-undo", { id: item.card_id }).then(function (r) {
        note.textContent = r.message || r.error || "처리하지 못했어요."; if (!r.ok) b.disabled = false; else row.remove();
      }, function () { note.textContent = "처리하지 못했어요."; b.disabled = false; });
    };
    row.appendChild(b); node.appendChild(row); node.appendChild(note); return node;
  }
  var NOTICE_MARKS = { irrelevant: "무관함", real: "실제 문제였음" };
  function fillNoticeCard(node, item) {  // 알림 카드(하네스 묶음 3). 누르지 않아도 된다. 다시 누르면 마지막 선택으로 바뀐다
    node.textContent = "";
    node.appendChild(el("div", "noticecard-text", item.text));
    var row = el("div", "noticecard-actions"), note = el("span", "hint", "");
    (item.buttons || []).forEach(function (mark) {
      var b = el("button", "small" + (item.mark === mark ? " picked" : ""), NOTICE_MARKS[mark] || mark); b.type = "button";
      b.setAttribute("aria-pressed", item.mark === mark ? "true" : "false");
      b.onclick = function () {
        connectPost("/api/notice-mark", { id: item.notice_id, mark: mark }).then(function (r) {
          if (!r.ok) { note.textContent = r.error || "처리하지 못했어요."; return; }
          item.mark = r.mark; fillNoticeCard(node, item);
        }, function () { note.textContent = "처리하지 못했어요."; });
      };
      row.appendChild(b);
    });
    row.appendChild(note); node.appendChild(row);
  }
  function applyUpdate(u) {
    var entry = items[u.seq]; if (!entry) return;
    Object.assign(entry.item, u);
    if (entry.item.type === "assistant") { var check = entry.node.querySelector(".answer-check"); if (check) fillCheck(check, entry.item); return; }
    if (entry.item.type === "card") { if (u.alerted) ring(entry.item); markTitle(); }
    if (entry.item.type === "stopcard") { fillStopCard(entry.node, entry.item); return; }
    if (entry.item.type === "noticecard") { fillNoticeCard(entry.node, entry.item); return; }
    if (entry.item.type === "move_batch") { fillMoveBatch(entry.node, entry.item); return; }
    if (entry.item.type === "card") { entry.node.dataset.cardState = entry.item.state || ""; fillCard(entry.node, entry.item); syncPendingCardQueue(); updateSettingsAlert(); if (window.OhbubaHistory) window.OhbubaHistory.refresh(); }
  }

  var esRetry = 0, esTimer = null, sessionOver = false;
  // 세션이 끝나면(서버를 다시 켜 쿠키가 무효가 됨 등) 실시간 연결은 다시 붙어도 계속 거절된다. 고정 띠로 알리고 다시 붙지 않는다
  function sessionEnded(message) {
    if (sessionOver) return;
    sessionOver = true; window.OhbubaSessionOver = true;  // 주기적으로 도는 요청(모델·상태·예약·기록 갱신)도 멈춘다
    if (es) es.close();
    if (esTimer) { clearTimeout(esTimer); esTimer = null; }
    $("session-ended-text").textContent = "세션이 끝났습니다. " + (message || "화면을 새로 고쳐 다시 여세요");
    $("session-ended").hidden = false;
  }
  $("session-reload").onclick = function () { location.reload(); };
  document.addEventListener("ohbuba-session-ended", function (e) { sessionEnded(e.detail); });  // history.js가 401을 받았을 때
  function connect() {
    esTimer = null;
    if (sessionOver) return;
    es = new EventSource("/events?after=" + lastSeq);
    es.onopen = function () { esRetry = 0; setOffline(false); };
    es.onerror = function () {  // 끊기면 표시를 바꾸고, 점점 길게(최대 30초) 기다렸다가 다시 붙는다
      setOffline(true);
      es.close();
      api("/api/state").catch(function () {});  // EventSource는 응답 코드를 알려 주지 않는다. 401이면 api()가 세션 끝남을 띄운다
      if (!esTimer && !sessionOver) esTimer = setTimeout(connect, Math.min(30000, 1000 * Math.pow(2, esRetry++)));
    };
    es.addEventListener("item", function (e) {
      var d = JSON.parse(e.data); lastSeq = Math.max(lastSeq, d.seq); if (!items[d.seq]) render(d);
      refreshIntent();
      if ((d.type === "assistant" || d.type === "user") && window.OhbubaHistory) window.OhbubaHistory.refresh();  // 목록의 시각·상태를 새로 읽는다
    });
    es.addEventListener("reset", function (e) {  // 대화가 바뀜(/정리, 새 대화, 이어가기): 화면의 대화를 비운다
      chat.textContent = ""; items = {}; markTitle(); progressNode = null; modelDirty = false; loadModel(); loadHome();  // 새 대화는 기본 모델로 돌아가므로 [적용] 전의 고름은 버린다
      if (JSON.parse(e.data).multi) { progressData = null; $("progress-line").hidden = true; showStop(false); $("app").classList.remove("awaiting"); }  // 앞 대화의 진행 표시는 지운다
      intentSeen = ""; intentChecked = {}; drawIntent(null); refreshIntent();
      lastResetAt = Date.now(); if (pastPending) { var p = pastPending; pastPending = null; drawPast(p); cardsLast(); }
      if (window.OhbubaHistory) window.OhbubaHistory.refresh();
    });
    es.addEventListener("update", function (e) { var d = JSON.parse(e.data); lastSeq = Math.max(lastSeq, +e.lastEventId || 0); applyUpdate(d); });
    es.addEventListener("progress", function (e) { var d = JSON.parse(e.data); lastSeq = Math.max(lastSeq, d.seq); setProgress(d.text); refreshIntent(); });
    es.addEventListener("progress_state", function (e) { showProgress(JSON.parse(e.data)); });
  }
  var lastResetAt = 0, pastPending = null;
  function cardsLast() {  // 남아 있는 승인 대기 카드(다른 대화의 것)는 다시 그린 지난 대화 아래에 둔다
    cardEntries().forEach(function (e) { if (e.item.state === "pending") { chat.appendChild(e.node); scrollDown(); } });
  }
  function drawPast(messages) {  // 지난 대화를 읽기용으로 다시 그린다(저장된 기록이 그대로. 새 항목이 아니라서 번호를 두지 않는다)
    var note = el("div", "notice info", "지난 대화에서 이어갑니다. 아래에 이어서 말씀하세요."); noticeIcon(note); chat.appendChild(note);
    messages.forEach(function (m) { chat.appendChild(pastNode(m)); });
    scrollDown();
  }
  function pastNode(m) {  // 저장된 메시지 한 개의 모양. 이어 가는 대화와 읽기 전용 보기가 같이 쓴다
    if (m.role === "user") return el("div", "msg me", m.text);
    var n = el("div", "msg bot"), body = el("div", "body", m.text);
    if (m.html) { body.innerHTML = m.html; foldWork(body); }  // render()와 같이 서버가 이스케이프해 만든 HTML만. 없으면(이전 서버) 글자 그대로
    n.appendChild(body); return n;
  }
  window.OhbubaChat = { hasMessages: function () { return !!chat.querySelector(".msg"); }, say: function (text) { setProgress(text); },
    showIfEmpty: function (messages) { if (!chat.querySelector(".msg")) drawPast(messages); },
    showPast: function (messages, startedAt) {  // 대화 바꾸기(reset)가 이미 왔으면 바로, 아직이면 오는 대로 그린다
    if (lastResetAt >= startedAt) { drawPast(messages); cardsLast(); } else pastPending = messages;
  } };
  window.OhbubaChat.pastNode = pastNode;
  var progressNode = null;
  function setProgress(text) {
    if (!progressNode) { progressNode = el("div", "notice"); chat.appendChild(progressNode); }
    progressNode.textContent = text; noticeIcon(progressNode); chat.appendChild(progressNode); scrollDown();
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
    if (runActive) showStop(true);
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
  var sending = false;
  // 멈춘 작업 이어 가기(점검 A 중간 15). 어느 명령(/재개 · /계속)인지는 서버가 고른다
  function resumeButton() {
    var b = el("button", "primary small", "이어 가기"); b.type = "button";
    b.onclick = function () {
      b.disabled = true;
      api("/api/state").then(function (s) {
        if (!s.resume) { b.textContent = "이어 갈 작업이 없습니다"; return; }
        return api("/command", { text: s.resume, attachments: [] }).then(function (r) {
          if (r.error) { setProgress(r.error); b.disabled = false; return; }
          b.textContent = "이어 가는 중";
        });
      }, function () { b.disabled = false; });
    };
    return b;
  }
  function send() {  // 서버가 받은 것(run·queued)을 확인한 뒤에만 입력창과 첨부를 비운다. 못 보내면 글이 그대로 남는다
    var text = input.value.trim();
    if (!text && !staged.length) { if (!sending) setProgress("내용을 입력하거나 파일을 첨부해 주세요."); return; }
    if (sending) return;
    var sent = staged.slice(), ids = sent.map(function (s) { return s.id; });
    sending = true; hideSlash(); askNotify();
    var body = { text: text, attachments: ids };
    if (text.charAt(0) !== "/" && runActive && midrunApply) body.when = midrunMode;
    api(text.charAt(0) === "/" ? "/command" : "/message", body).then(function (r) {
      sending = false;
      if (r.error) { setProgress(r.error); return; }
      if (r.result === "run" || r.result === "queued" || r.result === "midrun") {
        if (input.value.trim() === text) { input.value = ""; autosize(); }
        staged = staged.filter(function (s) { return sent.indexOf(s) < 0; }); renderChips();
        setMidrunMode("now"); showStop(runActive);
      } else if (r.result !== "busy") setProgress("메시지를 받지 못했습니다. 다시 보내세요.");  // busy는 서버가 이유를 알린다
    }, function () { sending = false; setProgress("서버와 연결이 끊겨 보내지 못했습니다. 글은 입력창에 남겨 두었습니다."); });
  }
  function loadAttachInfo() {
    api("/api/state").then(function (s) {
      attachInfo = s.attachments || null; alertOn = !!s.approval_alert;
      if (typeof s.midrun_apply === "boolean") midrunApply = s.midrun_apply;
      if (s.queue && typeof s.queue.running === "boolean") showStop(s.queue.running);
      if (attachInfo) $("attach-info").textContent = attachInfo.enabled
        ? "첨부: 실행 파일을 뺀 모든 형식 · 파일당 " + attachInfo.max_file_mb + "MB(Telegram은 20MB까지), 한 메시지 " + attachInfo.max_files + "개 · " + attachInfo.keep_days + "일 보관. 첨부 내용은 모델 제공자(xAI)로 전달됩니다. 바꾸는 것은 이 컴퓨터의 config.yaml에서만."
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
    else box.appendChild(el("div", "hint", "말로도 됩니다. 예: 내일 9시에 ○○ 해줘, 내 예약 보여줘"));
  }

  function refreshStatus() {
    if ($("panel-settings").hidden) return;
    api("/api/state").then(function (s) {
      var dl = $("adv-state"); if (!dl) return; dl.textContent = "";
      function row(k, v) { dl.appendChild(el("dt", "", k)); dl.appendChild(el("dd", "", v)); }
      row("현재 목표", s.goal || "없음");
      row("남은 단계", (s.remaining_steps || []).join(" → ") || "없음");
      if ((s.requirements || []).length) row("요구사항 (" + (s.plan_status || "open") + ")", s.requirements.map(function (r) { return "#" + r.id + "[" + r.status + "] " + r.text; }).join(" / "));
      row("최근 결정", (s.decisions || []).join(" / ") || "없음");
      row("오늘 환산 비용", s.spend_usd == null ? "상한 미적용" : "$" + s.spend_usd.toFixed(2) + " / $" + s.daily_cap_usd.toFixed(2) + (s.uncounted_note ? " · " + s.uncounted_note : ""));
      var pct = s.context_pct; var ctx = el("dd", pct != null && pct >= 70 ? "warn" : "", pct == null ? "알 수 없음" : pct + "%");
      dl.appendChild(el("dt", "", "맥락 사용률")); dl.appendChild(ctx);
      row("프로필·모델", (s.profile || "?") + " · " + (s.model || "?"));
      row("작업", (s.queue && s.queue.running ? "진행 중" : "대기 중") + " · 대기열 " + (s.queue ? s.queue.waiting : 0));
      row("승인 대기 카드", (s.pending_cards || []).map(function (c) { return c.title; }).join(", ") || "없음");
      row("채널", Object.keys(s.channels || {}).map(function (k) { return k + ": " + s.channels[k]; }).join(", ") || "-");
      row("최근 경고·오류", (s.warnings || []).join(" / ") || "없음");
    });
  }

  function pendingCard() {
    return Object.keys(items).map(function (k) { return items[k]; }).filter(function (e) { return e.item.type === "card" && e.item.state === "pending"; })[0];
  }
  function updateSettingsAlert() { $("set-alert").hidden = !pendingCard(); updateOtherAlert(); }
  // ---------------------------------------------------------------- 대화가 둘 이상일 때의 카드 구분(색 띠·번호·다른 대화 승인 대기 띠)
  var roster = [], viewedConv = "";
  function cardEntries() { return Object.keys(items).map(function (k) { return items[k]; }).filter(function (e) { return e.item.type === "card"; }); }
  function otherPending() {
    if (roster.length < 2) return null;
    return cardEntries().filter(function (e) { return e.item.state === "pending" && e.item.conversation_id && e.item.conversation_id !== viewedConv; })[0] || null;
  }
  function updateOtherAlert() { $("other-alert").hidden = !otherPending(); }
  function decorateCard(entry) {  // 대화가 하나뿐이면 아무것도 바꾸지 않는다
    var found = roster.length >= 2 && roster.filter(function (r) { return r.id === entry.item.conversation_id; })[0];
    if (!found) return;
    var node = entry.node, line = node.querySelector(".conv-line");
    if (!line) { line = el("div", "meta conv-line"); node.insertBefore(line, node.firstChild); }
    line.textContent = "대화 " + found.number + " · " + found.title;
    node.classList.add("conv-mark", "conv-c" + ((found.number - 1) % 3 + 1));
  }
  function syncRoster(s) {
    roster = (s && s.conversations) || []; viewedConv = (s && s.viewed_conversation) || "";
    cardEntries().forEach(decorateCard); updateOtherAlert();
  }
  $("other-alert").onclick = function () {
    var entry = otherPending(); if (!entry || !window.OhbubaHistory) return;
    var cid = entry.item.conversation_id;
    function show() { var e = cardEntries().filter(function (x) { return x.item.state === "pending" && x.item.conversation_id === cid; })[0]; if (e) e.node.scrollIntoView({ block: "center" }); }
    Promise.resolve(window.OhbubaHistory.open(cid)).then(function () { api("/api/state").then(syncRoster); setTimeout(show, 400); });
  };
  $("set-alert").onclick = function () { var c = pendingCard(); $("panel-settings").hidden = true; if (c) c.node.scrollIntoView({ block: "center" }); };

  function toggle(id) {
    var p = $(id); var open = p.hidden; $("panel-settings").hidden = true; $("panel-memory").hidden = true; $("panel-schedule").hidden = true; $("panel-tools").hidden = true; $("panel-type-stats").hidden = true; p.hidden = !open;
    $("sb-tools").setAttribute("aria-expanded", String(id === "panel-tools" && open));
    $("sb-memory").setAttribute("aria-expanded", String(id === "panel-memory" && open));
    $("sb-schedule").setAttribute("aria-expanded", String(id === "panel-schedule" && open));
    $("sb-type-stats").setAttribute("aria-expanded", String(id === "panel-type-stats" && open));
    if (open && id !== "panel-settings" && window.OhbubaHistory) { OhbubaHistory.closeView(); OhbubaHistory.closeDrawer(); }  // 가운데에 하나만, 좁은 화면은 서랍을 닫고 전체 화면으로
    if (id === "panel-settings") { fieldNote = {}; $("set-q").value = ""; $("set-q-clear").hidden = true; updateSettingsAlert(); refreshStatus(); loadSettings(); }
    if (id === "panel-memory") loadMemory();
    if (id === "panel-schedule" && open) loadSchedules();
    if (id === "panel-tools" && open) loadToolsView();
    if (id === "panel-type-stats" && open) loadTypeStats();
    if (open) { var head = p.querySelector("[data-close]"); if (head) head.focus(); }  // 연 패널로 초점을 옮긴다(점검 A 낮음 4-20)
  }
  var OPENERS = { "panel-settings": "btn-settings", "panel-memory": "sb-memory", "panel-schedule": "sb-schedule", "panel-tools": "sb-tools", "panel-type-stats": "sb-type-stats" };
  function closePanel(id) {  // 닫기 단추와 Esc가 같이 쓴다. 닫으면 연 단추로 초점을 돌려준다
    $(id).hidden = true;
    if (id !== "panel-settings") $(OPENERS[id]).setAttribute("aria-expanded", "false");
    $(OPENERS[id]).focus();
  }

  function closeMainPanels() {  // 대화로 이동할 때 가운데를 덮은 판(기억·예약작업·연결된 도구)을 모두 닫는다
    ["panel-memory", "panel-schedule", "panel-tools", "panel-type-stats"].forEach(function (id) {
      $(id).hidden = true; $(OPENERS[id]).setAttribute("aria-expanded", "false");
    });
  }
  window.OhbubaPanels = { closeMain: closeMainPanels, closeAll: function () { closeMainPanels(); $("panel-settings").hidden = true; } };

  function memCall(body) {
    return api("/api/memory", body).then(function (r) { if (r.message) $("mem-note").textContent = r.message; loadMemory(true); });
  }
  var memView = null;
  function memEditor(it, ctx) {  // 줄 안에서도 자세히 보기 안에서도 같은 고치는 칸을 쓴다(여러 줄도 볼 수 있게)
    var box = el("div", "mem-edit"), ta = el("textarea"); ta.value = it.text; ta.rows = 3; ta.setAttribute("aria-label", "새 내용");
    var save = el("button", "small ok", "저장"), cancel = el("button", "small", "취소");
    save.onclick = function () { var t = ta.value.trim(); if (t && t !== it.text) memCall({ op: "update", id: it.id, text: t }); else loadMemory(true); };
    cancel.onclick = function () { loadMemory(true); };
    box.appendChild(ta); var row = el("div", "row"); row.appendChild(save); row.appendChild(cancel); box.appendChild(row);
    ctx.replace(box); ta.focus();
  }
  function loadMemory(keepNote) {  // 검색·종류 칩은 화면 쪽에서 거른다(전체를 한 번 받아 온다)
    fetch("/api/memory", { credentials: "same-origin" }).then(function (r) { return r.json(); }).then(function (r) {
      if (!keepNote) $("mem-note").textContent = r.note || (r.problems || []).join(" / ");
      if (r.mode) $("mem-mode").value = r.mode;
      if (!memView) memView = window.OhbubaPanel.create({
        box: $("mem-list"), input: $("mem-q"), chipsLabel: "종류", empty: "저장된 기억이 없습니다.", noMatch: "찾는 기억이 없습니다.",
        chips: [["확인됨", "확인됨", "on"], ["관찰, 미확인", "관찰, 미확인", "warn"], ["노하우", "노하우", "on"]],
        groups: [["user", "사용자 기억", "blue", "book"], ["project", "프로젝트 기억", "teal", "folder"], ["knowhow", "노하우", "blue", "book"]]
      });
      memView.set(window.OhbubaPanel.memoryItems(r, {
        del: function (it) {
          if (it.id.indexOf("k-") !== 0) return memCall({ op: "delete", id: it.id });  // 서버 답이 되돌리는 방법을 함께 알린다
          ask("이 노하우를 삭제할까요? 되돌릴 수 없습니다. " + it.text, "삭제").then(function (ok) { if (ok) memCall({ op: "knowhow_delete", id: it.id }); });
        },
        edit: memEditor
      }));
      renderKnowhowBox(r.box);
    });
  }

  // 노하우 후보함(기억 화면 안). 알림은 없고, 사용자가 열어 볼 때만 보인다. 저장은 [저장]을 눌러야만 된다
  function boxCall(body) {
    return connectPost("/api/memory", body).then(function (r) {
      $("mem-note").textContent = r.message || r.error || "";
      if (!r.draft) loadMemory(true);
      return r;
    });
  }
  function boxButton(row, text, cls, fn) {
    var b = el("button", cls, text); b.type = "button"; b.onclick = function () { fn(b); }; row.appendChild(b); return b;
  }
  function boxField(card, label, value) {
    var wrap = el("label", "kh-field", label), input = document.createElement("input");
    input.type = "text"; input.value = value || ""; wrap.appendChild(input); card.appendChild(wrap); return input;
  }
  function candidateCard(c, types) {
    var card = el("div", "kh-card");
    card.appendChild(el("div", "kh-why", c.why + " · " + c.date));
    (c.goals.length ? c.goals : ["(요청 기록 없음)"]).forEach(function (g) { card.appendChild(el("div", "kh-goal", g)); });
    var line = el("textarea", "knowhow-text"); line.rows = 2; line.maxLength = 200;
    line.placeholder = "다음에 참고할 요령 한 줄"; line.setAttribute("aria-label", "저장할 노하우"); card.appendChild(line);
    var more = el("details"); more.appendChild(el("summary", "", "쓸 때·범위"));
    var typeBox = el("div", "verify-bad-reasons"), picks = [];
    types.forEach(function (t) {
      var lbl = el("label", "verify-bad-opt"), cb = document.createElement("input");
      cb.type = "checkbox"; cb.value = t.no; cb.checked = c.types.indexOf(t.no) >= 0; picks.push(cb);
      lbl.appendChild(cb); lbl.appendChild(el("span", "", t.name)); typeBox.appendChild(lbl);
    });
    more.appendChild(typeBox);
    var exts = boxField(more, "파일 확장자", c.exts), words = boxField(more, "핵심어 1~3개(쉼표)", "");
    var avoid = boxField(more, "쓰지 말아야 할 말(쉼표)", "");
    var wide = el("label", "verify-bad-opt"), all = document.createElement("input"); all.type = "checkbox";
    wide.appendChild(all); wide.appendChild(el("span", "", "모든 프로젝트에서 쓰기")); more.appendChild(wide);
    card.appendChild(more);
    var row = el("div", "row");
    boxButton(row, "저장", "small ok", function () {
      boxCall({ op: "box_save", id: c.id, text: line.value, exts: exts.value, words: words.value, avoid: avoid.value,
        types: picks.filter(function (p) { return p.checked; }).map(function (p) { return Number(p.value); }),
        scope: all.checked ? "user" : "project" });
    });
    boxButton(row, "초안 만들기", "small", function (b) {
      b.disabled = true;
      boxCall({ op: "box_draft", id: c.id }).then(function (r) { b.disabled = false; if (r.draft) line.value = r.draft; });
    });
    boxButton(row, "절차 초안 만들기", "small", function (b) {
      b.disabled = true;
      boxCall({ op: "box_procedure", id: c.id }).then(function () { b.disabled = false; });
    });
    boxButton(row, "빼기", "small", function () { boxCall({ op: "box_dismiss", id: c.id }); });
    card.appendChild(row);
    return card;
  }
  function renderKnowhowBox(box) {
    var node = $("mem-box"); node.textContent = ""; node.hidden = !box;
    if (!box) return;
    node.appendChild(el("h3", "", "노하우 후보함"));
    if (!box.candidates.length && !box.widen.length && !box.tidy.length) {
      node.appendChild(el("p", "hint", "후보가 없습니다. 도구를 여러 번 쓴 복잡한 작업이 성공하면 올라옵니다(확인되지 않은 것은 \"좋았어요\"를 누를 때)."));
      return;
    }
    box.widen.forEach(function (w) {
      var card = el("div", "kh-card");
      card.appendChild(el("div", "kh-why", "두 프로젝트에 비슷한 노하우가 있어요. 전체로 넓힐까요?"));
      card.appendChild(el("div", "kh-goal", w.text));
      if (w.other !== w.text) card.appendChild(el("div", "hint", "다른 쪽: " + w.other));
      var row = el("div", "row");
      boxButton(row, "넓히기", "small ok", function () { boxCall({ op: "box_widen", key: w.key }); });
      boxButton(row, "그대로 두기", "small", function () { boxCall({ op: "box_widen_no", key: w.key }); });
      card.appendChild(row); node.appendChild(card);
    });
    box.candidates.forEach(function (c) { node.appendChild(candidateCard(c, box.types)); });
    box.tidy.forEach(function (t) {
      var card = el("div", "kh-card");
      card.appendChild(el("div", "kh-why", t.note));
      card.appendChild(el("div", "kh-goal", t.text));
      card.appendChild(el("div", "hint", t.memo ? "경험 메모입니다. 지우려면 설정의 개선 화면에서 지우세요."
        : "지우려면 위 노하우 목록에서 삭제하세요. 자동으로 끄지 않습니다."));
      node.appendChild(card);
    });
  }

  // ---------------------------------------------------------------- 홈 화면(E3): 주고받은 말이 없을 때만 보인다(안내 줄은 그 위에 남긴다)
  var homeState = { model: "", tools: null, skills: null };
  function updateHome() {
    var box = $("home"); if (!box || !window.OhbubaHome) return;
    var empty = !chat.querySelector(".msg, .card, .steps-group");
    box.hidden = !empty; chat.hidden = empty && !chat.children.length;
    $("stage").classList.toggle("is-home", empty);
    if (empty) OhbubaHome.render(box, homeState, { fill: fillFromHome, open: openFromHome });
  }
  function fillFromHome(text) {  // 예시 문장: 입력창에 채우기만 한다(보내기는 사용자가 누른다)
    input.value = text; autosize(); input.focus();
  }
  function openFromHome(what) {  // 알약: 모델은 입력창 아래 모델 선택으로, 도구·스킬은 설정 '스킬과 도구'로
    if (what === "model") { openPop("model-bar"); $("model-select").focus(); return; }
    currentGroup = "스킬과 도구";
    if ($("panel-settings").hidden) toggle("panel-settings"); else renderSettings();
  }
  function loadHome() {  // 이미 있는 읽기 엔드포인트에서 센다(새 엔드포인트 없음)
    api("/api/model").then(function (r) { homeState.model = r.error ? "" : r.model; updateHome(); });
    api("/api/tools").then(function (r) { homeState.tools = r.error ? null : OhbubaHome.count(r.tools, r.enabled); updateHome(); });
    api("/api/skills").then(function (r) { homeState.skills = r.error ? null : OhbubaHome.count(r.skills, r.enabled); updateHome(); });
  }

  function loadToolsView() {  // 사이드바 '연결된 도구'(읽기 전용, 2F-10B): 읽기 엔드포인트 하나만 부른다
    var box = $("tools-view");
    OhbubaTools.render(box, null);
    api("/api/connected-tools").then(function (r) { OhbubaTools.render(box, r); },
      function () { OhbubaTools.render(box, { error: "서버와 연결이 끊겼습니다" }); });
  }


  // ---------------------------------------------------------------- 첫 실행 안내(E1)
  // 브라우저에 한 값("ohbuba.onboarding": "done" 또는 "open:단계")만 둔다. 서버 설정·모델이 읽고 쓰는 범위 밖이다
  var guideState = null, guideStep = 0;
  function guideStored() { try { return localStorage.getItem("ohbuba.onboarding"); } catch (e) { return null; } }
  function guideStore(v) { try { localStorage.setItem("ohbuba.onboarding", v); } catch (e) { /* 저장이 막히면 이번 화면에서만 */ } }
  function loadGuide(force) {  // force: 설정에서 다시 열기
    (csrf ? Promise.resolve() : api("/api/connections").then(function (x) { if (x.csrf) csrf = x.csrf; }))
      .then(function () {
        return fetch("/api/onboarding", { credentials: "same-origin", headers: { "X-OhBuba-CSRF": csrf } }).then(function (r) { return r.json(); });
      })
      .then(function (r) {
        if (r.error) return;
        guideState = r;
        var step = force ? (guideStep || 1) : window.OhbubaGuide.startStep(guideStored(), r.fresh);
        if (step) showGuide(step);
      }, function () { /* 안내를 못 받으면 띄우지 않는다 */ });
  }
  function showGuide(step) {
    guideStep = step; guideStore(step > 0 ? "open:" + step : "done");
    if (window.matchMedia("(max-width:700px)").matches) $("sidebar").hidden = true;  // 좁은 화면: 안내가 대화 목록에 가리지 않게
    $("guide").hidden = false;
    window.OhbubaGuide.render($("guide-box"), step, guideState, { go: showGuide, recheck: function () { loadGuide(true); },
      openTelegram: guideTelegram, pickMode: guidePickMode, finish: closeGuide, login: guideLogin, providerStatus: guideProviderStatus });
    var firstButton = $("guide-box").querySelector("button"); if (firstButton) firstButton.focus();  // 열리면 안내로 초점을 옮긴다
  }
  var loginTimer = null;
  function providerLogin(id, note, onDone) {  // 로그인: Grok은 서버가 준 주소를 새 탭으로, Claude는 서버의 claude가 브라우저를 연다. 토큰은 화면에 오지 않는다
    var claude = id === "claude-cli", name = claude ? "Claude" : "xAI", command = claude ? "ohbuba login claude" : "ohbuba login";
    note.textContent = "로그인 창을 여는 중입니다…";  // 창을 닫아도 버튼은 다시 누를 수 있다(기다리는 중이면 같은 주소를 준다)
    function finish() {  // 로그인하면 그 공급자를 고른다(새 대화부터, 아직 비어 있는 대화는 바로)
      connectPost("/api/provider", { provider: id }).then(function (r) {
        note.textContent = r.error || "로그인됐습니다.";
        if (!r.error) { onDone(r); try { refreshStatus(); } catch (e) { /* 상태 칩은 다음 갱신에 바뀐다 */ } }
      }, function () { note.textContent = "로그인됐지만 공급자를 고르지 못했습니다. 설정 > 연결에서 고르세요."; });
    }
    connectPost("/api/login/start", claude ? { provider: id } : {}).then(function (r) {
      if (claude && r.state === "done") { finish(); return; }
      if (r.error || (claude ? r.state !== "waiting" : !r.url)) { note.textContent = r.error || "로그인을 시작하지 못했습니다. 터미널에서 " + command + "을 실행해도 됩니다."; return; }
      var w = null; if (!claude) { try { w = window.open(r.url, "_blank", "noopener"); } catch (e) { w = null; } }
      note.textContent = claude ? "열린 브라우저에서 Claude에 로그인하세요. 코드를 보여 주면 터미널에서 ohbuba login claude를 실행하세요."
        : w ? "열린 창에서 " + name + "에 로그인하세요. 끝나면 이 화면이 알아서 넘어갑니다." : "새 창이 막혔습니다. 아래 링크를 눌러 로그인하세요.";
      if (!claude && !w) { var a = document.createElement("a"); a.href = r.url; a.target = "_blank"; a.rel = "noopener"; a.textContent = "xAI 로그인 열기"; note.appendChild(document.createElement("br")); note.appendChild(a); }
      if (loginTimer) clearInterval(loginTimer);
      loginTimer = setInterval(function () {
        fetch("/api/login/status" + (claude ? "?provider=" + id : ""), { credentials: "same-origin", headers: { "X-OhBuba-CSRF": csrf } }).then(function (x) { return x.json(); }).then(function (s) {
          if (s.state === "waiting") return;
          clearInterval(loginTimer); loginTimer = null;
          if (s.state === "done") finish();
          else note.textContent = s.error || "로그인이 끝나지 않았습니다. 다시 시도하세요.";
        }, function () { /* 일시적 실패는 다음 주기에 다시 본다 */ });
      }, 2000);
    }, function () { note.textContent = "로그인을 시작하지 못했습니다."; });
  }
  function guideLogin(note, btn, provider) {
    providerLogin(provider || "xai", note, function () { guideStep = 2; loadGuide(true); });
  }
  function providerText(p) {
    return [p.detail, p.warning, p.note].filter(Boolean).join(" · ");
  }
  function guideProviderStatus(notes) {
    api("/api/providers").then(function (r) {
      (r.providers || []).forEach(function (p) { if (notes[p.id] && !notes[p.id].textContent.trim()) notes[p.id].textContent = providerText(p); });
    }, function () { /* 상태를 못 받으면 비워 둔다 */ });
  }
  function appendProviders(box) {  // 설정 > 연결: 모델 공급자 고르기. 고른 것은 새 대화부터
    var row = el("div", "set-row"); box.appendChild(row);
    row.appendChild(el("div", "set-name", "모델 공급자"));
    if (settingsData.local === false) { row.appendChild(el("div", "hint", "이 컴퓨터에서 변경하세요.")); return; }
    api("/api/providers").then(function (r) {
      (r.providers || []).forEach(function (p) {
        var item = el("div", "set-row");
        item.appendChild(el("div", "set-name", p.title + (r.selected === p.id ? " · 선택됨" : "")));
        var note = el("div", "hint", providerText(p)); item.appendChild(note);
        var login = el("button", p.logged_in ? "" : "primary", "브라우저에서 로그인"); login.type = "button";
        login.onclick = function () { providerLogin(p.id, note, function () { renderSettings(); }); };
        item.appendChild(login);
        if (p.logged_in && r.selected !== p.id) {
          var pick = el("button", "primary", "이 모델 쓰기"); pick.type = "button";
          pick.onclick = function () {
            connectPost("/api/provider", { provider: p.id }).then(function (x) {
              if (x.error) { note.textContent = x.error; return; }
              renderSettings(); setProgress(x.result === "applied" ? "이 대화부터 " + p.title + "을 써요." : "새 대화부터 " + p.title + "을 써요.");
            });
          };
          item.appendChild(pick);
        }
        row.appendChild(item);
      });
    }, function () { row.appendChild(el("div", "hint", "상태를 불러오지 못했습니다.")); });
  }
  function closeGuide() {
    guideStore("done"); guideStep = 0; $("guide").hidden = true;
    if (window.matchMedia("(max-width:700px)").matches) $("sidebar").hidden = true;  // 좁은 화면: 끝나면 대화 화면이 바로 보인다
  }
  function guideTelegram() {  // 기존 3단계 화면(설정 > 연결)으로만 연결한다. 화면을 다시 불러와도 Telegram 단계로 돌아오지 않게 다음(3단계)으로 넘겨 둔다
    guideStep = 3; guideStore("open:3");
    $("guide").hidden = true;
    currentGroup = "연결";
    if ($("panel-settings").hidden) toggle("panel-settings"); else renderSettings();
  }
  function guidePickMode(mode) {  // 기존 경로: 고위험만·중위험까지는 기본값으로 저장, 자동 모드는 기존 경고 화면을 그대로 거친다
    if (mode === "auto") { $("approval-level").value = "auto"; $("approval-level").onchange(); }
    else setLevel(mode, true);
    setTimeout(function () { loadGuide(true); }, 600);
  }

  function init() {
    loadPrefs();
    api("/api/history").then(function (h) {
      if (h.error) { chat.appendChild(el("div", "notice error", h.error)); return; }
      h.items.forEach(render); lastSeq = h.last_seq; connect();
      if (window.MutationObserver) new MutationObserver(updateHome).observe(chat, { childList: true });
      updateHome(); loadHome();
      loadGuide(false);
      api("/api/commands").then(function (r) { if (r.commands) COMMANDS = r.commands; });
      connectLocal = !!h.local;
      if (!connectLocal) { $("conn-remote").hidden = false; setConnectEnabled(false); }
    });
    input.addEventListener("input", function () { autosize(); showSlash(); if (runActive) showStop(true); });
    if ($("midrun-now")) $("midrun-now").onclick = function () { setMidrunMode("now"); };
    if ($("midrun-after")) $("midrun-after").onclick = function () { setMidrunMode("after"); };
    input.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey && prefs.enter && !e.isComposing && matchMedia("(min-width:701px)").matches) { e.preventDefault(); send(); }
    });
    $("btn-send").onclick = send;
    $("agent-state").onclick = function () { var r = $("agent-state-reason"); r.hidden = !r.hidden; };
    $("sb-memory").onclick = function () { toggle("panel-memory"); };
    $("sb-schedule").onclick = function () { toggle("panel-schedule"); };
    $("sb-tools").onclick = function () { toggle("panel-tools"); };
    $("sb-type-stats").onclick = function () { toggle("panel-type-stats"); };
    $("mem-mode").onchange = function () { memCall({ op: "mode", mode: $("mem-mode").value }); };
    $("mem-undo").onclick = function () { memCall({ op: "undo" }); };
    $("btn-settings").onclick = function () { toggle("panel-settings"); };
    Array.prototype.forEach.call(document.querySelectorAll("[data-close]"), function (b) { b.onclick = function () {
      if (OPENERS[b.dataset.close]) closePanel(b.dataset.close); else $(b.dataset.close).hidden = true;
    }; });
    $("btn-stop-now").onclick = function () { api("/stop", {}).then(function (r) { if (r.notice) setProgress(r.notice); closeOpenCards(); }); };  // 대기를 취소했으면 개수를 보인다(0이면 없음). 채팅 알림은 서버가 웹에 따로 보내지 않는다
    $("btn-new").onclick = function () { api("/settings", { new: true }); };
    $("set-q").oninput = function () { $("set-q-clear").hidden = !$("set-q").value; renderSettings(); };
    $("set-q-clear").onclick = function () { $("set-q").value = ""; $("set-q-clear").hidden = true; renderSettings(); $("set-q").focus(); };
    $("set-profile").onchange = function () { api("/settings", { profile: $("set-profile").value }); };
    $("set-theme").onchange = function () { prefs.theme = $("set-theme").value; savePrefs(); applyPrefs(); };
    $("set-font").onchange = function () { prefs.font = $("set-font").value; savePrefs(); applyPrefs(); };
    $("set-enter").onchange = function () { prefs.enter = $("set-enter").checked; savePrefs(); };
    $("tg-save").onclick = saveToken;
    $("tg-pair").onclick = startPairing;
    $("tg-disconnect").onclick = function () { confirmDisconnect("telegram"); };
    $("web-disconnect").onclick = function () { confirmDisconnect("web"); };
    $("web-lan").onchange = saveLan;
    bindCommit($("web-port"), savePort);
    $("web-phone").onclick = openOnPhone;
    $("btn-doctor").onclick = runDoctor;
    $("btn-restart").onclick = requestRestart;
    $("tg-users").onclick = function (e) {
      var b = e.target; if (!b.dataset || !b.dataset.uid) return;
      var uid = b.dataset.uid;
      ask("이 사용자를 허용 목록에서 지울까요?", "지우기").then(function (ok) {
        if (ok) connectPost("/api/connect/telegram/users/remove", { user_id: uid }).then(showConnectResult);
      });
    };
    chat.addEventListener("click", function (e) {  // 코드 블록 복사
      var b = e.target; if (!b.classList || !b.classList.contains("copy")) return;
      var code = b.parentNode.querySelector("code").textContent;
      if (navigator.clipboard) navigator.clipboard.writeText(code).then(function () { b.textContent = "복사됨"; setTimeout(function () { b.textContent = "복사"; }, 1500); });
    });
    setInterval(refreshStatus, 3000);  // 상태 화면은 열려 있을 때만 갱신한다
  }
  function setConnectEnabled(on) {
    ["tg-token", "tg-save", "tg-pair", "tg-disconnect", "web-lan", "web-port",
     "web-disconnect", "btn-doctor", "btn-restart", "web-phone"].forEach(function (id) {
      var n = $(id); if (n) n.disabled = !on;
    });
  }
  // ---------------------------------------------------------------- 이해 기록: 유형(작게, 눌러 바꿈)과 항목 목록(합치기·빼기). 답을 기다리지 않는다
  var intentTimer = null, intentSeen = "", intentChecked = {};
  function refreshIntent() {
    if (intentTimer || sessionOver) return;
    intentTimer = setTimeout(function () {
      intentTimer = null;
      api("/api/state").then(function (s) { drawIntent(s.intent); });
    }, 300);
  }
  function editIntent(body) {
    connectPost("/api/intent", body).then(function (r) {
      if (!r.ok) setProgress(r.message || r.error || "바꾸지 못했어요.");
      intentSeen = ""; intentChecked = {}; refreshIntent();
    });
  }
  function typeSelect(types, item) {
    var sel = el("select", "intent-type"); sel.setAttribute("aria-label", "유형: " + item.goal);
    types.forEach(function (name, n) { var o = el("option", "", name); o.value = n; sel.appendChild(o); });
    sel.value = item.type;
    sel.onchange = function () { editIntent({ op: "type", ids: [item.id], type: +sel.value }); };
    return sel;
  }
  function drawIntent(v) {
    var key = JSON.stringify(v || null);
    if (key === intentSeen) return;  // 같으면 다시 그리지 않는다(고르는 중인 선택 상자가 닫히지 않게)
    intentSeen = key;
    var bar = $("intent-bar"); bar.textContent = ""; bar.hidden = !v;
    if (!v) return;
    if (!v.show_list) {
      var line = el("div", "intent-line"); line.appendChild(el("span", "intent-label", "유형"));
      v.items.forEach(function (item) { var s = typeSelect(v.types, item); s.title = item.goal; line.appendChild(s); });
      bar.appendChild(line); return;
    }
    var box = el("details", "intent-list"); box.open = true;
    box.appendChild(el("summary", "", "이렇게 이해했어요 · " + v.items.length + "개"));
    var merge = el("button", "small", "고른 항목 합치기"); merge.type = "button";
    function picked() { return v.items.map(function (i) { return i.id; }).filter(function (id) { return intentChecked[id]; }); }
    var rows = el("div", "intent-rows");
    v.items.forEach(function (item) {
      var row = el("div", "intent-row"), label = el("label", "intent-goal"), check = el("input");
      check.type = "checkbox"; check.checked = !!intentChecked[item.id];
      check.onchange = function () { intentChecked[item.id] = check.checked; merge.disabled = picked().length < 2; };
      label.appendChild(check); label.appendChild(el("span", "", item.goal));
      var drop = el("button", "small", "빼기"); drop.type = "button";
      drop.onclick = function () { editIntent({ op: "remove", ids: [item.id] }); };
      row.appendChild(label); row.appendChild(typeSelect(v.types, item)); row.appendChild(drop); rows.appendChild(row);
    });
    merge.disabled = picked().length < 2;
    merge.onclick = function () { editIntent({ op: "merge", ids: picked() }); };
    box.appendChild(rows); box.appendChild(merge); bar.appendChild(box);
  }

  function connectPost(path, extra) {  // 아직 CSRF를 받지 않았으면 먼저 받는다(설정·승인 저장도 이 길로 보낸다, 2F-8 R2)
    return (csrf ? Promise.resolve() : api("/api/connections").then(function (x) { if (x.csrf) csrf = x.csrf; }))
      .then(function () { var body = extra || {}; body.csrf = csrf; return api(path, body); })
      .then(function (r) { if (r.csrf) csrf = r.csrf; return r; });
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
      if (r.telegram) { if (settingsData) settingsData.telegram = r.telegram; showTelegram(r.telegram); }
      var web = (r.channels || []).filter(function (c) { return c.name === "web"; })[0];
      var tg = (r.channels || []).filter(function (c) { return c.name === "telegram"; })[0];
      if (web) { $("web-lan").checked = !!web.lan; drawLanChip(); if (web.port && document.activeElement !== $("web-port")) { $("web-port").value = web.port; $("web-port").dataset.orig = $("web-port").value; } }
      if (tg) { renderUsers(tg.users || []); if (tg.token_hint) $("tg-hint").textContent = "저장됨 · " + tg.token_hint; if (tg.bot_name) $("tg-hint").textContent += " · @" + tg.bot_name; }
      var locked = !!r.lan_locked;  // 토큰 저장·재시작은 이 컴퓨터에서 늘 된다. 지우기·해제·포트만 같은 와이파이가 켜진 동안 막는다
      ["tg-disconnect", "web-port", "web-disconnect"].forEach(function (id) {
        $(id).disabled = locked || !connectLocal;
        $(id).title = locked ? LAN_LOCK_REASON : "";
      });
      ["tg-lock-note", "web-lock-note"].forEach(function (id) { $(id).hidden = !locked; $(id).textContent = LAN_LOCK_REASON; });
      $("web-lan").disabled = !connectLocal; $("web-phone").disabled = !connectLocal;
    });
  }
  var LAN_LOCK_REASON = "같은 와이파이 접속이 켜져 있는 동안에는 연결 끊기·포트 바꾸기·웹 연결 해제를 막아 둡니다. 바꾸려면 먼저 '같은 와이파이에서 접속'을 끄세요.";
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
  $("pair-again").onclick = function () { startPairing(); };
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
    var qr = $("pair-qr");
    if (r.qr_svg && qr.dataset.link !== r.link) { qr.innerHTML = r.qr_svg; qr.dataset.link = r.link; }  // 서버의 qrcode 꾸러미가 만든 SVG만 들어온다
    if (r.qr_svg) qr.hidden = false;
    $("pair-again").hidden = true;
    $("pair-left").textContent = "남은 시간 " + (r.remaining_sec || 0) + "초 · 남은 횟수 " + (r.attempts_left == null ? "-" : r.attempts_left);
  }
  function pollPair() {
    if (pairTimer) clearInterval(pairTimer);
    pairTimer = setInterval(function () {
      api("/api/connect/pairing").then(function (r) {
        if (r.csrf) csrf = r.csrf;
        if (r.paired) { clearInterval(pairTimer); $("pair-box").hidden = true; var pn = $("connect-note"); pn.textContent = r.message || "연결됐습니다."; if (r.restart) addRestartButton(pn); loadConnections(); }
        else if (r.discarded || r.active === false) {  // 코드가 폐기되면 QR을 거두고 새 코드를 받을 단추를 보인다
          clearInterval(pairTimer); $("pair-left").textContent = r.message || "코드가 폐기되었습니다.";
          $("pair-qr").hidden = true; $("pair-qr").textContent = ""; delete $("pair-qr").dataset.link; $("pair-again").hidden = false;
        }
        else showPair(r);
      });
    }, 2000);
  }
  function drawLanChip() {
    var on = $("web-lan").checked, chip = $("web-lan-chip");
    chip.className = "tv-pill " + (on ? "tv-st-on" : "tv-st-off"); chip.lastChild.textContent = on ? "켜짐" : "꺼짐";
  }
  function saveLan() {
    drawLanChip();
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
  function openOnPhone() {  // 이 컴퓨터에서만: 서버가 새 일회용 주소(와 qrcode 꾸러미가 있으면 QR)를 만든다
    connectPost("/api/connect/phone", {}).then(function (r) {
      showConnectResult(r);
      var box = $("phone-box"), qr = $("phone-qr");
      if (!r.phone_urls) { box.hidden = true; return; }
      $("phone-addr").textContent = r.phone_urls.join("\n");
      qr.textContent = ""; qr.hidden = !r.qr_svg;
      if (r.qr_svg) qr.innerHTML = r.qr_svg;  // 서버의 qrcode 꾸러미가 만든 SVG만 들어온다
      box.hidden = false;
    });
  }
  function savePort(text, original) {
    var note = $("web-port-status");
    function show(msg, bad) { note.textContent = msg; note.className = "set-status" + (bad ? " bad" : ""); note.hidden = false; }
    function refuse(reason) {
      $("web-port").value = original; $("web-port").dataset.orig = original;
      show("저장하지 않았어요. " + reason + " 원래 값: " + original, true);
    }
    var port = Number(text);
    if (!/^[0-9]+$/.test(text) || port < 1 || port > 65535) return refuse("1부터 65535까지의 숫자를 넣어 주세요.");
    return connectPost("/api/connect/web/port", { port: port }).then(function (r) {
      showConnectResult(r);
      if (r.error || r.ok === false) refuse(r.error || r.message); else show("저장됨", false);
    });
  }
  function confirmDisconnect(channel) {
    var label = channel === "telegram" ? "Telegram 연결과 저장된 토큰을 지울까요?" : "웹 화면 연결을 끌까요?";
    ask(label).then(function (ok) {
      if (ok) connectPost("/api/connect/disconnect", { channel: channel, confirm: true }).then(showConnectResult);
    });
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

  // ---------------------------------------------------------------- U3~U6
  var progressTimer = null, progressData = null, progressShownAt = 0;
  var offline = false, agentNow = null;
  function setAgent(a) {
    if (!a) return;
    agentNow = a;
    if (offline) return;  // 끊긴 동안에는 마지막 값("Ready")으로 덮지 않는다
    drawAgent(a);
  }
  // 서버의 상태 값(Ready·On·Off)은 그대로 두고, 알약에는 한국어로 지금 무엇을 하는지 보인다(On이 "연결됨"으로 읽히지 않게)
  function agentText(a) {
    var why = String(a.reason || "");
    if (a.label === "Ready") return "대기 중";
    if (a.label === "On") return why.indexOf("승인") === 0 ? "승인 기다림" : why.indexOf("예약 실행") === 0 ? "예약 실행 중" : "작업 중";
    if (a.label === "Off") return why.indexOf("일시 정지") === 0 ? "일시 정지" : "사용 불가";
    return String(a.label);
  }
  function drawAgent(a) {
    var pill = $("agent-state"), text = agentText(a);
    $("agent-state-label").textContent = text;
    pill.className = "state-pill s-" + (a.cls || String(a.label).toLowerCase());
    pill.title = text + " · " + (a.reason || "");
    $("agent-state-reason").textContent = text + " · " + (a.reason || "");
  }
  var TG_TEXT = { On: "연결됨", Ready: "준비됨", Off: "꺼짐" };  // Telegram 카드의 같은 값은 "연결 상태"를 뜻한다
  function tgText(label) { return TG_TEXT[label] || String(label || "꺼짐"); }
  function setOffline(on) {
    if (offline === on) return;
    offline = on;
    if (on) drawAgent({ label: "연결 끊김", cls: "offline", reason: "서버와 연결이 끊겼습니다. 다시 연결하는 중입니다" });
    else {
      drawAgent(agentNow || { label: "Ready", reason: "대기 중" });
      api("/api/state").then(function (st) { if (st.agent) setAgent(st.agent); });  // 끊긴 사이에 바뀐 상태를 다시 읽는다
      if (esTimer) { clearTimeout(esTimer); connect(); }  // 서버가 돌아왔으면 기다리지 않고 바로 다시 붙는다
    }
  }
  // 만든 파일 내려받기(Rev 1.4 B3). 작업 복사본은 숨김 폴더라 사용자가 직접 찾기 어렵다
  function refreshFiles() {
    fetch("/api/files", { credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : { files: [] }; }).then(function (d) {
      var files = (d.files || []).filter(function (f) { return !f.byproduct && !f.too_big; });
      Array.prototype.forEach.call(chat.querySelectorAll(".files-bar"), function (old) { old.remove(); });
      if (!files.length) return;
      var logs = chat.querySelectorAll(".msg.bot details.work-log"), bots = chat.querySelectorAll(".msg.bot .body");
      if (!logs.length && !bots.length) return;
      var bar = el("div", "files-bar");
      bar.appendChild(el("div", "files-title", "만든 파일 " + files.length + "개"));
      files.slice(0, 12).forEach(function (f) {
        var row = el("div", "files-row");
        var a = el("a", "link", f.name + " (" + (f.size < 1024 ? f.size + "B" : Math.round(f.size / 1024) + "KB") + ")");
        a.href = "/api/files/get?name=" + encodeURIComponent(f.name); a.setAttribute("download", "");
        row.appendChild(a); bar.appendChild(row);
      });
      if (files.length > 12) bar.appendChild(el("div", "meta", "… 외 " + (files.length - 12) + "개는 한꺼번에 받기를 이용하세요."));
      if (files.length > 1) {
        var z = el("a", "link", "모두 한꺼번에 받기(zip)"); z.href = "/api/files/zip"; z.setAttribute("download", ""); bar.appendChild(z);
      }
      (logs.length ? logs[logs.length - 1] : workLog(bots[bots.length - 1])).appendChild(bar);
    }).catch(function () {});
  }
  function showProgress(d) {
    progressData = d; progressShownAt = Date.now();
    if (d.agent) setAgent(d.agent);
    var step = d.step || {}, kind = step.kind;
    var box = $("progress-line"), btn = $("progress-toggle");
    box.hidden = false;
    var running = ["done", "stopped", "paused_end"].indexOf(kind) < 0;
    showStop(running);
    if (kind === "done" || kind === "stopped") {  // 끝난 작업의 "…하는 중" 줄을 지난 일로 바꿔 남은 줄이 진행 중처럼 보이지 않게 한다
      Array.prototype.forEach.call(chat.querySelectorAll(".steps-list .work"), function (w) { w.textContent = StepLabel.done(w.textContent); });
    }
    if (kind === "done") {
      btn.textContent = "작업을 마쳤습니다"; refreshFiles();
      Array.prototype.forEach.call(chat.querySelectorAll(".steps-group"), function (g) { g.open = false; });  // 끝나면 접어 두고 눌러서 펼친다
    }
    else if (kind === "stopped") btn.textContent = "중단됨";
    else {
      var label = step.text;
      if (kind === "paused" || kind === "paused_end") label = step.text.split("|")[0];
      btn.textContent = label;
    }
    btn.className = "progress-toggle" + (kind === "approval" ? " waiting" : "") + (String(step.text).indexOf("⚠") === 0 ? " danger-step" : "");
    $("app").classList.toggle("awaiting", kind === "approval");
    if (progressTimer) clearInterval(progressTimer);
    if (running) progressTimer = setInterval(tickProgress, 1000);
    if (kind === "done" || kind === "stopped") setTimeout(function () { if (progressData === d) box.hidden = true; }, 8000);
    scrollDown();
  }
  var runActive = false, midrunApply = true, midrunMode = "now";
  function setMidrunMode(mode) {
    midrunMode = mode === "after" ? "after" : "now";
    var n = $("midrun-now"), a = $("midrun-after");
    if (n) { n.classList.toggle("on", midrunMode === "now"); n.setAttribute("aria-checked", String(midrunMode === "now")); }
    if (a) { a.classList.toggle("on", midrunMode === "after"); a.setAttribute("aria-checked", String(midrunMode === "after")); }
  }
  function showStop(running) {
    runActive = !!running;
    var hasDraft = (typeof input !== "undefined" && !!(input && input.value && input.value.trim()))
      || (typeof staged !== "undefined" && !!(staged && staged.length));
    $("btn-stop-now").hidden = !runActive;
    document.dispatchEvent(new CustomEvent("ohbuba-run", { detail: runActive }));
    $("btn-send").hidden = runActive && !hasDraft;  // 작업 중 글이 있으면 정지 옆에 보내기 표시(비면 기존처럼 숨김)
    var bar = $("midrun-bar");
    if (bar) bar.hidden = !(runActive && hasDraft && midrunApply);
  }
  function tickProgress() {
    if (!progressData) return;
    var step = progressData.step || {};
    var extra = (Date.now() - progressShownAt) / 1000;
    var label = String(step.text || "").split("|")[0];
    if (extra >= 30 && step.kind !== "approval") {
      var sec = Math.floor(extra), shown = sec >= 60 ? Math.floor(sec / 60) + "분 " + (sec % 60) + "초" : sec + "초";
      label = "모델 응답을 기다리는 중입니다 · " + shown + " 경과 (오래 걸리면 중지할 수 있습니다)";
    }
    $("progress-toggle").textContent = label;
  }

  // ---------------------------------------------------------------- 입력창의 팝업(승인 방식, 모델). 한 번에 하나만 연다
  var POPS = { "approval-bar": "approval-chip", "model-bar": "model-chip" };
  function openPop(id) {  // id가 없으면 모두 닫는다
    Object.keys(POPS).forEach(function (k) { $(k).hidden = k !== id; $(POPS[k]).setAttribute("aria-expanded", String(k === id)); });
  }
  Object.keys(POPS).forEach(function (k) { $(POPS[k]).onclick = function () { openPop($(k).hidden ? k : ""); }; });
  document.addEventListener("pointerdown", function (e) { if (!(e.target.closest && e.target.closest(".pop-wrap, .home-pills, .oh-confirm-back"))) openPop(""); });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Tab" && !$("guide").hidden) { trapFocus(e, $("guide")); return; }
    if (e.key !== "Escape") return;
    var popOpen = Object.keys(POPS).filter(function (k) { return !$(k).hidden; })[0];
    if (popOpen) { openPop(""); $(POPS[popOpen]).focus(); return; }  // 팝업이 먼저, 그다음 안내, 그다음 패널을 닫는다
    if (!$("guide").hidden) { closeGuide(); return; }  // 첫 실행 안내는 Esc로 닫는다(건너뜀과 같다. 설정에서 다시 열 수 있다)
    var panel = Object.keys(OPENERS).filter(function (k) { return !$(k).hidden; })[0];
    if (panel) closePanel(panel);
  });
  function trapFocus(e, box) {  // 안내(모달)가 열려 있으면 Tab이 그 안에서만 돈다
    var f = Array.prototype.filter.call(box.querySelectorAll("button, input, select, textarea, a[href]"), function (n) { return !n.disabled && n.offsetParent !== null; });
    if (!f.length) return;
    var first = f[0], last = f[f.length - 1], at = document.activeElement;
    if (e.shiftKey && (at === first || !box.contains(at))) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && (at === last || !box.contains(at))) { e.preventDefault(); first.focus(); }
  }
  function renderApproval() {  // 선택 상자(#approval-level)의 값을 버튼 목록과 입력창의 칩에 그대로 보인다
    var select = $("approval-level"), list = $("approval-options"); list.textContent = "";
    Array.prototype.forEach.call(select.options, function (o) {
      var parts = o.textContent.split(" · "), on = o.value === select.value;
      var b = el("button", "pick" + (o.value === "auto" ? " auto" : "")); b.type = "button";
      b.setAttribute("role", "radio"); b.setAttribute("aria-checked", String(on));
      b.disabled = o.disabled; if (o.disabled) b.title = select.title;
      var text = el("span"); text.appendChild(el("strong", "", parts[0])); text.appendChild(el("span", "", parts.slice(1).join(" · "))); b.appendChild(text);
      b.onclick = function () { openPop(""); if (on) return; select.value = o.value; select.onchange(); renderApproval(); };
      list.appendChild(b);
      if (on) $("approval-chip-label").textContent = parts[0];
    });
    $("approval-chip").classList.toggle("auto-on", select.value === "auto");
  }

  var MODE_HINT = { high_only: "대부분 알림만 하고 실행합니다(삭제·전송 포함). 비밀 유출, 외부 글이 시킨 실행, 설정 변경, 한도 늘리기 같은 일만 묻습니다.", medium_up: "되돌릴 수 없거나 밖으로 나가는 일은 승인을 받습니다. 직접 요청하신 작업은 다시 묻지 않습니다." };
  function setLevel(mode, save) {
    connectPost("/api/approvals/level", { mode: mode, save_default: !!save }).then(function (r) {
      if (r.error) settingsNote("실패: " + r.error);
      loadSettings();
    });
  }
  function sendPreset() {
    var p = $("scope-preset").value; $("scope-test").hidden = p !== "edit_test";
    if (p === "edit_test" && !$("scope-test").value.trim()) return;  // 명령을 적은 뒤에 보낸다
    connectPost("/api/approvals/preset", { preset: p, test_command: $("scope-test").value }).then(function (r) { if (r.error) settingsNote("실패: " + r.error); loadSettings(); });
  }
  $("scope-preset").onchange = sendPreset; $("scope-test").onchange = sendPreset;
  var PRESET_NAMES = { read: "읽기만", edit: "이 폴더 수정까지", edit_test: "수정과 테스트까지" };
  function showScopeBadge(preset) {  // 진행 줄 쪽에 "범위: …"를 계속 보이고, 한 번 클릭으로 확인 없이 해제한다
    var b = $("scope-badge"); b.hidden = !PRESET_NAMES[preset];
    b.textContent = PRESET_NAMES[preset] ? "범위: " + PRESET_NAMES[preset] + " ✕ 해제" : "";
  }
  $("scope-badge").onclick = function () {
    connectPost("/api/approvals/preset", { preset: "" }).then(function (r) { if (r.error) setProgress(r.error); loadSettings(); });
  };
  var AUTO_WARNING = "자동 모드를 켜면 승인 카드가 하나도 뜨지 않습니다. 삭제, 외부 전송, 시스템 명령, 설치, 외부 글이 시킨 실행, 비밀 파일에서 읽은 값이 실린 명령도 묻지 않고 알림만 하고 실행합니다.\n설정·승인·보안 변경처럼 확인이 꼭 필요한 일은 하지 않고, 한도를 늘려야 할 때는 묻지 않고 멈춥니다. 하루 예산과 작업 시간 한도는 설정한 값 그대로입니다.\n이 세션에서만 켜지고 다시 시작하면 꺼집니다.\n\n켤까요?";
  var levelNow = "high_only";
  function showAuto(on) {  // 자동 모드가 켜져 있는 동안은 선택 상자 색과 배너가 계속 보인다
    $("btn-auto-off").hidden = !on; $("auto-banner").hidden = !on;
    if (on) $("approval-level").value = "auto";
    renderApproval();
  }
  var modeTouchedAt = 0;  // 이 창에서 방금 모드를 바꿨으면 잠깐은 서버 값으로 덮지 않는다(2F-35)
  function syncMode(m) {  // 3초 상태 조회의 현재 승인 모드로 입력창 표시를 맞춘다: 다른 창에서 켠 자동 모드도 이 창에 보인다
    if (!m || Date.now() - modeTouchedAt < 4000) return;
    var wasAuto = !$("auto-banner").hidden;
    if (m === "auto") { if (!wasAuto) showAuto(true); return; }
    if (wasAuto) showAuto(false);
    if ($("approval-level").value !== m) { $("approval-level").value = m; levelNow = m; describeLevel(); }
  }
  function describeLevel() {
    var v = $("approval-level").value;
    $("approval-desc").textContent = v === "auto" ? "자동 모드: 승인 카드 없이 알림만 하고 실행합니다. 확인이 꼭 필요한 일은 하지 않습니다. 이 세션에서만 켜지고 다시 시작하면 꺼집니다." : (MODE_HINT[v] || "");
    renderApproval();
  }
  function syncPhoneAuto(on) {  // 켜기는 텔레그램의 /승인 자동. 여기서는 켜져 있음을 보이고 끌 수 있다
    if (on !== undefined) $("phone-auto-banner").hidden = !on;
  }
  $("btn-phone-auto-off").onclick = function () {
    connectPost("/api/phone-auto-off", {}).then(function (r) {
      if (r.error) settingsNote("실패: " + r.error); else syncPhoneAuto(r.on);
    });
  };
  $("btn-auto-off").onclick = function () {
    modeTouchedAt = Date.now();
    connectPost("/api/approvals/level", { mode: "off_auto" }).then(function () { loadSettings(); });
  };
  $("approval-level").onchange = function () {
    var v = $("approval-level").value;
    modeTouchedAt = Date.now();
    if (v === "auto") {  // 경고 화면을 거친다. 취소하면 이전 선택으로 돌아간다. 서버도 로컬·확인 여부를 다시 검사한다
      $("approval-level").value = levelNow; describeLevel();  // 확인하기 전에는 이전 선택을 보인다. 켜지면 loadSettings가 다시 그린다
      ask(AUTO_WARNING).then(function (ok) {
        if (!ok) return;
        modeTouchedAt = Date.now();
        connectPost("/api/approvals/auto", { confirm: true }).then(function (r) { if (r.error) settingsNote("실패: " + r.error); loadSettings(); });
      });
      return;
    }
    setLevel(v, $("approval-save").checked);  // 다른 모드를 고르면 자동 모드는 바로 꺼진다
  };

  // ---------------------------------------------------------------- 모델과 추론 강도(입력창 오른쪽 아래)
  var modelData = null, modelDirty = false;
  function renderModel(r, note) {  // E2: 고르기만으로는 바뀌지 않는다. [적용]을 눌러야 서버에 보낸다
    modelData = r; modelDirty = false;
    var ms = $("model-select"); ms.textContent = "";
    (r.models || []).forEach(function (m) {
      var inUse = m.name === r.model;
      var o = el("option", "", m.name + (inUse ? " (사용 중)" : "")); o.value = m.name;
      if (inUse) o.disabled = true;  // 지금 쓰는 모델은 "사용 중"이고 다시 고를 수 없다
      ms.appendChild(o);
    });
    var shown = r.pending || { model: r.model, effort: r.effort };
    ms.value = shown.model;
    fillEffort(shown.effort || "");
    $("ctx-size").value = String(r.context || "");
    var range = r.context_range || [4096, 2000000];
    $("ctx-size").min = String(range[0]); $("ctx-size").max = String(range[1]);
    var remote = !(settingsData ? settingsData.local !== false : true);
    ms.disabled = remote; $("ctx-size").disabled = remote;
    ms.title = remote ? "이 컴퓨터의 화면에서만 바꿀 수 있습니다" : "";
    $("model-scope").textContent = (r.scope_note || "") + " " + (r.context_note || "");
    $("model-apply").disabled = true;
    $("model-note").textContent = note || (r.pending ? "다음 작업부터 적용" : "");
    $("model-chip-label").textContent = r.model + (r.pending ? " · 적용 대기" : "");
  }
  function fillEffort(value) {
    var es = $("effort-select"); es.textContent = "";
    var spec = ((modelData && modelData.models) || []).filter(function (m) { return m.name === $("model-select").value; })[0] || { reasoning: [] };
    var base = el("option", "", spec.reasoning.length ? "기본" : "지원 안 함"); base.value = ""; es.appendChild(base);
    spec.reasoning.forEach(function (x) { var o = el("option", "", x.label); o.value = x.value; es.appendChild(o); });
    es.value = value;
    var remote = !(settingsData ? settingsData.local !== false : true);
    es.disabled = remote || !spec.reasoning.length;
    es.title = !spec.reasoning.length ? (spec.reasoning_note || "이 모델은 추론 강도를 고를 수 없습니다") : "";
  }
  function loadModel() {
    if (modelDirty || document.activeElement === $("model-select") || document.activeElement === $("effort-select")
        || document.activeElement === $("ctx-size")) return;  // 고르는 중이거나 [적용] 전이면 덮어쓰지 않는다
    api("/api/model").then(function (r) { if (!r.error) renderModel(r); });
  }
  function markModelDirty() {
    modelDirty = true; $("model-apply").disabled = false;
    $("model-chip-label").textContent = ((modelData && modelData.model) || "모델") + " · 적용 전";
    $("model-note").textContent = "[적용]을 누르면 반영됩니다(아직 바뀌지 않음).";
  }
  function applyModel() {  // [적용]: 바꾼 것만 보낸다. 서버가 목록 밖 모델과 범위 밖 컨텍스트 창을 거부한다(이 컴퓨터, CSRF)
    if (!modelData) return;
    var body = {}, shown = modelData.pending || { model: modelData.model, effort: modelData.effort };
    if ($("model-select").value !== shown.model || $("effort-select").value !== (shown.effort || "")) {
      body.model = $("model-select").value; body.effort = $("effort-select").value;
    }
    var text = $("ctx-size").value.trim();
    if (text !== String(modelData.context)) body.context = /^[0-9]+$/.test(text) ? Number(text) : text;  // 숫자가 아니면 그대로 보내 서버가 이유를 알린다
    if (!Object.keys(body).length) { modelDirty = false; renderModel(modelData); return; }
    $("model-apply").disabled = true;
    (csrf ? Promise.resolve() : api("/api/connections").then(function (x) { if (x.csrf) csrf = x.csrf; }))
      .then(function () { return connectPost("/api/model", body); })
      .then(function (r) {
        if (r.error) { $("model-note").textContent = r.error; $("model-apply").disabled = false; return; }
        renderModel(r, (r.result === "pending" || r.busy ? "다음 작업부터 적용. " : "적용했습니다. ") + (body.model ? (r.cache_note || "") : ""));
      });
  }
  $("model-select").onchange = function () { fillEffort(""); markModelDirty(); };  // 고르기만: 보내지 않는다(모델이 바뀌면 추론 강도는 기본으로)
  $("effort-select").onchange = markModelDirty;
  $("ctx-size").oninput = markModelDirty;
  $("model-apply").onclick = applyModel;

  var WORKSTYLE_KEYS = ["methods.enabled", "gear.enabled", "gear3.max_minutes", "gear3.max_usd", "signals.enabled", "multi_item.enabled", "knowhow_link.enabled",
    "compare.enabled", "compare.run_limit_usd", "compare.month_limit_usd",
    "supervisor.plan_check.enabled", "supervisor.checkpoint.enabled", "supervisor.verify.enabled"];  // 일하는 방식은 한곳에
  var GROUPS = [
    ["자주 쓰는 설정", []],
    ["작업 방식", WORKSTYLE_KEYS],
    ["연결", ["channels.telegram", "channels.web", "channels.cli", "pairing."]],
    ["승인과 안전", ["approvals.", "tools.", "safety.", "commands.", "supervisor.", "tuning."]],
    ["대화 기록", ["history."]],
    ["기억", ["memory."]],
    ["스킬과 도구", ["skills.", "apps."]],
    ["예산과 한도", ["limits."]],
    ["실패와 긴 작업 대응", ["guards.", "plan.", "reasoning.raise_on_failure", "escalation.", "intent.", "prohibit.", "verify.", "multi_item.", "methods.", "gear.", "ask_rules.", "type_check.", "read_write_check.", "signals."]],
    ["모델 재시도", ["provider.", "budget", "model", "run_", "task_", "slow_", "context", "reasoning."]],  // "예산과 한도"와 헷갈리지 않는 이름
    ["첨부 파일", ["attachments."]],
    ["화면", ["ui."]],
    ["예약", ["schedule."]],
    ["고급", ["queue.", "config_version"]]
  ];
  var GRACE = { 0: "끔(한도에 닿으면 바로 멈춤)", 1: "조금", 2: "보통(권장)", 3: "넉넉" };
  var GRACE_HELP = "작업이 길어져 시간·비용 한도에 닿았을 때, 진전이 있으면 어부바가 한도를 스스로 늘려 끝까지 마칩니다. 끔: 닿으면 바로 멈춤 · 조금: 2번, 2배까지 · 보통: 3번, 3배까지 · 넉넉: 4번, 4배까지(시간은 아래 \"한 번 작업 시간 최대\"를 넘지 않음).";
  var NAMES = {
    "channels.cli.enabled": ["CLI 채널 사용", "바꿔도 달라지는 동작을 코드에서 찾지 못했어요."],
    "channels.web.enabled": ["웹 화면 사용", "끄면 연결 상태에 '꺼져 있음'으로 보여요. 지금 켜 둔 웹 화면은 그대로 열려 있어요."],
    "channels.web.host": ["웹 화면 접속 주소", "웹 화면이 받는 주소예요. 0.0.0.0이면 이 컴퓨터 밖에서도 닿을 수 있고, 다시 켠 뒤 적용돼요."],
    "channels.telegram.allowed_user_ids": ["텔레그램 허용 사용자", "여기 있는 사용자만 텔레그램에서 말을 걸 수 있어요. 페어링하면 채워져요."],
    "channels.telegram.max_message_parts": ["긴 답 나누기 최대 조각 수", "긴 답은 이 수까지만 나눠 보내고, 넘치면 생략 안내를 붙여요."],
    "channels.telegram.locked": ["텔레그램 잠금", "잠기면 텔레그램으로 답을 보내지 않아요. 폰의 /잠금으로 켜요."],
    "channels.telegram.read_folders": ["텔레그램에서 읽을 수 있는 폴더", "넣은 폴더는 작업 공간 밖이어도 텔레그램에서 읽을 수 있어요. 비우면 밖은 읽지 않아요. 폰의 /폴더로 바꿔요."],
    "channels.telegram.max_send_chars": ["텔레그램 답 한 조각 글자 수", "답 한 조각이 이보다 길면 나눠 보내요. 최대 4,000이고 폰의 /분량으로도 바꿔요."],
    "pairing.code_digits": ["페어링 코드 자리수", "새로 만드는 페어링 코드의 숫자 자리수가 바뀌어요."],
    "pairing.code_ttl_min": ["페어링 코드 유효 시간(분)", "이 시간이 지나면 페어링 코드를 쓸 수 없어요."],
    "pairing.max_attempts": ["페어링 코드 시도 횟수", "이만큼 틀리면 페어링 코드가 폐기돼요."],
    "supervisor.extra_block.enabled": ["감독 추가 차단", "켜면 외부 글이나 비밀 파일을 읽은 뒤 승인 카드 없이 실행되려는 삭제·설치·전송을 막아요(대상을 메시지에 적었으면 경고만). 끄면 기록만 해요."],
    "tools.shell.delete_exempt_session_created": ["이번 작업에서 만든 파일 삭제는 확인 생략", "켜면 이번 작업에서 만든 파일만 지우는 셸 명령은 확인 카드 없이 실행해요."],
    "safety.push.allowed_remotes": ["푸시 허용 저장소", "여기 없는 저장소로 푸시하면 승인 카드가 떠요. 비어 있으면 항상 카드예요."],
    "safety.push.protected_branches": ["보호 브랜치", "이 브랜치로 푸시할 때는 항상 승인 카드가 떠요."],
    "safety.push.max_added_bytes": ["푸시 자동 검사 크기 상한(바이트)", "추가한 줄이 이보다 크면 자동 검사 대신 승인 카드가 떠요."],
    "safety.auto_pass.max_outside_files": ["작업 공간 밖 읽기 파일 수 상한", "한 실행에서 이 수를 넘겨 읽으려 하면 승인 카드가 떠요."],
    "safety.auto_pass.max_outside_mb": ["작업 공간 밖 읽기 크기 상한(MB)", "한 실행에서 합계가 이를 넘으면 승인 카드가 떠요."],
    "safety.auto_pass.max_deletes": ["카드 없는 삭제 건수 상한", "한 실행에서 휴지통으로 옮기는 삭제가 이 수를 넘으면 승인 카드가 떠요."],
    "safety.screen_capture_max": ["한 실행의 화면 찍기 수", "한 번의 실행에서 화면을 이 수만큼만 찍을 수 있어요."],
    "safety.provenance_local_window": ["외부 문장 경고 기준 글자 수", "키우면 파일·명령 출력과 겹친다고 보는 기준이 길어져 경고가 줄어요."],
    "safety.provenance_boilerplate": ["외부 문장 경고 제외 상용구", "여기 맞는 줄은 외부 문장 경고에서 겹침으로 세지 않아요."],
    "limits.time_extension_mode": ["시간 한도 연장 판단 방식", "rule은 코드 규칙으로(모델 호출 없음), review는 모델에 한 번 더 물어 시간을 늘릴지 정해요."],
    "attachments.max_file_mb": ["첨부 파일당 크기 한도(MB)", "이보다 큰 파일은 첨부할 수 없어요."],
    "attachments.max_files_per_message": ["한 메시지의 첨부 수 한도", "한 메시지에 이 수까지만 첨부할 수 있어요."],
    "attachments.keep_days": ["첨부 보관 일수", "이 일수가 지난 첨부 파일은 정리해요."],
    "attachments.extract_max_chars": ["첨부 글자 추출 상한", "첨부에서 뽑아 읽는 글자 수의 최대치가 바뀌어요."],
    "attachments.allowed": ["허용 첨부 형식(쓰지 않음)", "이제 실행 파일만 빼고 모두 받아요. 이 목록은 쓰지 않아요."],
    "provider.retry.max_attempts_429": ["요청 과다 시 재시도 횟수", "429(요청 과다)가 나면 이만큼 다시 시도해요."],
    "provider.retry.max_attempts_5xx": ["서버 오류 시 재시도 횟수", "5xx(서버 오류)가 나면 이만큼 다시 시도해요."],
    "provider.retry.max_attempts_timeout": ["시간 초과 시 재시도 횟수", "시간 초과나 연결 끊김이면 이만큼 다시 시도해요."],
    "provider.retry.base_delay_sec": ["재시도 대기 시작 값(초)", "다시 시도하기 전 첫 대기 시간이 바뀌고, 그 뒤로 점점 늘어요."],
    "provider.retry.max_retry_wait_sec": ["재시도 대기 합계 상한(초)", "대기 합계가 이를 넘으면 일시 정지해요."],
    "provider.pause_notify": ["일시 정지 알림", "켜면 일시 정지를 채널에 알려요."],
    "context.auto_compact_tokens": ["대화 자동 줄이기 기준(토큰)", "직전 입력이 이 값 이상이면 다음 호출 전에 대화를 줄여요."],
    "context.auto_compact_stage1_min_share": ["자동 줄이기 1단계 최소 비율", "1단계가 이 비율만큼도 못 줄이면 바로 요약으로 넘어가요."],
    "memory.require_evidence": ["기억 저장 때 근거 요구", "켜면 내 메시지의 말을 근거로 댈 수 있을 때만 저장해요."],
    "memory.max_entry_chars": ["기억 한 항목 글자 수 상한", "기억 항목 하나에 담을 수 있는 글자 수가 바뀌어요."],
    "memory.max_entries": ["기억 항목 수 상한", "기억 항목을 이 수까지만 둘 수 있어요."],
    "memory.max_saves_per_day": ["하루 기억 저장 횟수 상한", "하루에 저장할 수 있는 횟수가 바뀌어요."],
    "memory.load_budget_tokens": ["시작할 때 불러올 기억 예산", "대화를 시작할 때 불러오는 기억의 양(토큰)이 바뀌어요."],
    "memory.session_index": ["지난 대화 검색 기록", "켜면 지난 대화의 내 말과 마지막 답을 검색할 수 있게 기록해요."],
    "memory.index_tool_output": ["도구 출력도 검색 기록에 포함", "지금은 바꿔도 기록하지 않아요."],
    "memory.search_max_calls_per_request": ["한 요청의 지난 대화 검색 횟수", "요청 하나에서 지난 대화를 이 수까지만 검색해요."],
    "memory.search_max_tokens": ["지난 대화 검색 결과 크기 상한", "검색이 한 번에 돌려주는 양의 최대치가 바뀌어요."],
    "skills.import_dir": ["스킬 가져오기 폴더", "스킬 이름만 적고 가져올 때 이 폴더에서 찾아요. 비우면 작업 폴더의 skill-pack이에요."],
    "config_version": ["설정 파일 버전", "모르는 버전이면 경고만 해요."],
    "queue.max_waiting": ["작업 대기열 길이", "기다릴 수 있는 작업 수가 바뀌어요."],
    "queue.midrun_apply": ["작업 중 새 말 바로 반영", "끄면 작업 중에 보낸 말이 지금 작업이 끝난 뒤에 실행돼요."],
    "budget.daily_usd": ["하루 비용 한도(USD)", "하루에 쓸 수 있는 환산 비용의 최대치입니다. 닿으면 그날은 새 작업을 멈춥니다."],
    "skills.tools_schedule_any": ["예약 실행에서 도구 쓰기", "켜면 예약 작업이 사용자 도구를 쓸 수 있습니다."],
    "skills.tools_remote_any": ["원격 요청에서 도구 쓰기", "켜면 Telegram 같은 원격 요청도 사용자 도구를 쓸 수 있습니다."],
    "skills.max_skills": ["승인해 둘 수 있는 스킬 수", "넘으면 새 스킬을 승인할 수 없습니다."],
    "apps.enabled": ["외부 앱 사용", "끄면 외부 앱 도구를 모델에게 보이지 않고 설치도 하지 않습니다."],
    "apps.relay_enabled": ["외부 앱 릴레이(구독 로그인 중계)", "켜져 있으면 model: relay인 외부 앱의 모델 호출을 어부바 로그인으로 보냅니다(로그인 정보는 앱에 넘기지 않고 실행마다 임시 키만 줍니다). 기본 켜짐."],
    "apps.relay_port": ["외부 앱 릴레이 포트", "127.0.0.1에만 엽니다."],
    "apps.relay_daily_requests": ["외부 앱 릴레이 하루 요청 수 상한", "앱마다 셉니다. 0이면 제한 없음."],
    "apps.relay_daily_tokens": ["외부 앱 릴레이 하루 토큰 상한", "앱마다 셉니다. 0이면 제한 없음."],
    "apps.ollama_url": ["외부 앱용 Ollama 주소", "model: ollama인 외부 앱에 넘기는 주소입니다."],
    "apps.idle_minutes": ["외부 앱 자동 끄기(분)", "이 시간 동안 쓰지 않은 앱은 다음 호출 때 끄고 다시 띄웁니다."],
    "apps.output_max_kb": ["외부 앱 출력 한도(KB)", "넘으면 자르고 표시합니다."],
    "skills.max_loaded_per_conversation": ["한 대화에서 불러올 스킬 수", "한 대화에서 동시에 쓰는 스킬의 최대 개수입니다."],
    "skills.summary_max_chars": ["스킬 목록 한 줄 길이", "스킬·도구 목록에 보이는 요약의 최대 글자 수입니다."],
    "skills.find_threshold": ["스킬 찾기 기준", "높일수록 요청과 아주 비슷한 스킬만 찾아 줍니다."],
    "skills.propose_after_task": ["작업 뒤 스킬 저장 제안", "켜면 작업이 끝날 때 '스킬로 저장할까요?'를 한 번 묻습니다."],
    "skills.folder_skills": ["폴더별 스킬(준비 중)", "아직 동작하지 않는 자리입니다. 바꿀 필요가 없습니다."],
    "skills.versions_kept": ["스킬 이전 버전 보관 수", "스킬마다 남겨 두는 지난 버전의 수입니다."],
    "skills.trash_days": ["삭제한 스킬 보관 일수", "삭제한 스킬·도구를 휴지통에 두는 일수입니다."],
    "reasoning.scheduled": ["예약 실행의 추론 강도", "예약 실행에서 쓰는 강도입니다. 모델의 강도 선택이 닫혀 있으면 아직 쓰이지 않습니다.", { low: "낮음", medium: "보통", high: "높음", xhigh: "아주 높음" }],
    "supervisor.meta.notice.same_call": ["알림: 같은 호출 반복", "같은 호출이 같은 결과로 3번 반복되면 모델에게 알리고 화면에 한 줄을 보여요. 끄면 기록만 합니다."],
    "supervisor.meta.notice.same_error": ["알림: 같은 오류 반복", "같은 오류가 되풀이되면 모델에게 알리고 화면에 한 줄을 보여요. 끄면 기록만 합니다."],
    "supervisor.meta.notice.plan_stall": ["알림: 계획 항목 정체", "계획 항목이 오래 그대로면 모델에게 알리고 화면에 한 줄을 보여요. 끄면 기록만 합니다."],
    "supervisor.meta.notice.no_progress": ["알림: 진척 부진", "시간 한도의 절반이 지나도 새로 끝낸 항목이 없으면 모델에게만 알려요. 끄면 기록만 합니다."],
    "supervisor.meta.notice.compaction": ["알림: 압축 품질 의심", "대화를 줄인 뒤 같은 시도가 늘면 모델에게 알리고 화면에 한 줄을 보여요. 끄면 기록만 합니다."],
    "supervisor.meta.notice.evidence": ["알림: 완료 근거 불일치", "완료로 적은 근거가 도구 기록과 맞지 않으면 모델에게만 알려요. 끄면 기록만 합니다."],
    "tuning.same_call_repeats": ["같은 호출 알림 기준", "같은 호출이 같은 결과로 이 횟수만큼 반복되면 알립니다."],
    "tuning.short_run_calls": ["짧은 작업 기준", "모델 호출이 이보다 적은 작업에는 알림을 보내지 않습니다."],
    "tuning.no_progress_time_ratio": ["진척 부진 기준", "시간 한도의 이 비율이 지나도록 끝낸 항목이 없으면 알립니다(0.5 = 절반)."],
    "supervisor.checkpoint.enabled": ["중간 점검(감독관)", "긴 작업이 막히거나 한도에 가까우면 다른 맥락의 모델이 뒤에서 확인해 알려 줘요. 작업은 기다리지 않고, 켜면 비용이 늘어요. 바꾸면 바로 적용돼요."],
    "guards.block_repeats": ["같은 실패 호출 막기", "같은 도구를 같은 인자로 두 번 같은 이유로 실패했고 바뀐 것이 없으면 세 번째는 실행하지 않아요."],
    "reasoning.raise_on_failure": ["실패하면 추론 강도 올리기", "평소에는 보통 강도로 일하고, 검사 실패나 호출 차단이 생기면 그 작업에서 한 번 올려요."],
    "escalation.enabled": ["막히면 강한 추론에 넘기기", "막히면 새 맥락에서 가장 높은 강도로 조언을 한 번 받아요. 켜면 비용이 늘어요."],
    "plan.enforce_steps": ["단계 순서 강제", "계획의 완료 표시는 성공한 도구 실행 뒤에 한 단계씩만 받고, 남은 단계가 있으면 답을 한 번 되돌려요. 켜면 시간과 비용이 늘 수 있어요."],
    "supervisor.verify.enabled": ["답 검증과 완료 검토(감독관)", "긴 작업의 답을 보낸 뒤 다른 맥락의 모델이 한 번 확인해 \"추가 확인\"으로 알려 줘요. 코드가 확인한 부족만 스스로 보강해요. 켜면 비용이 늘어요. 바꾸면 바로 적용돼요."],
    "supervisor.plan_check.enabled": ["질문 이해 검토(감독관)", "요구가 여럿이거나 긴 요청은, 원문의 금지·범위·산출물이 빠졌는지 다른 맥락의 모델이 뒤에서 한 번 확인해 알려 줘요. 켜면 비용이 조금 늘어요. 바꾸면 바로 적용돼요."],
    "supervisor.plan_check.min_requirements": ["계획 검토: 요구사항 수 문턱", "요구사항이 이 수 이상이면 확인합니다(요청이 긴 경우에도 확인합니다)."],
    "supervisor.plan_check.min_request_chars": ["계획 검토: 요청 길이 문턱", "요청이 이 글자 수 이상이면 확인합니다."],
    "supervisor.plan_check.max_request_chars": ["계획 검토: 보내는 요청 길이 상한", "이보다 긴 요청은 앞부분만 보냅니다."],
    "safety.non_git_edit": ["git 없는 폴더에서 파일 고칠 때", "git이 아닌 폴더는 원본이 바로 바뀝니다. 처음 한 번 알릴지 정합니다."],
    "safety.non_git_backup": ["git 없는 폴더 수정 전 백업", "켜면 처음 고치기 직전에 원본을 백업 폴더에 복사합니다."],
    "safety.backup_max_file_mb": ["백업 파일 하나 크기 한도(MB)", "이보다 큰 파일은 백업하지 않습니다."],
    "safety.backup_max_session_mb": ["한 세션 백업 총량 한도(MB)", "이 크기를 넘으면 더 백업하지 않습니다."],
    "safety.backup_retention_days": ["백업 보관 일수", "이 일수가 지난 백업은 지웁니다."],
    "skills.tools_enabled": ["사용자 도구", "켜면 승인한 도구를 모델이 쓸 수 있습니다. 도구는 사용자 계정 권한으로 코드를 실행하며 샌드박스가 없어 파일·네트워크를 실제로 막지 못합니다. 켤 때 경고를 한 번 더 보여 줍니다."],
    "skills.max_tools": ["켜 둘 수 있는 도구 수", "한 번에 켜 둘 수 있는 사용자 도구의 수입니다."],
    "skills.tool_output_max_kb": ["도구 출력 상한(KB)", "도구 출력이 이보다 길면 잘라서 모델에게 넘기고 잘렸다고 표시합니다."],
    "history.enabled": ["대화 기록 남기기", "끄면 이후 대화는 목록과 검색에 남지 않습니다. 이미 있는 기록은 그대로 있고, 기억과 감사 기록은 따로입니다."],
    "history.title_chars": ["대화 제목 글자 수", "대화 제목은 첫 사용자 메시지의 앞부분으로 코드가 만듭니다(모델을 부르지 않습니다)."],
    "history.trash_days": ["휴지통 보관 일수", "삭제한 대화를 이 일수 동안 휴지통에 두었다가 영구 삭제합니다."],
    "skills.enabled": ["스킬 사용", "승인한 스킬을 모델에게 목록으로 알리고 불러오게 합니다. 끄면 스킬을 쓰지 않습니다."],
    "history.retention_days": ["대화 보관 기간", "이 일수 동안 활동이 없는 대화는 시작할 때 휴지통으로 옮깁니다(바로 지우지 않습니다). 0이면 자동으로 정리하지 않습니다. 고정한 대화는 빼 둡니다."],
    "history.allow_lan": ["같은 와이파이에서 대화 기록 보기", "켜면 같은 네트워크의 다른 기기도 대화 기록을 읽을 수 있습니다. 기록에는 비밀이 섞여 있을 수 있어 기본은 꺼짐입니다. 바꾸기는 이 컴퓨터에서만 됩니다."],
    "history.scheduled_group_collapsed": ["예약 실행 대화 묶음 접어 두기", "예약이 만든 대화는 목록 아래 따로 모으고, 처음에는 접어 둡니다."],
    "commands.natural_language": ["말로 하는 명령 사용", "켜면 \"내일 9시에 ○○ 해줘\"처럼 말로도 예약·기억·설정 명령을 시킬 수 있습니다. 끄면 슬래시 명령(/로 시작)만 됩니다. 실행 중인 화면에는 다음 시작부터 적용됩니다."],
    "commands.confirm_mode": ["말 명령 확인 방식", "기본: 읽기는 바로, 되돌릴 수 있는 변경은 바로 하고 취소 방법을 알리며, 예약 만들기·백업 복원·설정 변경·개선은 항상 확인 카드를 띄웁니다. 항상 확인: 되돌릴 수 있는 변경도 카드를 띄웁니다. 확인 없이 실행하는 선택지는 없습니다.", { smart: "기본", always: "항상 확인" }],
    "commands.max_per_turn": ["한 번에 실행할 말 명령 수", "메시지 하나에서 말 명령을 이만큼까지 실행합니다."],
    "commands.log": ["말 명령 기록 남기기", "실행하거나 거부한 말 명령과 근거 문장을 기록합니다(~/.ohbuba/command_log.jsonl)."],
    "limits.grace.level_interactive": ["긴 작업 여유", GRACE_HELP + " 바로 적용됩니다(다음 한도 도달부터).", GRACE],
    "limits.grace.level_scheduled": ["예약 실행의 한도 유예 수준(한도를 넘어도 이어 가는 정도)", GRACE_HELP + " 예약마다 따로 정하지 않으면 이 값을 씁니다.", GRACE],
    "limits.hard_max_minutes": ["한 번 작업 시간 최대(분)", "한 번 시킨 작업이 아무리 길어져도 이 시간(분)을 넘기지 않습니다. 기본 90분이면 대부분의 큰 작업이 끝납니다."],
    "limits.interactive_cost_usd": ["한 번 작업 비용 최대(USD)", "한 번 시킨 작업이 쓸 수 있는 환산 비용의 최대치입니다. 한 작업이 폭주해 하루 예산을 다 쓰지 않게 하는 안전장치입니다."],
    "limits.max_concurrent_conversations": ["동시에 일하는 대화 수", "한 번에 몇 개의 대화가 동시에 일할 수 있는지입니다. 1이면 지금처럼 한 번에 한 대화만 일하고, 다른 대화는 순서를 기다립니다. 2는 일부 미검증입니다: 서버 재시작 복원, 작업 사본(worktree), 텔레그램의 두 대화 표시, 실제 모델 동시 실행은 확인하지 못했습니다. 승인 모드와 하루 예산은 두 대화가 함께 쓰고, 승인 카드는 두 대화의 것이 동시에 뜰 수 있습니다."],
    "limits.review_call_max_usd": ["한도 재검토 호출 1회 비용 상한", "재검토 질문 한 번에 쓸 수 있는 최대 비용입니다(USD). 넘을 것 같으면 묻지 않고 멈춥니다."],
    "limits.grace.loop_repeat_calls": ["루프로 보는 같은 호출 반복 횟수", "최근 20단계에서 같은 도구 호출이 이만큼 반복되면 모델에게 묻지 않고 멈춥니다."],
    "limits.grace.loop_repeat_errors": ["루프로 보는 같은 오류 반복 횟수", "같은 오류가 이만큼 반복되면 멈춥니다."],
    "limits.grace.loop_no_progress_steps": ["진전 없음으로 보는 단계 수", "최근 이 단계 수 동안 새 정보·변경·통과가 없으면 멈춥니다."],
    "schedule.enabled": ["예약 작업 사용", "켜면 정한 시각마다 사용자가 없을 때 예약을 실행합니다. 웹 서버나 서비스가 켜져 있어야 하고, 바꾸면 바로 적용됩니다. 끄면 돌고 있는 실행은 끝까지 돌고 기다리던 실행은 하지 않습니다."],
    "schedule.default_timezone": ["기본 시간대", "새 예약에 쓰는 시간대입니다(IANA 이름, 예: Asia/Seoul)."],
    "schedule.digest_time": ["하루 요약 보내는 시각", "알림을 '하루 요약'으로 정한 예약의 결과를 모아 보내는 시각입니다(HH:MM, 기본 시간대 기준)."],
    "schedule.default_notify": ["알림 기본값", "새 예약의 알림 방식입니다.", { always: "매번 알림", on_issue: "문제가 있을 때만", digest: "하루 요약" }],
    "schedule.default_memory": ["예약 실행의 기억 사용 기본값", "예약 실행은 기억을 저장하지 않습니다. 읽기만 하거나 쓰지 않습니다.", { read: "읽기만", off: "사용 안 함" }],
    "schedule.default_on_approval_needed": ["범위 밖의 일이 필요할 때 기본 동작", "예약 실행 중 미리 허용하지 않은 일이 필요할 때입니다.", { stop: "멈추고 알림", skip: "그 일만 건너뛰고 계속", wait: "승인을 기다림" }],
    "schedule.default_limits.max_minutes": ["1회 시간 상한 기본값", "새 예약의 한 번 실행 시간 상한입니다.", { 5: "5분", 15: "15분", 25: "25분" }],
    "schedule.default_limits.max_cost_usd": ["1회 비용 상한 기본값", "새 예약의 한 번 실행 비용 상한입니다.", { 0.5: "$0.5", 1: "$1", 2: "$2" }],
    "schedule.default_limits.max_steps": ["1회 단계 상한 기본값", "한 번 실행에서 도구를 부를 수 있는 횟수입니다."],
    "schedule.per_schedule_daily_usd": ["예약 하나의 하루 비용 상한", "넘으면 그날 남은 실행을 건너뜁니다. 하루는 이 컴퓨터 시간대 자정에 바뀝니다."],
    "schedule.per_schedule_monthly_usd": ["예약 하나의 월 비용 상한", "넘으면 그달 남은 실행을 건너뜁니다."],
    "schedule.total_daily_usd": ["모든 예약의 하루 비용 합계 상한", "넘으면 그날 모든 예약을 멈춥니다. 일일 예산에도 합산됩니다. 하루는 일일 예산처럼 이 컴퓨터 시간대 자정에 바뀝니다."],
    "schedule.auto_disable_after_failures": ["연속 실패 시 자동으로 끄기", "연속으로 이만큼 실패하면 예약을 끕니다. 다시 켜는 것은 사용자가 합니다."],
    "schedule.max_schedules": ["켜 둘 수 있는 예약 수", "넘으면 새로 켜거나 만들 때 거절합니다."],
    "schedule.max_queue": ["실행을 기다릴 수 있는 예약 수", "넘으면 건너뛰고 기록합니다."],
    "schedule.min_interval_min": ["간격 예약의 최소 간격", "30분보다 짧게는 할 수 없습니다."],
    "schedule.catchup_grace_min": ["놓친 실행의 늦은 실행 유예", "컴퓨터가 꺼져 있다 켜졌을 때 이 시간 안이면 한 번 늦게 실행합니다."],
    "schedule.tick_sec": ["예약 확인 주기", "실행 시각이 지난 예약을 찾는 주기입니다."],
    "approvals.mode": ["승인 방식 기본값", "새 세션을 시작할 때 쓰는 승인 방식입니다. 자동 모드는 저장하지 않고 켤 때마다 경고가 나옵니다.", { "": "정하지 않음(옛 설정 또는 고위험만 확인)", high_only: "고위험만 확인", medium_up: "중위험까지 확인" }],
    "approvals.default_level": ["옛 승인 수준(읽기만 함)", "예전 설정 값입니다. 승인 모드가 정해져 있지 않을 때만 새 모드로 옮겨 읽습니다.", { always: "매번 확인", few: "적게 확인", all: "모두 허용" }],
    "approvals.user_request.skip_approval": ["직접 요청한 작업은 다시 묻지 않기", "대상을 메시지에 적은 작업은 승인 카드 없이 알림만 하고 진행합니다."],
    "approvals.user_request.notice_delay_sec": ["알림 뒤 취소 대기(초)", "0이면 바로 진행합니다. 1~10초를 두면 그동안 [중지]로 취소할 수 있습니다."],
    "approvals.user_request.exclude_code_blocks": ["코드 블록·인용 속 글자는 요청으로 보지 않기", "붙여 넣은 외부 글 속 지시가 내 요청으로 인정되는 것을 줄입니다."],
    "approvals.user_request.bulk_notice_threshold": ["묶어서 알릴 건수", "한 요청에서 고위험이 이만큼 이상이면 한 번에 알립니다."],
    "approvals.remote.allow_high_risk_requests": ["원격 요청의 고위험 허용", "Telegram에서 한 요청의 고위험도 알림 후 진행합니다. 승인 카드를 원격에서 눌러도 되는지는 따로 정합니다(켤 때 경고)."],
    "memory.save_mode": ["기억 저장 방식", "대화에서 알게 된 것을 기억에 저장하는 방법입니다.", { auto: "저장한 뒤 알림", confirm: "저장하기 전에 확인", off: "저장하지 않음" }],
    "ui.details_always_open": ["자세히를 항상 펼침", "답변 아래 '자세히'를 처음부터 펼쳐 둡니다."],
    "ui.theme": ["테마", "화면 밝기입니다. 이 브라우저에만 저장됩니다.", { system: "기기 설정 따름", light: "밝게", dark: "어둡게" }],
    "ui.font_size": ["글자 크기", "화면 글자 크기입니다. 이 브라우저에만 저장됩니다.", { small: "작게", normal: "보통", large: "크게" }],
    "ui.enter_to_send": ["Enter로 보내기", "PC에서 Enter 키로 메시지를 보냅니다. 이 브라우저에만 저장됩니다."],
    "approvals.approve_high_risk_remote": ["고위험 카드를 폰에서 눌러 승인하기", "켜면 폰(Telegram)에 뜬 고위험 승인 카드를 폰에서 눌러 승인할 수 있습니다. 폰에서 시킨 고위험 작업을 알림 후 진행할지는 '원격 요청의 고위험 허용'이 따로 정합니다."],
    "channels.telegram.outbound": ["텔레그램에서 외부 행동", "deny면 텔레그램에서 시킨 일은 푸시·발송을 하지 않습니다. card면 승인 카드를 거쳐 합니다. 이 컴퓨터에서만 바꿉니다."],
    "channels.telegram.read_all": ["텔레그램에서 작업 공간 밖 읽기", "켜면 이 컴퓨터처럼 읽습니다. 비밀 경로는 계속 거부합니다. 끄면 /폴더로 허용한 폴더만 읽습니다."],
    "channels.telegram.approve_high_risk": ["고위험 카드를 텔레그램에서 승인하기", "삭제 같은 고위험 카드와 스킬·도구·외부 앱 검토 카드를 텔레그램에서 승인합니다. 텔레그램 계정이나 폰을 가진 사람도 승인할 수 있습니다. 끄면 이 컴퓨터에서만 승인합니다."],
    "channels.telegram.schedule_cards": ["예약 카드를 텔레그램으로 받기", "예약 실행의 승인 카드를 폰에서도 봅니다. 폰 계정이 탈취되면 예약 작업의 카드를 승인할 수 있습니다. 끄려면 이 항목을 끄세요."],
    "channels.telegram.send_files": ["텔레그램으로 파일 보내기", "외부 행동이 card일 때만 동작합니다. 보낼 때마다 승인 카드가 뜨고, 파일은 텔레그램 서버를 거칩니다(형식 제한 없음, 10MB 이하)."],
    "approvals.confirm_hash_chars": ["원격 확인 코드 자리수", "Telegram의 외부 행동 카드에서 해시 앞자리를 입력받을 길이입니다(0이면 버튼만). 이 컴퓨터에서만 바꿉니다."],
    "approvals.confirm_timeout_sec": ["확인 코드 입력 대기(초)", "이 시간 안에 해시 앞자리를 입력해야 해요."],
    "approvals.wait_counts_toward_run_limit": ["승인 대기를 실행 시간에 넣기", "켜면 승인을 기다린 시간도 한 번 실행의 시간 한도(기본 30분)에 들어갑니다."],
    "approvals.card.show_diff": ["카드에 변경 미리보기 보이기", "파일 수정 카드에 바뀌는 줄을 미리 보여 줍니다(비밀은 가림)."],
    "approvals.card.diff_max_lines": ["변경 미리보기 최대 줄 수", "이보다 길면 앞부분만 보이고 나머지는 '외 N줄'로 줄입니다."],
    "approvals.log.enabled": ["승인 기록 남기기", "무엇을 허용·거절했는지 ~/.ohbuba/approvals/log.jsonl에 남깁니다(비밀·개인정보는 남기지 않음)."],
    "approvals.log.retention_days": ["승인 기록 보관 기간(일)", "이 기간이 지난 기록은 정리합니다."],
    "approvals.rules.enabled": ["허용 규칙 사용", "카드의 [이번 대화 허용]·[이 폴더 허용]으로 만든 규칙이 같은 종류의 중위험 요청을 다시 묻지 않습니다. 고위험에는 규칙이 없습니다."],
    "approvals.rules.session_rules": ["이번 대화 규칙", "새 대화를 시작하면 사라지는 규칙을 허용합니다."],
    "approvals.rules.folder_rules": ["이 폴더 규칙", "그 폴더에서만 쓰이는 규칙을 허용합니다(기본 30일 뒤 만료)."],
    "approvals.rules.global_rules": ["모든 폴더 규칙", "켜면 모든 폴더에서 같은 요청을 묻지 않게 됩니다(기본 90일 뒤 만료). 기본은 꺼짐입니다."],
    "approvals.rules.folder_ttl_days": ["이 폴더 규칙 유효 기간(일)", "지나면 규칙이 사라집니다."],
    "approvals.rules.global_ttl_days": ["모든 폴더 규칙 유효 기간(일)", "지나면 규칙이 사라집니다."],
    "approvals.rules.max_rules": ["규칙 최대 개수", "넘으면 가장 오래 안 쓴 규칙을 지울지 묻습니다."],
    "approvals.rules.suggest_after": ["규칙 버튼이 보이기 시작하는 허용 횟수", "같은 종류를 이만큼 허용한 뒤 카드에 규칙 버튼이 나옵니다."],
    "approvals.rules.scheduled_use_rules": ["예약 실행에서도 규칙 쓰기", "기본은 꺼짐: 예약 실행은 만들 때 허용한 범위만 봅니다."],
    "approvals.batch.enabled": ["수정 묶음 승인", "지금은 효과가 없습니다(파일 수정은 어느 승인 방식에서도 묻지 않습니다)."],
    "approvals.batch.max_items": ["한 묶음 최대 항목 수", "지금은 효과가 없습니다."],
    "approvals.scope_presets": ["작업 범위 선택 보이기", "입력창 옆에 읽기만 / 이 폴더 수정까지 / 수정과 테스트까지 선택을 보입니다."],
    "approvals.remote.allow_rule_creation": ["원격에서 규칙 만들기", "기본은 꺼짐: 규칙은 이 컴퓨터의 카드 버튼으로만 만듭니다."],
    "approvals.auto.keep_across_restart": ["자동 모드를 다시 시작 뒤에도 유지", "항상 꺼짐입니다. 자동 모드는 켤 때마다 경고가 나옵니다."],
    "approvals.auto.pause_after_high_risk": ["자동 모드의 일시 멈춤 기준", "고위험만 확인에서는 에이전트가 만든 고위험 작업이 이 수를 넘으면 계속할지 묻고, 자동 모드에서는 묻지 않고 멈춥니다(기본 0: 끔)."],
    "approvals.auto.confirm_by_speech": ["말로 자동 모드를 켜 달라고 할 때", "경고 화면을 엽니다. 말만으로는 켜지지 않습니다.", { warn_screen: "경고 화면 열기" }],
    "safety.remote_restore": ["Telegram에서 백업 복원 허용", "켜면 Telegram이나 다른 기기에서도 /백업 복원을 할 수 있습니다(확인 카드는 그대로). 끄면 이 컴퓨터(웹·CLI)에서만 됩니다."],
    "approvals.max_approvals_per_task": ["한 작업의 승인 요청 한도", "한 작업의 승인 요청이 이 수를 넘으면 더 묻지 않고 거절해요."],
    "approvals.alert_after_sec": ["승인 카드 알림까지(초)", "카드에 답이 없으면 이 시간 뒤에 한 번 알려요(화면 소리·제목 표시·브라우저 알림, 텔레그램이 연결돼 있으면 짧은 글). 0이면 끔."],
    "approvals.remind_after_min": ["승인 카드 재알림 간격(분)", "원격 채널의 승인 카드가 이만큼 기다리면 같은 채널로 다시 알립니다(카드당 최대 2회, 0이면 끔)."],
    "approvals.warn_wait_min": ["승인 대기 사전 안내(분)", "한 작업의 승인 대기 합계가 이만큼이면 미리 알립니다(0이면 끔)."],
    "approvals.plan_grant_enabled": ["계획 단위 승인 카드", "작업 시작 때 이 컴퓨터에서 명령군을 한 번 승인해 작업 끝까지 묻지 않고 실행합니다(메모리 전용)."],
    "approvals.plan_grant_max_minutes": ["계획 단위 허용 유지 시간(분)", "계획 단위 허용이 유지되는 최대 시간(분)입니다."],
    "approvals.plan_grant_max_runs": ["계획 단위 허용 실행 횟수", "계획 단위 허용으로 실행할 수 있는 최대 명령 횟수입니다."],
    "approvals.max_total_wait_min": ["승인 대기 시간 합계 한도", "한 작업의 승인 대기 합계가 이를 넘으면 다음 승인 요청을 거절해요."],
    "approvals.card_ttl_min": ["승인 카드 유효 시간", "이 시간이 지나면 카드가 만료됩니다."],
    "memory.enabled": ["기억 사용", "기억 기능을 켜거나 끕니다."],
    "prohibit.enabled": ["금지 사항 확인", "\"건드리지 마\"처럼 말한 대상은 바꾸기 직전에 확인해 막아요. 바꾸면 바로 적용돼요."],
    "intent.enabled": ["이해 기록", "요청을 어떻게 이해했는지 적어 항목과 유형을 보여 줘요. 바꾸면 새 대화부터 적용돼요."],
    "ask_rules.enabled": ["질문 규칙", "결과가 크게 달라지고 되돌리기 어려울 때만 묻게 해요. 바꾸면 새 대화부터 적용돼요."],
    "type_check.enabled": ["유형 어긋남 기록", "유형과 실제 한 일이 다르면 숫자로만 남겨요. 알림은 없어요. 바꾸면 바로 적용돼요."],
    "read_write_check.enabled": ["읽기 일의 수정 확인", "원인 찾기 같은 일에서 파일을 바꾸려 하면 한 번 더 확인하게 해요. 바꾸면 바로 적용돼요."],
    "signals.enabled": ["신호와 전환", "일이 막히거나 길어지면 한 번에 하나씩 방향을 알려 줘요. 바꾸면 바로 적용돼요."],
    "methods.enabled": ["방법표", "유형별로 일하는 순서를 모델에게 알려 줘요. 바꾸면 새 대화부터 적용돼요."],
    "gear.enabled": ["[더 깊게]", "답 아래 단추나 \"깊게\", \"기어 2\", \"기어 3\"이라는 말로 더 깊게 봐요. 바꾸면 새 대화부터 적용돼요."],
    "gear3.max_minutes": ["기어 3 시간 상한(분)", "기어 3 한 번이 쓸 수 있는 시간이에요. 바꾸면 바로 적용돼요. 이미 돌고 있는 작업은 시작할 때의 값을 따라요."],
    "gear3.max_usd": ["기어 3 비용 상한($)", "기어 3 한 번이 쓸 수 있는 비용이에요. 하루 예산은 그대로예요. 바꾸면 바로 적용돼요."],
    "verify.enabled": ["확인과 평가", "답 아래에 유형·확인 상태·평가 한 줄을 보이고 유형별 현황을 집계해요. 바꾸면 바로 적용돼요."],
    "knowhow_link.enabled": ["노하우 연결", "요청에 맞는 노하우를 두 개까지만 붙이고, 기억 화면에 후보함을 열어요. 저장은 내가 승인해야만 돼요. 바꾸면 새 대화부터 적용돼요. 끄면 기존과 같아요."],
    "compare.enabled": ["방법 비교", "담아 둔 시험 문제로 방법을 바꾸기 전과 뒤를 견줘요. 개선 화면의 [비교 실행]을 누를 때만 돈이 들어요. 바꾸면 바로 적용돼요(고친 방법표 줄은 새 대화부터). 끄면 기존과 같아요."],
    "compare.run_limit_usd": ["비교 한 번 상한($)", "비교 한 번이 쓸 수 있는 비용이에요. 넘기 전에 멈춰요."],
    "compare.month_limit_usd": ["비교 월 상한($)", "이번 달 비교에 쓸 수 있는 비용이에요. 하루 예산도 함께 지켜요."],
    "multi_item.enabled": ["여러 항목·파일 이동·예약 보조", "여러 일을 시키면 승인이 필요한 것은 뒤로 미루고, 멈추면 이어서 해요. 파일 이동 도구와 핵심 파일 알림도 켜요. 끄면 기존과 같아요. 바꾸면 새 대화부터 적용돼요. 예약 이어하기는 바로 적용돼요."],
    "memory.remote_view": ["원격에서 기억 보기", "Telegram에서 기억 목록을 보여 줄지 정합니다."],
    "attachments.enabled": ["파일 첨부", "대화에 파일을 붙일 수 있게 합니다. 받은 파일은 열거나 실행하지 않고 저장만 합니다. 모르는 형식은 안쪽 내용을 검사하지 못합니다. 100MB 5개면 한 메시지에 최대 500MB가 30일 보관됩니다. Telegram은 20MB까지입니다."],
    "channels.web.lan": ["같은 와이파이에서 접속", "다른 기기에서 웹 화면을 열 수 있게 합니다."],
    "channels.web.port": ["웹 화면 포트", "웹 화면이 쓰는 포트 번호입니다."],
    "provider.on_quota_exhausted": ["사용량 소진 시 동작", "사용량이 다 떨어졌을 때 멈출지 끝낼지 정합니다.", { pause: "일시 정지(/재개로 이어 감)", stop: "멈춤" }]
  };
  var UNITS = { _min: "분", _sec: "초", _mb: "MB", _days: "일", _tokens: "토큰", _chars: "자", _usd: "USD", _minutes: "분", _steps: "단계", _failures: "회", _schedules: "개", _queue: "개" };
  var TEXT_KEYS = { "schedule.default_timezone": true, "schedule.digest_time": true };
  var FREQ = ["approvals.mode", "budget.daily_usd", "limits.hard_max_minutes", "limits.interactive_cost_usd", "limits.grace.level_interactive", "memory.save_mode", "ui.theme", "channels.telegram.enabled"];
  var LOCAL_PREFS = { "ui.theme": "theme", "ui.font_size": "font", "ui.enter_to_send": "enter" };
  var settingsData = null, currentGroup = "자주 쓰는 설정", advancedOpen = false;
  var CATEGORIES = [  // 화면의 분류 5개. 안의 묶음 이름(GROUPS)은 그대로다
    ["일반", "자주 쓰는 설정 · 작업 방식 · 화면", ["자주 쓰는 설정", "작업 방식", "화면", "고급"]],
    ["연결과 모델", "Telegram · 웹 · 첨부 · 모델", ["연결", "첨부 파일", "실패와 긴 작업 대응", "모델 재시도"]],
    ["승인과 예산", "승인 방식 · 비용 한도", ["승인과 안전", "예산과 한도"]],
    ["기억과 기록", "기억 · 대화 기록", ["기억", "대화 기록"]],
    ["도구와 예약", "스킬 · 도구 · 예약 작업", ["스킬과 도구", "예약"]]
  ];
  function categoryOf(group) {
    return CATEGORIES.filter(function (c) { return c[2].indexOf(group) >= 0; })[0] || CATEGORIES[0];
  }
  function metaOf(key) { return NAMES[key] || levelName(key) || [fallbackName(key), ""]; }

  function groupOf(key) {
    if (key.indexOf("budget") === 0) return "예산과 한도";  // 하루 비용 한도는 한도 묶음에서 찾는다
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
  var LEVEL_PART = { max_extensions: ["최대 연장 횟수", "한 번 실행에서 한도를 늘릴 수 있는 최대 횟수입니다."], time_x: ["시간 상한 배수", "기본 시간 한도의 몇 배까지 늘릴 수 있는지입니다."], cost_x: ["비용 상한 배수", "기본 비용 한도의 몇 배까지 늘릴 수 있는지입니다."], steps_x: ["단계 수 상한 배수", "기본 단계 수 한도의 몇 배까지 늘릴 수 있는지입니다."] };
  function levelName(key) {
    var m = /^limits\.grace\.levels\.(\d)\.(\w+)$/.exec(key);
    return m && LEVEL_PART[m[2]] ? ["수준 " + m[1] + "(" + GRACE[m[1]] + ") " + LEVEL_PART[m[2]][0], LEVEL_PART[m[2]][1]] : null;
  }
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
    var warning = "";
    if (key === "limits.grace.level_scheduled" && value === 3) warning = "수준 3은 사용자가 없을 때도 한도를 최대 3번, 비용은 최대 3배까지 늘릴 수 있습니다. 예약별·전체 하루 상한은 그대로 넘지 못합니다. 켤까요?";
    if (key === "limits.grace.level_interactive" && value === 3) warning = "\"넉넉\"은 시간·비용 한도를 최대 4번, 4배까지 자동으로 늘릴 수 있습니다. 켤까요?";
    if (key === "safety.remote_restore" && value === true) warning = "Telegram이나 같은 와이파이의 다른 기기에서도 /백업 복원을 할 수 있게 됩니다. 복원은 현재 파일을 옛 원본으로 덮어씁니다. 그때도 확인 카드가 뜨고, 고위험 원격 승인 규칙은 그대로입니다. 켤까요?";
    if (key === "history.allow_lan" && value === true) warning = "기록에는 비밀이 섞일 수 있습니다. 같은 네트워크의 다른 기기에서도 대화 기록을 읽을 수 있게 할까요?";
    function send() {
      var changes = {}; changes[key] = value;
      return connectPost("/api/config", { changes: changes }).then(function (r) {
        var note = $("connect-note"); note.textContent = r.error || r.message || "";
        if (r.confirm) { showConfirmCard(r.confirm); note.textContent = ""; loadSettings(); return r; }  // 보안 성격: 확인해야 적용된다
        if (r.recent && settingsData) settingsData.recent = r.recent;
        if (r.restart) addRestartButton(note);
        if ((r.change_ids || []).length === 1) addUndoButton(note, r.change_ids[0]);
        (r.pending_keys || []).forEach(function (k) { restartPending[k] = true; });
        (r.applied_keys || []).forEach(function (k) { delete restartPending[k]; });
        loadSettings();
        return r;
      });
    }
    if (!warning) return send();
    return ask(warning).then(function (ok) {
      if (!ok) { loadSettings(); return; }
      return send();
    });
  }
  function serverMeta(key) { return ((settingsData || {}).meta || {})[key] || {}; }
  function descOf(key) { return serverMeta(key).desc || ""; }
  function plainText(v) {
    if (typeof v === "boolean") return v ? "켜짐" : "꺼짐";
    if (Array.isArray(v)) return v.length ? v.join(", ") : "(없음)";
    return v === null || v === undefined || v === "" ? "(비어 있음)" : String(v);
  }
  function addUndoButton(note, id) {  // 한도류·일반 항목은 바로 바뀌고 [원래대로]가 있다(시간 제한 없음)
    var b = el("button", "small", "원래대로"); b.type = "button";
    b.onclick = function () {
      connectPost("/api/config/undo", { id: id }).then(function (r) {
        settingsNote(r.error || "원래 값으로 되돌렸어요.");
        if (r.recent && settingsData) settingsData.recent = r.recent;
        loadSettings();
      });
    };
    note.appendChild(document.createTextNode(" ")); note.appendChild(b);
  }
  function showConfirmCard(card) {  // 보안 성격 설정: 바꾸기 전·후 값을 서버가 계산해 보여 주고, 확인해야 적용한다
    var old = $("set-confirm"); if (old) old.remove();
    var box = el("div", "set-confirm"); box.id = "set-confirm";
    box.setAttribute("role", "group"); box.setAttribute("aria-label", "설정 변경 확인");
    box.appendChild(el("div", "set-name", "이 설정을 바꿀까요?"));
    card.items.forEach(function (it) {
      var name = metaOf(it.key)[0] === "기타 설정" ? it.key : metaOf(it.key)[0];
      box.appendChild(el("div", "set-confirm-line", name + ": " + it.before + " → " + it.after));
    });
    if (card.note) box.appendChild(el("div", "hint", card.note));
    var row = el("div", "row"), msg = el("div", "hint");
    var yes = el("button", "primary", "바꾸기"), no = el("button", "", "취소");
    yes.type = no.type = "button";
    function done() { box.remove(); loadSettings(); }
    yes.onclick = function () {
      yes.disabled = no.disabled = true;
      connectPost("/api/config/confirm", { id: card.id }).then(function (r) {
        if (r.error) { msg.textContent = r.error; yes.disabled = no.disabled = false; yes.hidden = true; return; }
        (r.pending_keys || []).forEach(function (k) { restartPending[k] = true; });
        (r.applied_keys || []).forEach(function (k) { delete restartPending[k]; });
        if (r.recent && settingsData) settingsData.recent = r.recent;
        card.items.forEach(function (it) { if (fieldNote[it.key]) fieldNote[it.key] = { text: "저장됨" }; });
        settingsNote(r.message || "바꿨어요."); done();
      });
    };
    no.onclick = function () { card.items.forEach(function (it) { delete fieldNote[it.key]; }); connectPost("/api/config/cancel", { id: card.id }).then(done, done); };
    row.appendChild(yes); row.appendChild(no); box.appendChild(row); box.appendChild(msg);
    var title = $("set-title"); title.parentNode.insertBefore(box, title);
    var at = document.activeElement;
    if (at && /^(INPUT|TEXTAREA|SELECT)$/.test(at.tagName)) box.scrollIntoView({ block: "nearest" }); else yes.focus();
  }
  function appendAdvanced(box, values, valueOf) {  // 첫 화면 8개 밖의 모든 설정(묶음별 접힘). 최근 변경과 [원래대로]도 여기에 있다
    var groups = {}, total = 0;
    Object.keys(values).forEach(function (k) {
      if (ESSENTIAL_KEYS[k] || HIDDEN_KEYS[k] || WORKSTYLE_KEYS.indexOf(k) >= 0) return;  // 화면에서 뺀다고 이미 정한 3개(HIDDEN_KEYS)는 제외
      var g = ((settingsData.meta || {})[k] || {}).kind === "fixed" ? "고정" : groupOf(k); (groups[g] = groups[g] || []).push(k); total++;
    });
    var sec = el("div", "set-adv");
    sec.appendChild(el("p", "hint", "첫 화면에 없는 설정 " + total + "개입니다. 위 검색창에서 이름·설명·설정 키로 찾을 수도 있어요."));
    var recent = (settingsData.recent || []);
    if (recent.length) {
      var rec = el("details", "set-adv-group"); rec.appendChild(el("summary", "", "최근 바꾼 설정(" + recent.length + ")"));
      recent.forEach(function (c) {
        var line = el("div", "row"), m = metaOf(c.key);
        line.appendChild(el("span", "", (m[0] === "기타 설정" ? c.key : m[0]) + ": " + c.before + " → " + c.after + (c.state === "undone" ? " (되돌림)" : "")));
        if (c.undo) {
          var b = el("button", "small", "원래대로"); b.type = "button";
          b.onclick = function () { connectPost("/api/config/undo", { id: c.id }).then(function (r) { settingsNote(r.error || "원래 값으로 되돌렸어요."); loadSettings(); }); };
          line.appendChild(b);
        }
        rec.appendChild(line);
      });
      sec.appendChild(rec);
    }
    GROUPS.slice(1).forEach(function (g) {
      var list = groups[g[0]]; if (!list || g[0] === "고급") return;
      var d = advGroup(g[0], g[0] + " (" + list.length + ")");
      list.forEach(function (k) { d.appendChild(settingRow(k, valueOf(k), "고급")); });
      sec.appendChild(d);
    });
    var rest = groups["고급"] || [];
    if (rest.length) {
      var d2 = advGroup("그 밖", "그 밖(" + rest.length + ")");
      rest.forEach(function (k) { d2.appendChild(settingRow(k, valueOf(k), "고급")); });
      sec.appendChild(d2);
    }
    var fixed = groups["고정"] || [];
    if (fixed.length) {
      var d3 = advGroup("고정", "고정(바꿀 수 없음) (" + fixed.length + ")");
      fixed.forEach(function (k) { d3.appendChild(settingRow(k, valueOf(k), "고급")); });
      sec.appendChild(d3);
    }
    function advGroup(id, label) {
      var d = el("details", "set-adv-group"); d.appendChild(el("summary", "", label));
      var open = appendAdvanced.open || (appendAdvanced.open = {});  // 값을 저장해 다시 그려도 펼친 묶음은 그대로
      d.open = !!open[id]; d.ontoggle = function () { open[id] = d.open; };
      return d;
    }
    box.appendChild(sec);
  }
  // 처음 쓰는 사람에게 보이는 설정은 이것뿐이다. 나머지는 기본값이 정해져 있고, 문제가 생기면 어부바가 알맞게 바꾼다(config.yaml이나 말로도 바꿀 수 있다)
  // 첫 화면의 8개(2F-50 PR-3). 나머지 설정은 "고급 설정"에서 묶음별로 보이고 검색으로도 찾는다. 분류와 설명은 서버(settings_view.py)가 준다
  var ESSENTIAL_KEYS = { "approvals.mode": 1, "budget.daily_usd": 1, "limits.hard_max_minutes": 1, "limits.interactive_cost_usd": 1,
    "limits.grace.level_interactive": 1, "memory.save_mode": 1, "ui.theme": 1, "channels.telegram.enabled": 1 };
  var HIDDEN_KEYS = { "context.working_set_max_tokens": true,  // 컨텍스트 창은 모델 선택 옆에서 [적용]으로만 바꾼다(E2, CSRF 확인)
    "memory.session_retention_days": true,
    "ui.details_always_open": true };  // 웹 답에는 "자세히"가 없어 효과가 없다(사용자 결정: 화면에서 뺀다. 저장된 값은 그대로)  // 옛 키(읽기만, history.retention_days로 옮겨짐). "대화 보관 기간"과 이름이 겹쳐 숨긴다
  var TOOLS_WARNING = "도구는 사용자 계정 권한으로 코드를 실행하며 샌드박스가 없어 파일·네트워크를 실제로 막지 못합니다. " +
    "승인한 도구는 파일을 읽고 쓰고 네트워크로 보낼 수 있습니다. 사용자 도구를 켤까요?";
  // 설정은 화면 전체를 덮으므로, 설정 안에서 한 일의 결과와 오류는 대화창이 아니라 설정 아래 고정 알림 줄에 쓴다
  function settingsNote(text) { $("connect-note").textContent = text || ""; }
  function settingsAct(list, path, data, reload) {  // 처리될 때까지 단추를 막아 두고, 작업 대기열을 거치므로 두 번 다시 읽는다
    Array.prototype.forEach.call(list.querySelectorAll("button"), function (b) { b.disabled = true; });
    settingsNote("처리 중…");
    connectPost(path, data).then(function (x) {
      settingsNote(x.error ? "실패: " + x.error : "요청을 보냈습니다. 목록이 곧 바뀌고, 결과는 대화에도 나옵니다.");
      setTimeout(reload, 800); setTimeout(reload, 2500);
    }, function () { settingsNote("실패: 서버와 연결이 끊겼습니다."); reload(); });
  }
  function appendSkillTools(body) {
    var box = el("div", "set-row"); box.appendChild(el("div", "set-name", "승인된 스킬"));
    box.appendChild(el("div", "hint", "스킬은 사용자가 이 컴퓨터의 검토 카드에서 승인한 것만 쓰입니다. 목록은 새 대화부터 바뀝니다. 켜기는 사용자만 할 수 있습니다."));
    var list = el("div", "skill-list", "불러오는 중…"); box.appendChild(list); body.appendChild(box);
    function act(data) { settingsAct(list, "/api/skills", data, load); }
    function load() {
      api("/api/skills").then(function (r) {
        list.textContent = "";
        if (r.enabled === false) list.appendChild(el("div", "blocked", "스킬 기능이 꺼져 있습니다(skills.enabled)."));
        (r.drafts || []).forEach(function (d) {
          var line = el("div", "row"); line.appendChild(el("span", "", "검토 대기: " + (d.name || "?") + " (" + (d.mode === "edit" ? "수정" : "새로 만들기") + ")"));
          if (d.origin) line.appendChild(window.OhbubaUI.tag(d.origin));  // E5: 출처와 사용할 수 없는 이유(글자로만)
          if (d.unusable) line.appendChild(window.OhbubaUI.tag(d.unusable, "warn"));
          var b = el("button", "small", "검토"); b.onclick = function () { act({ op: "review", id: d.id }); }; line.appendChild(b); list.appendChild(line);
        });
        var rows = r.skills || [];
        if (!rows.length) { list.appendChild(el("div", "", "승인된 스킬이 없습니다. 대화에서 /스킬 만들기 <설명>으로 시작합니다.")); return; }
        if (r.names_only) list.appendChild(el("div", "hint", r.names_only));
        rows.forEach(function (sk) {
          var item = el("div", "skill-row");
          item.appendChild(el("div", "set-name", sk.name + " v" + sk.version + " · " + (sk.mismatch ? "⚠ " : "") + sk.state));
          if (sk.origin || sk.unusable) {  // E5: 출처("직접 만듦"/"가져옴")와 사용할 수 없는 이유. 서버가 지금 상태에서 계산한 글
            var why = el("div", "skill-why");
            if (sk.origin) why.appendChild(window.OhbubaUI.tag(sk.origin));
            if (sk.unusable) why.appendChild(window.OhbubaUI.tag("사용할 수 없음: " + sk.unusable, "warn"));
            item.appendChild(why);
          }
          if (sk.description) item.appendChild(el("div", "hint", sk.description));
          if (sk.summary) item.appendChild(el("div", "hint", "한 줄: " + sk.summary));
          var uses = el("div", "hint", "불러온 횟수 " + sk.use_count + "회" + (sk.last_used ? " · 마지막 " + sk.last_used : "") + " · 승인 " + (sk.approved_at || ""));
          uses.title = "작업이 성공한 횟수가 아니라 모델이 이 스킬을 불러온 횟수입니다"; item.appendChild(uses);
          if (!r.local) { list.appendChild(item); return; }
          var acts = el("div", "row");
          var view = el("button", "small", "보기");
          view.onclick = function () {
            api("/api/skills?op=view&name=" + encodeURIComponent(sk.name)).then(function (v) {
              var pre = item.querySelector("pre") || item.appendChild(el("pre"));
              pre.textContent = Object.keys(v.files || {}).sort().map(function (k) { return "--- " + k + " ---\n" + v.files[k]; }).join("\n\n") || (v.error || "");
            });
          };
          acts.appendChild(view);
          if (sk.mismatch) {
            var rv = el("button", "small", "다시 검토"); rv.onclick = function () { act({ op: "review", name: sk.name }); }; acts.appendChild(rv);
          } else {
            var tg = el("button", "small", sk.enabled ? "끄기" : "켜기"); tg.onclick = function () { act({ op: sk.enabled ? "off" : "on", name: sk.name }); }; acts.appendChild(tg);
          }
          if ((sk.versions || []).length) {
            var rb = el("button", "small", "이전 버전으로 되돌리기");
            rb.onclick = function () {
              window.OhbubaUI.prompt("되돌릴 버전(보관: " + sk.versions.join(", ") + ")", String(sk.versions[sk.versions.length - 1])).then(function (v) {
                if (v) act({ op: "rollback", name: sk.name, version: Number(v) });
              });
            };
            acts.appendChild(rb);
          }
          var del = el("button", "small", "삭제");
          del.onclick = function () { ask("스킬 " + sk.name + "을(를) 지웁니다. 휴지통에 7일 보관한 뒤 영구 삭제합니다. 계속할까요?", "삭제").then(function (ok) { if (ok) act({ op: "delete", name: sk.name }); }); };
          acts.appendChild(del); item.appendChild(acts); list.appendChild(item);
        });
      });
    }
    load();
  }
  function appendUserTools(body) {  // 2-E 도구: 이름·설명·버전·상태·실효 위험·마지막 사용·사용/실패 횟수·승인 시각
    var box = el("div", "set-row"); box.appendChild(el("div", "set-name", "승인된 도구"));
    box.appendChild(el("div", "hint", "도구는 이 컴퓨터의 검토 카드에서 승인한 것만 쓰입니다. " +
      "목록은 새 대화부터 바뀝니다. 샌드박스가 없어 승인한 도구는 사용자 권한으로 실행됩니다."));
    var list = el("div", "skill-list", "불러오는 중…"); box.appendChild(list); body.appendChild(box);
    function act(data) { settingsAct(list, "/api/tools", data, load); }
    function load() {
      api("/api/tools").then(function (r) {
        list.textContent = "";
        if (r.enabled === false) { list.appendChild(el("div", "blocked", "사용자 도구가 꺼져 있습니다. 위의 '사용자 도구' 상자를 켜면 경고를 보여 준 뒤 켭니다.")); }
        (r.drafts || []).forEach(function (d) {
          var line = el("div", "row"); line.appendChild(el("span", "", "검토 대기: " + (d.name || "?") + " (" + (d.mode === "edit" ? "수정" : "새로 만들기") + ")"));
          var b = el("button", "small", "검토"); b.onclick = function () { act({ op: "review", id: d.id }); }; line.appendChild(b); list.appendChild(line);
        });
        var rows = r.tools || [];
        if (!rows.length) { list.appendChild(el("div", "", "승인된 도구가 없습니다. 대화에서 /도구 만들기 <설명>으로 시작합니다.")); return; }
        rows.forEach(function (t) {
          var item = el("div", "skill-row");
          item.appendChild(el("div", "set-name", t.name + " v" + t.version + " · " + (t.mismatch ? "⚠ " : "") + t.state + " · 위험 " + (t.risk || "")));
          if (t.description) item.appendChild(el("div", "hint", t.description));
          var runs = el("div", "hint", "실행 " + t.use_count + "회(그중 실패 " + t.fail_count + "회)" + (t.last_used ? " · 마지막 " + t.last_used : "") + " · 승인 " + (t.approved_at || ""));
          runs.title = "모델이 이 도구를 실행한 횟수입니다(스킬의 '불러온 횟수'와 다름)"; item.appendChild(runs);
          if (!r.local) { list.appendChild(item); return; }
          var acts = el("div", "row");
          var view = el("button", "small", "보기");
          view.onclick = function () {
            api("/api/tools?op=view&name=" + encodeURIComponent(t.name)).then(function (v) {
              var pre = item.querySelector("pre") || item.appendChild(el("pre"));
              pre.textContent = Object.keys(v.files || {}).sort().map(function (k) { return "--- " + k + " ---\n" + v.files[k]; }).join("\n\n") || (v.error || "");
            });
          };
          acts.appendChild(view);
          if (t.mismatch) {
            var rv = el("button", "small", "다시 검토"); rv.onclick = function () { act({ op: "review", name: t.name }); }; acts.appendChild(rv);
          } else {
            var tg = el("button", "small", t.enabled ? "끄기" : "켜기"); tg.onclick = function () { act({ op: t.enabled ? "off" : "on", name: t.name }); }; acts.appendChild(tg);
          }
          if ((t.versions || []).length) {
            var rb = el("button", "small", "되돌리기");
            rb.onclick = function () {
              window.OhbubaUI.prompt("되돌릴 버전(보관: " + t.versions.join(", ") + ")", String(t.versions[t.versions.length - 1])).then(function (v) {
                if (v) act({ op: "rollback", name: t.name, version: Number(v) });
              });
            };
            acts.appendChild(rb);
          }
          var del = el("button", "small", "삭제");
          del.onclick = function () { ask("도구 " + t.name + "을(를) 지웁니다. 휴지통에 보관한 뒤 영구 삭제하고 이 도구의 허용 규칙도 지웁니다. 계속할까요?", "삭제").then(function (ok) { if (ok) act({ op: "delete", name: t.name }); }); };
          acts.appendChild(del); item.appendChild(acts); list.appendChild(item);
        });
      });
    }
    load();
  }
  function appendExternalApps(body) {  // 외부 앱: 그리기와 단추 규칙은 appsview.js
    var box = el("div", "set-row"); box.appendChild(el("div", "set-name", "외부 앱"));
    var list = el("div", "skill-list", "불러오는 중…"); box.appendChild(list); body.appendChild(box);
    var handlers = {
      act: function (data) { settingsAct(list, "/api/apps", data, load); },
      confirm: ask,
      add: function () {  // 입력창에 채우기만 한다(보내야 설치가 시작된다)
        closePanel("panel-settings");
        var at = input.value ? input.value.length + 1 : 0;
        fillFromHome((input.value ? input.value + "\n" : "") + "○○ 외부 앱 설치해 줘");
        input.setSelectionRange(at, at + 2);
      }
    };
    function load() { api("/api/apps").then(function (r) { window.OhbubaApps.render(list, r, handlers); }); }
    load();
  }
  var restartPending = {};  // 저장했지만 실행 중인 서버에 아직 반영되지 않은 항목(서버가 확인해 알려 줌)
  var NOTICE_ROWS = [  // [알림 종류, 이름, 끄기 설정 키]
    ["same_call", "같은 호출 반복", "supervisor.meta.notice.same_call"], ["same_error", "같은 오류 반복", "supervisor.meta.notice.same_error"],
    ["plan_stall", "계획 항목 정체", "supervisor.meta.notice.plan_stall"], ["no_progress", "진척 부진", "supervisor.meta.notice.no_progress"],
    ["compaction", "압축 품질 의심", "supervisor.meta.notice.compaction"], ["evidence", "완료 근거 불일치", "supervisor.meta.notice.evidence"],
    ["checkpoint", "중간 점검", "supervisor.checkpoint.enabled"], ["verify", "답 검증", "supervisor.verify.enabled"]
  ];
  var NOTICE_COLUMNS = ["발동", "반응함", "무반응", "오탐", "실제 문제"];
  function appendNoticeStats(body, values) {  // 알림 집계와 종류별 켜고 끄기(하네스 묶음 3). 스위치는 기존 설정 저장 길을 쓴다
    var box = el("details", "set-row notice-stats"); box.appendChild(el("summary", "set-name", "알림 집계와 끄기"));
    var list = el("div", "hint", "불러오는 중…"); box.appendChild(list);
    NOTICE_ROWS.forEach(function (n) { if (n[2] in values && WORKSTYLE_KEYS.indexOf(n[2]) < 0) box.appendChild(settingRow(n[2], values[n[2]], "승인과 안전")); });
    body.appendChild(box);
    (csrf ? Promise.resolve() : api("/api/connections").then(function (x) { if (x.csrf) csrf = x.csrf; }))
      .then(function () {
        return fetch("/api/notice-stats", { credentials: "same-origin", headers: { "X-OhBuba-CSRF": csrf } }).then(function (r) { return r.json(); });
      })
      .then(function (r) {
        list.textContent = "";
        if (r.error) { list.textContent = r.error; return; }
        var table = el("table", "notice-table"), head = el("tr");
        ["알림"].concat(NOTICE_COLUMNS).forEach(function (c) { head.appendChild(el("th", "", c)); });
        table.appendChild(head);
        NOTICE_ROWS.forEach(function (n) {
          var counts = (r.kinds || {})[n[0]] || {}, tr = el("tr");
          tr.appendChild(el("td", "", n[1]));
          NOTICE_COLUMNS.forEach(function (c) { tr.appendChild(el("td", "", String(counts[c] || 0))); });
          table.appendChild(tr);
        });
        list.appendChild(table);
      }, function () { list.textContent = "알림 집계를 받지 못했습니다."; });
  }
  function appendImprovements(body) {  // 감독관 개선 후보·제안·장부. 그리기는 improveview.js
    var box = el("details", "set-row"); box.appendChild(el("summary", "set-name", "감독관 개선"));
    var list = el("div", "hint", "불러오는 중…"); box.appendChild(list); body.appendChild(box);
    var handlers = {
      act: function (payload) {
        Array.prototype.forEach.call(list.querySelectorAll("button"), function (b) { b.disabled = true; });
        settingsNote("처리 중…");
        connectPost("/api/improvements", payload).then(function (x) { settingsNote(x.error ? "실패: " + x.error : x.message || ""); load(); });
      }
    };
    function load() {
      (csrf ? Promise.resolve() : api("/api/connections").then(function (x) { if (x.csrf) csrf = x.csrf; }))
        .then(function () {
          return fetch("/api/improvements", { credentials: "same-origin", headers: { "X-OhBuba-CSRF": csrf } }).then(function (r) { return r.json(); });
        })
        .then(function (r) { window.OhbubaImprove.render(list, r, handlers); },
          function () { list.textContent = "개선 목록을 받지 못했습니다."; });
    }
    load();
  }
  function appendCompare(body) {  // 방법 비교(시험 문제, 방법표 한 줄, [비교 실행]). 그리기는 compareview.js
    var box = el("details", "set-row"); box.appendChild(el("summary", "set-name", "방법 비교"));
    var list = el("div", "hint", "불러오는 중…"); box.appendChild(list); body.appendChild(box);
    var timer = null;
    var handlers = {
      ask: function (payload, done) {
        connectPost("/api/compare", payload).then(function (x) { if (x.error) settingsNote("실패: " + x.error); else done(x); });
      },
      act: function (payload) {
        Array.prototype.forEach.call(list.querySelectorAll("button"), function (b) { b.disabled = true; });
        settingsNote("처리 중…");
        connectPost("/api/compare", payload).then(function (x) { settingsNote(x.error ? "실패: " + x.error : x.message || ""); load(x.error ? payload : null); });
      }
    };
    function load(failed) {
      if (failed && (failed.op === "add" || failed.op === "edit")) {  // 적던 것은 지우지 않는다
        Array.prototype.forEach.call(list.querySelectorAll("button"), function (b) { b.disabled = false; });
        return;
      }
      clearTimeout(timer);
      (csrf ? Promise.resolve() : api("/api/connections").then(function (x) { if (x.csrf) csrf = x.csrf; }))
        .then(function () {
          return fetch("/api/compare", { credentials: "same-origin", headers: { "X-OhBuba-CSRF": csrf } }).then(function (r) { return r.json(); });
        })
        .then(function (r) {
          window.OhbubaCompare.render(list, r, handlers);
          if (r.running) timer = setTimeout(function again() {
            if (!list.isConnected) return;
            if (list.contains(document.activeElement) && document.activeElement.tagName !== "BUTTON") { timer = setTimeout(again, 5000); return; }
            load(null);
          }, 5000);
        }, function () { list.textContent = "방법 비교를 받지 못했습니다."; });
    }
    load(null);
  }
  function appendApprovalTools(body) {
    var box = el("div", "set-row"); box.appendChild(el("div", "set-name", "허용 규칙"));
    var list = el("div", "hint", "불러오는 중…"); box.appendChild(list); body.appendChild(box);
    function load() {
      api("/api/approvals/rules").then(function (r) {
        list.textContent = "";
        (r.warnings || []).forEach(function (w) { list.appendChild(el("div", "blocked", w)); });
        var rules = r.rules || [];
        if (!rules.length) { list.appendChild(el("div", "", "허용 규칙이 없습니다. 카드의 규칙 버튼으로 만듭니다.")); return; }
        rules.forEach(function (ru) {
          var line = el("div", "row"); line.appendChild(el("span", "", ru.text));
          var del = el("button", "small", "삭제"); del.onclick = function () { connectPost("/api/approvals/rules", { op: "delete", id: ru.id }).then(load); };
          line.appendChild(del); list.appendChild(line);
        });
        var clear = el("button", "small", "규칙 " + rules.length + "개 모두 지우기");
        clear.onclick = function () {
          ask("허용 규칙 " + rules.length + "개를 모두 지웁니다. 지운 뒤에는 같은 요청에 다시 카드가 뜹니다. 계속할까요?", "모두 지우기").then(function (ok) {
            if (ok) connectPost("/api/approvals/rules", { op: "clear", count: rules.length }).then(function (x) { if (x.error) settingsNote("실패: " + x.error); load(); });
          });
        };
        list.appendChild(clear);
      });
    }
    load();
    var logBox = el("details", "set-row"); logBox.appendChild(el("summary", "set-name", "승인 기록(최근 20건)"));
    var logList = el("div", "hint", "불러오는 중…"); logBox.appendChild(logList); body.appendChild(logBox);
    api("/api/approvals/log").then(function (r) {
      logList.textContent = "";
      var rows = r.rows || [];
      if (!rows.length) { logList.textContent = "기록이 없습니다."; return; }
      rows.forEach(function (x) {
        logList.appendChild(el("div", "", (x.ts ? new Date(x.ts * 1000).toLocaleString() : "") + " · " + x.tool + " · " + x.target + " · " + x.tier + " · " + x.source + " · " + x.result + (x.rule ? " · 규칙 #" + x.rule : "")));
      });
    });
  }
  // 뜻이 큰 선택은 선택 카드로 보인다. 저장은 목록 상자와 같은 saveChange 한 길이다
  var OPTION_KEYS = { "approvals.mode": 1, "memory.save_mode": 1, "limits.grace.level_interactive": 1, "limits.grace.level_scheduled": 1 };
  function optionList(key, value, meta, labelId) {
    var box = el("div", "set-options"); box.setAttribute("role", "radiogroup"); box.setAttribute("aria-labelledby", labelId);
    var choices = Object.keys(meta[2]);
    if (value !== null && value !== undefined && choices.indexOf(String(value)) < 0) choices.push(String(value));
    choices.forEach(function (v) {
      var on = String(value) === v;
      box.appendChild(window.OhbubaUI.optionCard({ title: meta[2][v] || v, selected: on, badge: on ? "사용 중" : "",
        onPick: function () { if (!on) saveChange(key, typeof value === "number" ? Number(v) : v); } }));
    });
    return box;
  }
  function onOffChip(on) {
    var chip = el("span", "tv-pill " + (on ? "tv-st-on" : "tv-st-off"));
    chip.appendChild(el("span", "tv-dot")); chip.appendChild(el("span", "", on ? "켜짐" : "꺼짐"));
    return chip;
  }
  // 숫자·글자 칸: 칸을 벗어나거나 Enter를 누르면 저장한다. 한글 조합 중 Enter(isComposing, 229)는 저장하지 않는다
  var rendering = false, fieldNote = {};  // 다시 그리는 중의 blur는 저장이 아니다. fieldNote: 칸마다 보이는 한 줄
  function bindCommit(ctl, commit) {
    ctl.dataset.orig = ctl.value;
    function run() {
      var original = ctl.dataset.orig;
      if (rendering || ctl.value.trim() === original) return;
      var text = ctl.value.trim(); ctl.dataset.orig = text;
      commit(text, original);
    }
    ctl.addEventListener("blur", run);
    ctl.addEventListener("keydown", function (e) {
      if (e.key !== "Enter" || e.isComposing || e.keyCode === 229) return;
      e.preventDefault(); run();
    });
  }
  function saveField(key, numeric, text, original) {
    function refuse(reason) {
      fieldNote[key] = { text: "저장하지 않았어요. " + reason + " 원래 값: " + (original === "" ? "(비어 있음)" : original), bad: true };
      renderSettings();
    }
    if (numeric && (text === "" || !isFinite(Number(text)))) return refuse("숫자를 넣어 주세요.");
    delete fieldNote[key];
    var sent = saveChange(key, numeric ? Number(text) : text);
    if (!sent) return;
    return sent.then(function (r) {
      if (!r) return;  // 확인 창에서 취소
      if (r.error) return refuse(r.error);
      fieldNote[key] = { text: r.confirm ? "확인 카드에서 [바꾸기]를 눌러야 저장돼요." : "저장됨" };
      renderSettings();
    });
  }
  function settingRow(key, value, group) {
    var meta = metaOf(key);
    var row = el("div", "set-row field");
    var name = el("div", "set-name", meta[0] === "기타 설정" ? key : meta[0]);
    name.id = "set-name-" + key.replace(/[^A-Za-z0-9_-]/g, "-");
    row.appendChild(name);
    var sm = serverMeta(key), kind = sm.kind || "security";
    if (meta[1]) row.appendChild(el("div", "hint", meta[1]));
    else if (sm.desc) row.appendChild(el("div", "hint", sm.desc));  // 화면 이름이 없는 설정은 코드의 한 줄 설명을 보인다
    if (sm.meaning) row.appendChild(el("div", "set-meaning", sm.meaning));
    if (WORKSTYLE_KEYS.indexOf(key) >= 0 && sm.default !== undefined) row.appendChild(el("div", "hint", "기본값: " + plainText(sm.default)));
    var tags = el("div", "set-tags");
    if (kind === "fixed") tags.appendChild(window.OhbubaUI.tag("고정(바꿀 수 없음)", "off"));
    if (kind === "security") tags.appendChild(window.OhbubaUI.tag("보안 설정: 바꿀 때 한 번 더 확인해요", "warn"));
    if (sm.default !== undefined && JSON.stringify(value) !== JSON.stringify(sm.default) && kind !== "fixed") {
      tags.appendChild(window.OhbubaUI.tag("기본값과 달라요", "warn"));
      var reset = el("button", "small", "기본값으로"); reset.type = "button";
      reset.setAttribute("aria-label", meta[0] + " 기본값으로 되돌리기");
      reset.onclick = function () { saveChange(key, sm.default); };
      tags.appendChild(reset);
    }
    if (tags.children.length) row.appendChild(tags);
    var ctl;
    if (kind === "fixed") {
      row.appendChild(el("div", "", plainText(value)));
    } else if (typeof value === "boolean") {
      ctl = el("input", "switch"); ctl.type = "checkbox"; ctl.checked = value; ctl.setAttribute("role", "switch");
      ctl.onchange = function () {
        var warning = !ctl.checked ? "" : key === "skills.tools_enabled" ? TOOLS_WARNING
          : key === "approvals.rules.global_rules" ? "모든 폴더에서 같은 요청을 묻지 않게 됩니다. 켤까요?" : "";  // 경고만 하고 막지는 않는다
        if (!warning) return saveChange(key, ctl.checked);
        ask(warning, "켜기").then(function (ok) { if (ok) saveChange(key, true); else ctl.checked = false; });
      };
      var lab = el("label", "row set-ctl"); lab.appendChild(ctl); lab.appendChild(onOffChip(value)); row.appendChild(lab);
      row.className += " short";
    } else if (meta[2] && OPTION_KEYS[key]) {
      row.appendChild(optionList(key, value, meta, name.id));
    } else if (meta[2]) {
      ctl = el("select");
      Object.keys(meta[2]).forEach(function (v) { var o = el("option", "", meta[2][v]); o.value = v; ctl.appendChild(o); });
      if (value !== null && value !== undefined && !(String(value) in meta[2])) { var cur = el("option", "", String(value)); cur.value = String(value); ctl.appendChild(cur); }
      ctl.value = String(value);
      ctl.onchange = function () { saveChange(key, typeof value === "number" ? Number(ctl.value) : ctl.value); };
      row.appendChild(ctl);
    } else if (typeof value === "number" || TEXT_KEYS[key]) {
      var numeric = typeof value === "number";
      ctl = el("input"); ctl.type = numeric ? "number" : "text";
      ctl.value = value === null || value === undefined ? "" : String(value);
      var wrap = el("div", "row set-ctl"); wrap.appendChild(ctl); if (unitOf(key)) wrap.appendChild(el("span", "hint", unitOf(key))); row.appendChild(wrap);
      bindCommit(ctl, function (text, original) { return saveField(key, numeric, text, original); });
      if (numeric) row.className += " short";
      var st = fieldNote[key];
      if (st && !(restartPending[key] && !st.bad)) { var line = el("div", "set-status" + (st.bad ? " bad" : ""), st.text); line.setAttribute("role", st.bad ? "alert" : "status"); row.appendChild(line); }
    } else {
      row.appendChild(el("div", "", Array.isArray(value) ? value.join(", ") : String(value)));
    }
    if (ctl) ctl.setAttribute("aria-labelledby", name.id);  // 화면 읽기 프로그램이 "켜짐/꺼짐" 대신 설정 이름을 읽는다
    if (restartPending[key]) {  // 재시작이 필요한 항목은 그 옆에 사실과 [지금 재시작]을 둔다
      var rh = el("div", "hint restart-hint", "저장됨, 재시작 후 적용. 재시작이 필요합니다.");
      addRestartButton(rh); row.appendChild(rh);
    }
    if (group === "고급") row.appendChild(el("div", "key-name", key));
    row.dataset.key = key;
    return row;
  }
  function renderSettings() {
    var at = document.activeElement, keep = null;
    if (at && $("set-body").contains(at) && at.tagName === "INPUT" && (at.type === "number" || at.type === "text")) {
      var owner = at.closest("[data-key]");
      if (owner) keep = { key: owner.dataset.key, value: at.value, orig: at.dataset.orig };
    }
    rendering = true;
    try { drawSettings(); } finally { rendering = false; }
    if (!keep) return;
    var next = $("set-body").querySelector('[data-key="' + keep.key + '"] input');
    if (!next) return;
    if (keep.value !== keep.orig) next.value = keep.value;  // 아직 저장하지 않은 글은 그대로
    next.focus({ preventScroll: true });
  }
  function drawSettings() {
    var cat = categoryOf(currentGroup), query = $("set-q").value.trim();
    var nav = $("set-nav"); nav.textContent = "";
    CATEGORIES.forEach(function (c) {
      var on = !query && c === cat;
      var b = el("button", "set-tab" + (on ? " on" : "")); b.type = "button";
      b.appendChild(el("strong", "", c[0])); b.appendChild(el("span", "", c[1]));
      if (on) b.setAttribute("aria-current", "page");
      b.onclick = function () { $("set-q").value = ""; $("set-q-clear").hidden = true; currentGroup = c[2][0]; renderSettings(); $("set-main").scrollTop = 0; };
      nav.appendChild(b);
    });
    var body = $("set-body");
    ["tg-block", "web-block", "adv-block"].forEach(function (id) { $(id).hidden = true; body.parentNode.appendChild($(id)); });
    body.textContent = "";
    $("set-title").textContent = query ? "검색 결과" : cat[0];
    $("attach-info").hidden = $("btn-new").hidden = !!query || cat !== CATEGORIES[0];
    $("set-intro").hidden = !!query || cat !== CATEGORIES[0];  // 안내 문단은 첫 분류에서만 보인다(분류마다 같은 글이 반복되지 않게)
    if (!settingsData) return;
    var values = settingsData.values || {};
    var keys = Object.keys(values).filter(function (k) { return ESSENTIAL_KEYS[k] && !HIDDEN_KEYS[k] && k !== "channels.telegram.enabled"; });
    function valueOf(k) { return LOCAL_PREFS[k] ? prefs[LOCAL_PREFS[k]] : values[k]; }
    if (query) {  // 검색은 이름·설명·설정 키로 모든 설정(기본 8개 + 고급 전체)을 찾는다(연결 화면과 목록은 분류에서 연다)
      var found = Object.keys(values).filter(function (k) { return k !== "channels.telegram.enabled" && !HIDDEN_KEYS[k]; })
        .filter(function (k) { var m = metaOf(k); return window.OhbubaUI.matches(query, [m[0], m[1], descOf(k), k]); });
      var q = query.toLowerCase();  // 이름에 검색어가 있는 항목을 먼저, 그중 이름이 짧은(= 핵심에 가까운) 것을 앞에 둔다
      function rank(k) { var n = metaOf(k)[0].toLowerCase(); return n.indexOf(q) < 0 ? 100000 : (n.indexOf(q) === 0 ? 0 : 1000) + n.length; }
      found = found.map(function (k, i) { return [k, i]; })
        .sort(function (a, b) { return rank(a[0]) - rank(b[0]) || a[1] - b[1]; }).map(function (p) { return p[0]; });
      var hits = settingSection(body, "");
      found.forEach(function (k) { hits.appendChild(settingRow(k, valueOf(k), groupOf(k))); });
      if (!found.length) hits.appendChild(el("p", "hint", "찾는 설정이 없습니다."));
      return;
    }
    var seen = {};  // 자주 쓰는 설정과 다른 묶음에 겹치는 항목은 한 번만
    cat[2].forEach(function (group) {
      var box = settingSection(body, group);
      var shown = group === "자주 쓰는 설정" ? FREQ.filter(function (k) { return k in values && k !== "channels.telegram.enabled"; }) : [];
      if (group === "자주 쓰는 설정") { appendHomeCards(box); appendFolders(box); }
      if (group === "작업 방식") shown = WORKSTYLE_KEYS.filter(function (k) { return k in values; });
      shown.forEach(function (k) {
        if (seen[k] || HIDDEN_KEYS[k] || k === "channels.telegram.enabled") return;
        seen[k] = true; box.appendChild(settingRow(k, valueOf(k), group));
      });
      if (group === "예산과 한도") { appendUsage(box); appendLimitLog(box); }
      if (group === "승인과 안전") { appendApprovalTools(box); if (settingsData.local !== false) { appendNoticeStats(box, values); appendImprovements(box); appendCompare(box); } }
      if (group === "스킬과 도구") { appendSkillTools(box); appendUserTools(box); appendExternalApps(box); }
      if (group === "대화 기록" && window.OhbubaHistory) window.OhbubaHistory.appendSettingsTools(box);
      if (group === "연결") {
        appendProviders(box);
        box.parentNode.appendChild($("tg-block")); $("tg-block").hidden = false;
        box.parentNode.appendChild($("web-block")); $("web-block").hidden = false;
        loadConnections();
      }
      if (!box.children.length && box.parentNode.children.length <= 2 && group !== "고급") { box.parentNode.remove(); return; }  // 덧붙일 것까지 넣은 뒤에 본다. 보일 것이 없는 묶음은 제목도 없앤다
      if (group === "고급") {
        appendAdvanced(box, values, valueOf);
        appendRunInfo(box);
        box.parentNode.appendChild($("adv-block")); $("adv-block").hidden = false;
        box.appendChild(el("div", "key-name", "설정 파일 버전: " + values.config_version));
        refreshStatus();
      }
    });
  }
  function settingSection(body, group) {  // 묶음 하나. 고급은 접어 둔다. 돌려주는 것은 항목을 담는 카드
    var sec;
    if (group === "고급") {
      sec = el("details", "set-section"); sec.open = advancedOpen; sec.ontoggle = function () { advancedOpen = sec.open; };
      sec.appendChild(el("summary", "", "고급 설정"));
    } else {
      sec = el("section", "set-section"); if (group) sec.appendChild(el("h4", "", group));
    }
    var card = el("div", "set-card"); sec.appendChild(card); body.appendChild(sec);
    return card;
  }
  function appendHomeCards(box) {
    var tg = settingsData.telegram || {};
    var card = el("div", "set-row");
    card.appendChild(el("div", "set-name", "Telegram 연결"));
    card.appendChild(el("div", "tg-state s-" + String(tg.label || "off").toLowerCase(), tgText(tg.label || "Off") + " · " + (tg.reason || "")));
    var go = el("button", tg.label === "On" ? "" : "primary", tg.label === "On" ? "연결 관리" : "연결하기");
    go.onclick = function () { currentGroup = "연결"; renderSettings(); $("set-main").scrollTop = 0; };
    card.appendChild(go); box.appendChild(card);
    var again = el("button", "", "처음 실행 안내 다시 보기"); again.type = "button";  // E1: 첫 실행 안내를 언제든 다시 연다
    again.onclick = function () { $("panel-settings").hidden = true; guideStep = 1; loadGuide(true); };
    box.appendChild(again);
  }
  function appendFolders(box) {  // 접근 폴더: 작업 폴더 밖에서 읽고(켜면 쓰고) 할 수 있는 폴더. 이 컴퓨터에서만 바꾼다
    var row = el("div", "set-row"); box.appendChild(row);
    row.appendChild(el("div", "set-name", "접근 폴더"));
    row.appendChild(el("div", "hint", "작업 폴더 밖에서도 어부바가 열 수 있는 폴더입니다. 기본은 읽기만입니다."));
    if (settingsData.local === false) { row.appendChild(el("div", "hint", "이 컴퓨터에서 변경하세요.")); return; }
    var list = el("div", "hint", "불러오는 중…"); row.appendChild(list);
    var add = el("div", "row"), input = el("input"), ok = el("button", "primary", "추가"), error = el("p", "error-text");
    input.type = "text"; input.placeholder = "~/Documents/자료"; input.setAttribute("aria-label", "추가할 폴더의 전체 경로");
    input.autocomplete = "off"; input.spellcheck = false; ok.type = "button"; error.setAttribute("role", "alert");
    add.appendChild(input); add.appendChild(ok); row.appendChild(add); row.appendChild(error);
    var warn = el("div", "hint"); row.appendChild(warn);
    function show(r) {
      error.textContent = r.error || "";
      if (r.error) return;
      list.textContent = ""; warn.textContent = (r.folders || []).length ? r.warning : "";
      if (!(r.folders || []).length) list.textContent = "추가한 폴더가 없습니다.";
      (r.folders || []).forEach(function (f) {
        var line = el("div", "row"); line.appendChild(el("span", "mono", f.shown));
        var label = el("label", "set-switch"), box2 = el("input"); box2.type = "checkbox"; box2.checked = f.write;
        label.appendChild(box2); label.appendChild(document.createTextNode(" 쓰기 허용"));
        box2.onchange = function () {
          function apply(write) { send({ op: "write", path: f.path, write: write }, function () { box2.checked = !write; }); }
          if (!box2.checked) return apply(false);
          ask(f.shown + " 폴더의 파일을 어부바가 고치고 지울 수 있게 됩니다. 계속할까요?").then(function (ok) { if (ok) apply(true); else box2.checked = false; });
        };
        var del = el("button", "small", "빼기"); del.type = "button";
        del.onclick = function () { send({ op: "remove", path: f.path }); };
        line.appendChild(label); line.appendChild(del); list.appendChild(line);
        if (f.missing) list.appendChild(el("div", "blocked", "지금은 없는 폴더입니다."));
        if (f.secrets.length) list.appendChild(el("div", "blocked", "비밀값으로 보이는 파일이 있습니다(읽을 때 승인 카드로 묻습니다): " + f.secrets.join(", ")));
      });
    }
    function send(body, undo) {
      connectPost("/api/folders", body).then(function (r) { show(r); if (r.error) { if (undo) undo(); } else if (body.op === "add") input.value = ""; },
        function () { error.textContent = "저장하지 못했습니다."; if (undo) undo(); });
    }
    ok.onclick = function () { if (input.value.trim()) send({ op: "add", path: input.value.trim() }); };
    input.onkeydown = function (e) { if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) ok.onclick(); };
    (csrf ? Promise.resolve() : api("/api/connections").then(function (x) { if (x.csrf) csrf = x.csrf; }))
      .then(function () { return fetch("/api/folders", { credentials: "same-origin", headers: { "X-OhBuba-CSRF": csrf } }); })
      .then(function (r) { return r.json(); }).then(show, function () { list.textContent = "목록을 받지 못했습니다."; });
  }
  function appendUsage(box) {  // 오늘 환산 비용(읽기 전용)
    var row = el("div", "set-row field"); row.appendChild(el("div", "set-name", "오늘 사용")); row.appendChild(el("div", "hint", "환산 비용 기준입니다."));
    var value = el("div", "usage", "불러오는 중…"); row.appendChild(value); box.appendChild(row);
    api("/api/state").then(function (st) {
      value.textContent = "";
      if (st.spend_usd == null) { value.textContent = "상한 미적용"; return; }
      var bar = el("progress"); bar.max = st.daily_cap_usd; bar.value = st.spend_usd; bar.setAttribute("aria-label", "오늘 사용량"); value.appendChild(bar);
      value.appendChild(el("span", "", "$" + st.spend_usd.toFixed(2) + " / $" + st.daily_cap_usd.toFixed(2) + (st.uncounted_note ? " · " + st.uncounted_note : "")));
    });
  }
  function appendRunInfo(body) {  // E4: 읽기 전용 실행 정보 카드(값을 바꾸는 단추가 없다). 글은 모두 textContent로 넣는다
    var card = el("div", "set-row run-info");
    card.appendChild(window.OhbubaUI.pageHead({ title: "실행 정보", hint: "읽기 전용입니다. 바꾸려면 아래 설정이나 터미널을 쓰세요." }));
    var list = el("div", "run-info-list hint", "불러오는 중…"); card.appendChild(list); body.appendChild(card);
    (csrf ? Promise.resolve() : api("/api/connections").then(function (x) { if (x.csrf) csrf = x.csrf; }))
      .then(function () {
        return fetch("/api/runinfo", { credentials: "same-origin", headers: { "X-OhBuba-CSRF": csrf } })
          .then(function (r) { return r.json(); });
      })
      .then(function (r) {
        list.textContent = "";
        if (r.error) { list.appendChild(el("div", "warn", r.error)); return; }
        [["버전", r.version], ["시작 시각", r.started_at ? new Date(r.started_at * 1000).toLocaleString() : ""],
         ["포트", String(r.port || "")], ["작업 폴더", r.workdir || ""]].forEach(function (p) {
          var line = el("div", "run-info-line"); line.appendChild(el("span", "set-name", p[0])); line.appendChild(el("span", "", String(p[1] || "")));
          list.appendChild(line);
        });
        var feats = el("div", "run-features");
        (r.features || []).forEach(function (f) { feats.appendChild(window.OhbubaUI.tag(f.label + " " + (f.on ? "켜짐" : "꺼짐"), f.on ? "on" : "off")); });
        list.appendChild(feats);
      }, function () { list.textContent = "실행 정보를 받지 못했습니다."; });
  }
  function appendLimitLog(body) {
    var box = el("details", "set-row"); box.appendChild(el("summary", "set-name", "한도 재검토 기록"));
    var list = el("div", "hint", "불러오는 중…"); box.appendChild(list); body.appendChild(box);
    api("/api/limit-reviews").then(function (r) {
      list.textContent = "";
      var items = r.items || [];
      if (!items.length) { list.textContent = "아직 재검토한 적이 없습니다."; return; }
      items.forEach(function (it) {
        var d = it.decision || {};
        var label = it.result === "extended" ? "연장" : "중단";
        list.appendChild(el("div", "", (it.ts ? new Date(it.ts * 1000).toLocaleString() : "") + " · " + ({ time: "시간", cost: "비용", steps: "단계" }[it.kind] || it.kind || "") + " · " + label + (it.reason || d.reason ? " · " + (it.reason || d.reason) : "")));
      });
    });
  }
  function loadSettings() {
    api("/api/config").then(function (r) {
      if (r.error) return;
      settingsData = r;
      $("approval-level").querySelector('option[value="auto"]').disabled = r.local === false;
      $("approval-level").title = r.local === false ? "자동 모드는 이 컴퓨터의 화면에서만 고를 수 있습니다" : "";
      if (r.mode) levelNow = r.mode === "auto" ? "auto" : r.mode;
      showAuto(r.mode === "auto");
      $("scope-preset").parentNode.hidden = (r.values || {})["approvals.scope_presets"] === false;
      showScopeBadge(r.preset || "");
      $("scope-preset").value = r.preset || ""; $("scope-test").hidden = r.preset !== "edit_test"; if (r.test_command) $("scope-test").value = r.test_command;
      if (r.mode && r.mode !== "auto") $("approval-level").value = r.mode;
      describeLevel();
      renderSettings();
    });
    api("/api/connections").then(function (r) { if (settingsData) { settingsData.telegram = r.telegram; renderSettings(); } showTelegram(r.telegram); });
  }
  function showTelegram(tg) {
    if (!tg) return;
    $("tg-state").textContent = tgText(tg.label) + " · " + tg.reason;
    $("tg-state").className = "tg-state s-" + String(tg.label).toLowerCase();
    $("tg-next").textContent = tg.next ? "다음에 할 일: " + tg.next : "";
    Array.prototype.forEach.call($("tg-steps").children, function (li) {
      li.className = Number(li.dataset.step) === tg.step ? "now" : (Number(li.dataset.step) < tg.step ? "done" : "");
    });
    $("tg-token-row").hidden = !!tg.has_token && !retoken;
    $("tg-pair").hidden = !(tg.has_token && !tg.users && !tg.locked);
    $("tg-unlock").hidden = !tg.locked;
    $("tg-lock").hidden = !tg.has_token || !!tg.locked;
    $("tg-answer-open").hidden = !(tg.locked && tg.questions && tg.tries_left);
    $("tg-questions-open").hidden = !tg.has_token || !!tg.locked;
    // 지금 상태에 맞는 단추만 보인다. 연결돼 있으면 [다시 연결]은 [더 보기]에 둔다
    var stalled = tg.has_token && !!tg.users && !tg.locked && tg.label !== "On";
    var again = $("tg-reconnect");
    again.hidden = !tg.has_token || !!tg.locked || !tg.users;
    again.className = stalled ? "primary" : "";
    $(stalled ? "tg-main" : "tg-more-row").appendChild(again);
    $("tg-retoken").hidden = !tg.has_token;
    $("tg-disconnect").hidden = !tg.has_token && !tg.users;
    $("tg-more").hidden = !tg.has_token && !tg.users;
  }
  var retoken = false;
  $("tg-retoken").onclick = function () { retoken = true; $("tg-token-row").hidden = false; $("tg-token").focus(); };
  $("tg-reconnect").onclick = function () { connectPost("/api/connect/telegram/reconnect", {}).then(function (r) { showConnectResult(r); loadSettings(); }); };
  $("tg-unlock").onclick = function () { connectPost("/api/connect/telegram/unlock", {}).then(function (r) { showConnectResult(r); loadSettings(); }); };
  $("tg-lock").onclick = function () { connectPost("/api/connect/telegram/lock", {}).then(function (r) { showConnectResult(r); loadSettings(); }); };
  function qaField(form, label, type) {
    var row = el("label", "", label), input = el("input");
    input.type = type; input.autocomplete = "off";
    row.style.display = "block"; row.appendChild(input); form.appendChild(row);
    return input;
  }
  function qaForm(submitText, onSubmit) {
    var form = $("tg-qa");
    form.textContent = ""; form.hidden = false;
    var button = el("button", "primary", submitText);
    button.type = "submit";
    form.onsubmit = function (e) { e.preventDefault(); onSubmit(); };
    return { form: form, button: button };
  }
  $("tg-questions-open").onclick = function () {
    var made = [], qa = qaForm("질문 저장", function () {
      var items = made.map(function (p) { return { q: p[0].value.trim(), a: p[1].value }; }).filter(function (i) { return i.q || i.a; });
      connectPost("/api/connect/telegram/questions", { items: items }).then(function (r) { showConnectResult(r); if (r.ok) { qa.form.hidden = true; loadSettings(); } });
    });
    qa.form.appendChild(el("p", "hint", "1~3개를 정합니다. 빈 칸은 빼고 저장하며, 있던 질문은 바뀝니다. 답은 다시 볼 수 없습니다."));
    for (var i = 1; i <= 3; i++) made.push([qaField(qa.form, "질문 " + i, "text"), qaField(qa.form, "답 " + i, "password")]);
    qa.form.appendChild(qa.button);
  };
  $("tg-answer-open").onclick = function () {
    connectPost("/api/connect/telegram/questions/list", {}).then(function (r) {
      var made = [], qa = qaForm("답하고 풀기", function () {
        connectPost("/api/connect/telegram/answer", { answers: made.map(function (i) { return i.value; }) })
          .then(function (res) { showConnectResult(res); if (res.ok) { qa.form.hidden = true; }
            loadSettings(); });
      });
      (r.questions || []).forEach(function (q) { made.push(qaField(qa.form, q, "password")); });
      qa.form.appendChild(qa.button);
    });
  };


  // ---------------------------------------------------------------- 예약 탭(2B-5)
  var sch = { data: null, csrf: "", editing: null, preview: null };
  var schView = null;
  var SCOPE_NAMES = { read: "읽기", reversible: "되돌릴 수 있는 수정", irreversible: "되돌릴 수 없는 작업", external: "외부 전송", system: "시스템 명령", config: "설정 변경" };
  function schCall(body) {
    body.csrf = sch.csrf;
    return api("/api/schedules", body).then(function (r) {
      $("sch-note").textContent = r.error || r.message || "";
      return r;
    });
  }
  function setScheduleBadge(problems) {  // 문제가 있는 예약 수(연속 실패, 한도 중지). 0이면 숨긴다
    var b = $("sb-sch-badge");
    b.hidden = !problems; b.textContent = problems ? String(problems) : "";
    $("sb-schedule").setAttribute("aria-label", problems ? "예약작업, 문제가 있는 예약 " + problems + "개" : "예약작업");
  }
  function loadSchedules() {
    return api("/api/schedules").then(function (r) {
      if (r.error) { $("sch-note").textContent = r.error; return; }
      sch.data = r; sch.csrf = r.csrf || sch.csrf;
      setScheduleBadge((r.items || []).filter(function (it) { return !it.error && (it.failures > 0 || it.limit_stops > 0); }).length);
      renderSchedules();
    });
  }
  function renderSchedules() {
    var r = sch.data; if (!r) return;
    var st = $("sch-status"); st.textContent = "";
    function warn(text) { st.appendChild(el("p", "hint warn", text)); }
    if (!r.feature_enabled) warn("예약 기능이 꺼져 있어 실행되지 않습니다. 설정 > 도구와 예약 > 예약 작업 사용을 켜세요.");
    else if (!r.service) warn("예약 실행기가 이 서버에서 돌고 있지 않습니다(다시 켜면 시작). 지금 실행도 할 수 없습니다.");
    if (r.paused) warn("모든 예약이 일시 정지되어 있습니다(사용량 소진 등). /재개로 다시 켭니다.");
    if (r.host_note) st.appendChild(el("p", "hint", r.host_note));
    if (r.remote) st.appendChild(el("p", "hint", "다른 기기에서는 목록, 기록(결과 한 줄), 지금 실행, 끄기만 됩니다. 만들기·수정·켜기·삭제는 이 컴퓨터에서 하세요."));
    $("sch-new").hidden = !!r.remote;
    if (!schView) schView = window.OhbubaPanel.create({  // 이미 받아 온 목록을 이름과 일정 설명으로만 거른다(서버 요청 없음)
      box: $("sch-list"), input: $("sch-search"), chipsLabel: "상태", empty: "예약이 없습니다. [새 예약]으로 만들거나 채팅에서 /예약 만들기 <말>.",
      noMatch: "찾는 예약이 없습니다.",
      chips: [["on", "켜짐", "on"], ["off", "꺼짐", "off"], ["warn", "주의", "warn"]],
      groups: [["warn", "확인이 필요한 예약", "coral", "alert"], ["on", "켜진 예약", "teal", "clock"], ["off", "꺼진 예약", "gray", "pause"]]
    });
    schView.set(window.OhbubaPanel.scheduleItems(r, {
      run: function (it) { schCall({ op: "run", id: it.id }).then(loadSchedules); },
      toggle: function (it) { schCall({ op: it.enabled ? "pause" : "resume", id: it.id }).then(loadSchedules); },
      edit: function (it) { schView.close(); openForm(it); },
      history: function (it) { schView.close(); openHistory(it.id); },
      confirmFile: function (it) { schView.close(); confirmFile(it); },
      remove: function (it) {  // 기존 확인 절차 그대로
        ask("예약 '" + it.name + "'을(를) 지울까요? 실행 기록은 남습니다.", "지우기").then(function (ok) { if (ok) schCall({ op: "delete", id: it.id }).then(loadSchedules); });
      }
    }));
  }
  function fillChoices(select, values, current, fmt) {
    select.textContent = "";
    var list = values.slice();
    if (current !== undefined && current !== null && list.indexOf(Number(current)) < 0) list.push(Number(current));
    list.forEach(function (v) { var o = el("option", "", fmt(v)); o.value = String(v); select.appendChild(o); });
    if (current !== undefined && current !== null) select.value = String(Number(current));
  }
  function openForm(it) {
    var r = sch.data; if (!r) return;
    sch.editing = it ? it.id : null; sch.preview = null;
    $("sch-preview").hidden = true; $("sch-history").hidden = true; $("sch-form").hidden = false; formNote("");
    $("sch-form-title").textContent = it ? "예약 수정: " + it.id : "새 예약";
    var d = r.defaults, lim = (it && it.limits) || {};
    $("sf-name").value = it ? it.name : "";
    $("sf-schedule").value = "";
    $("sf-schedule").placeholder = it ? "지금: " + it.schedule_text + " (비워 두면 그대로)" : "예: 평일 09:00 · 매일 21:30 · 매주 월 10:00 · 2시간마다";
    $("sf-prompt").value = it ? (it.prompt || "") : "";
    fillChoices($("sf-minutes"), r.choices.max_minutes, it ? lim.max_minutes : d.max_minutes, function (v) { return v + "분"; });
    fillChoices($("sf-cost"), r.choices.max_cost_usd, it ? lim.max_cost_usd : d.max_cost_usd, function (v) { return "$" + v; });
    var scope = it ? it.scope_choice : "read";
    Array.prototype.forEach.call(document.getElementsByName("sf-scope"), function (x) { x.checked = x.value === scope; });
    var never = (it && it.never) || [];
    $("sf-never").hidden = !never.length;
    $("sf-never-text").textContent = never.length ? "지금 범위에 " + never.map(function (s) { return SCOPE_NAMES[s] || s; }).join(", ") + "이(가) 있습니다. " + r.never_note + ". 빼려면 아래를 켜세요." : "";
    $("sf-drop-never").checked = false;
    $("sf-steps").value = it ? (lim.max_steps || "") : ""; $("sf-steps").placeholder = String(d.max_steps);
    $("sf-notify").value = it ? it.notify : ""; $("sf-memory").value = it ? it.memory : ""; $("sf-approval").value = it ? it.on_approval_needed : "";
    $("sf-tz").value = it ? it.timezone : ""; $("sf-tz").placeholder = d.timezone;
    $("sf-expires").value = it ? (it.expires || "") : "";
    $("sf-name").focus();
  }
  function formFields() {
    var scope = "read";
    Array.prototype.forEach.call(document.getElementsByName("sf-scope"), function (x) { if (x.checked) scope = x.value; });
    return { name: $("sf-name").value, schedule: $("sf-schedule").value, prompt: $("sf-prompt").value,
             max_minutes: $("sf-minutes").value, max_cost_usd: $("sf-cost").value, max_steps: $("sf-steps").value,
             scope: scope, drop_never: $("sf-drop-never").checked, notify: $("sf-notify").value, memory: $("sf-memory").value,
             on_approval_needed: $("sf-approval").value, timezone: $("sf-tz").value, expires: $("sf-expires").value };
  }
  function formNote(text) {  // 양식·미리보기의 오류는 양식 바로 아래에 보인다(목록 위 알림 줄은 화면 밖일 수 있다)
    var n = $("sch-form-note"); n.textContent = text || ""; n.hidden = !text;
    if (text) n.scrollIntoView({ block: "nearest" });
  }
  function showPreview(r, save) {
    if (r.error) { formNote(r.error); return; }
    formNote("");
    sch.preview = { hash: r.hash, id: r.id, save: save, nongit: !!r.needs_nongit_ack };  // 비git 폴더: 저장 버튼이 곧 동의
    $("sp-title").textContent = r.title;
    $("sp-body").textContent = r.card;
    $("sch-preview").hidden = false;
    $("sp-nongit-row").hidden = !r.needs_nongit_ack;
    $("sp-nongit-text").textContent = r.nongit_warning || "";
    $("sp-save").disabled = false;
    $("sch-preview").scrollIntoView({ block: "nearest" });
  }
  $("sf-preview").onclick = function () {
    var body = { op: "preview", fields: formFields() };
    if (sch.editing) body.id = sch.editing;
    schCall(body).then(function (r) { showPreview(r, "save"); });
  };
  $("sch-form").addEventListener("input", function () { sch.preview = null; $("sp-save").disabled = true; });
  $("sf-cancel").onclick = function () { $("sch-form").hidden = true; $("sch-preview").hidden = true; sch.editing = null; formNote(""); };
  $("sp-cancel").onclick = function () { $("sch-preview").hidden = true; sch.preview = null; };
  $("sp-save").onclick = function () {
    var p = sch.preview; if (!p) return;
    var body = p.save === "confirm_save" ? { op: "confirm_save", id: p.id, hash: p.hash }
      : { op: "save", fields: formFields(), hash: p.hash };
    if (p.save === "save") { if (sch.editing) body.id = sch.editing; else body.new_id = p.id; }
    if (p.nongit) body.nongit_ack = true;
    $("sp-save").disabled = true;
    schCall(body).then(function (r) {
      if (r.ok) { $("sch-form").hidden = true; $("sch-preview").hidden = true; sch.editing = null; sch.preview = null; formNote(""); }
      else { $("sp-save").disabled = false; formNote(r.error || r.message); }
      loadSchedules();
    });
  };
  function confirmFile(it) {
    $("sch-form").hidden = true;
    schCall({ op: "confirm_preview", id: it.id }).then(function (r) { showPreview(r, "confirm_save"); });
  }
  function openHistory(sid) {
    api("/api/schedules/history?id=" + encodeURIComponent(sid)).then(function (r) {
      if (r.error) { $("sch-note").textContent = r.error; return; }
      $("sch-history").hidden = false;
      $("sh-title").textContent = r.name + " 실행 기록";
      $("sh-note").textContent = r.note || (r.marked_read ? "읽지 않은 결과 " + r.marked_read + "건을 읽음으로 표시했습니다." : "");
      var ul = $("sh-list"); ul.textContent = "";
      if (!r.runs.length) ul.appendChild(el("li", "hint", "실행 기록이 아직 없습니다."));
      r.runs.forEach(function (run) {
        var li = el("li", "sch-run");
        li.appendChild(el("div", "", run.icon + " " + (run.at || "?") + (run.manual ? " (직접 실행)" : run.resumed ? " (이어하기)" : "") + " · " + run.label + (run.cost_usd !== undefined ? " · $" + run.cost_usd : "")));
        li.appendChild(el("div", "meta", run.line));
        if (run.result) { var det = el("details"); det.appendChild(el("summary", "", "결과 전문")); det.appendChild(el("pre", "mono", run.result)); li.appendChild(det); }
        ul.appendChild(li);
      });
      var box = $("sh-resume"); box.textContent = ""; box.hidden = !r.resumable;
      if (r.resumable) appendResume(box, sid, r.resumable);
      $("sch-history").scrollIntoView({ block: "nearest" });
      if (r.marked_read) loadSchedules();
    });
  }
  function appendResume(box, sid, info) {  // 멈춘 실행 이어하기. 더할 금액 칸은 이 컴퓨터에서만 보인다
    box.appendChild(el("div", "", "멈춘 실행을 이어 갈 수 있습니다. 남은 비용 $" + info.remaining_usd + ". 권한은 예약 범위 그대로입니다."));
    var extra = null;
    if (info.can_add) {
      var lab = el("label", "row", "더할 비용($) "); extra = el("input"); extra.type = "number"; extra.min = "0"; extra.step = "0.1";
      extra.placeholder = "0"; lab.appendChild(extra); box.appendChild(lab);
    }
    var row = el("div", "row");
    [["저장한 결과로 이어하기", "saved", "primary small"], ["새로 조회해 이어하기", "refresh", "small"]].forEach(function (c) {
      var b = el("button", c[2], c[0]); b.type = "button";
      b.onclick = function () {
        var body = { op: "continue", id: sid, data_mode: c[1] };
        if (extra && extra.value) body.extra_usd = extra.value;
        schCall(body).then(function (x) {
          if (x.ok) { openHistory(sid); loadSchedules(); }
          $("sch-note").textContent = x.message || x.error || "";
        });
      };
      row.appendChild(b);
    });
    box.appendChild(row);
  }
  $("sch-new").onclick = function () { openForm(null); };
  $("sch-refresh").onclick = function () { loadSchedules(); };
  function openScheduleFromHash() {
    var m = /^#schedule=([a-z0-9_-]+)$/.exec(location.hash || "");
    if (!m) return;
    if ($("panel-schedule").hidden) toggle("panel-schedule");
    openHistory(m[1]);
  }
  window.addEventListener("hashchange", openScheduleFromHash);
  setInterval(loadModel, 5000);
  refreshFiles();  // 화면을 다시 열어도 만든 파일이 보인다
  setInterval(function () { api("/api/state").then(function (s) { syncMode(s.approval_mode); syncRoster(s); syncPhoneAuto(s.phone_auto); if (s.agent && (!progressData || $("progress-line").hidden || ["done", "stopped"].indexOf((progressData.step || {}).kind) >= 0)) setAgent(s.agent); }); }, 3000);
  loadSettings();
  loadModel();
  init();
  loadSchedules().then(openScheduleFromHash);
  setInterval(function () { if (!$("panel-schedule").hidden || document.visibilityState === "visible") loadSchedules(); }, 30000);
})();
