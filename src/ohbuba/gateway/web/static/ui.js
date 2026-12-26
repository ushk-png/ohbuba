"use strict";
// 공용 화면 부품(2F-5 E7): 칩, 옵션 카드, 페이지 머리말. 이번에 새로 만드는 화면만 쓴다(기존 화면은 그대로).
// 모든 글은 textContent로만 넣는다. 스킬 이름, 예약 내용, 모델 이름, 오류 문구가 마크업·링크·스크립트로 해석되지 않는다.
(function () {
  function node(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = String(text);
    return e;
  }

  // 칩: 누르면 onClick을 부른다. 그 밖의 동작(전송 등)은 하지 않는다
  function chip(text, opts) {
    opts = opts || {};
    var b = node("button", "ui-chip" + (opts.cls ? " " + opts.cls : ""), text);
    b.type = "button";
    if (opts.title) b.title = String(opts.title);
    if (opts.onClick) b.onclick = function () { opts.onClick(); };
    return b;
  }

  // 표시 칩: 누르는 동작이 없는 읽기 전용 표시(예: 스킬 출처, 사용할 수 없는 이유, 켜짐·꺼짐)
  function tag(text, cls) {
    return node("span", "ui-chip" + (cls ? " " + cls : ""), text);
  }

  // 옵션 카드: 제목·설명·표시(예: "사용 중", "설정됨")와 고름 여부. 고를 수 없으면 눌러도 아무 일도 없다
  function optionCard(o) {
    var card = node("button", "ui-option" + (o.selected ? " on" : "") + (o.disabled ? " off" : ""));
    card.type = "button";
    card.setAttribute("role", "radio");
    card.setAttribute("aria-checked", o.selected ? "true" : "false");
    card.disabled = !!o.disabled;
    var head = node("span", "ui-option-title", o.title);
    if (o.badge) head.appendChild(node("span", "ui-badge", o.badge));
    card.appendChild(head);
    if (o.desc) card.appendChild(node("span", "ui-option-desc", o.desc));
    if (o.onPick) card.onclick = function () { if (!o.disabled) o.onPick(); };
    return card;
  }

  // 페이지 머리말: 제목, 단계(예: "1 / 3"), 한 줄 설명
  function pageHead(o) {
    var h = node("div", "ui-head");
    if (o.step) h.appendChild(node("span", "ui-step", o.step));
    h.appendChild(node("h2", "", o.title));
    if (o.hint) h.appendChild(node("p", "hint", o.hint));
    return h;
  }

  // 화면 쪽 검색(E6): 검색어를 공백으로 나눈 낱말이 모두 fields 중 어딘가에 들어 있으면 참(대소문자 무시). 빈 검색어는 모두 참
  function matches(query, fields) {
    var words = String(query || "").toLowerCase().split(/\s+/).filter(function (w) { return w; });
    var hay = (fields || []).map(function (f) { return String(f === undefined || f === null ? "" : f).toLowerCase(); }).join("\n");
    return words.every(function (w) { return hay.indexOf(w) >= 0; });
  }

  // 화면 가운데에 뜨는 확인·입력 창. window.confirm·prompt는 브라우저가 위쪽에 띄워서 직접 만든다(글은 textContent로만).
  // 처음 초점은 취소(확인 창)·입력 칸(입력 창)이다. Esc와 바깥 누르기는 취소이고, Tab은 창 안에서만 돈다
  function dialog(message, okText, initial) {
    return new Promise(function (resolve) {
      var asking = initial !== undefined, before = document.activeElement;
      var back = node("div", "oh-confirm-back"), box = node("div", "oh-confirm");
      box.setAttribute("role", asking ? "dialog" : "alertdialog"); box.setAttribute("aria-modal", "true"); box.setAttribute("aria-label", message);
      var actions = node("div", "oh-actions"), no = node("button", "", "취소"), yes = node("button", "primary", okText || "확인");
      var field = asking ? node("input") : null;
      no.type = "button"; yes.type = "button";
      var stops = (field ? [field] : []).concat(no, yes);
      function done(ok) {
        document.removeEventListener("keydown", key, true); back.remove();
        if (before && before.focus) before.focus();
        resolve(asking ? (ok ? field.value : null) : ok);
      }
      function key(e) {
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); done(false); }
        else if (e.key === "Tab") {
          e.preventDefault(); e.stopPropagation();
          var at = stops.indexOf(document.activeElement), next = at + (e.shiftKey ? -1 : 1);
          stops[(next + stops.length) % stops.length].focus();
        } else if (e.key === "Enter" && e.target === field && !e.isComposing) { e.preventDefault(); e.stopPropagation(); done(true); }
      }
      no.onclick = function () { done(false); }; yes.onclick = function () { done(true); };
      back.onclick = function (e) { if (e.target === back) done(false); };
      document.addEventListener("keydown", key, true);
      actions.appendChild(no); actions.appendChild(yes);
      box.appendChild(node("p", "", message));
      if (field) { field.type = "text"; field.value = String(initial); box.appendChild(field); }
      box.appendChild(actions); back.appendChild(box); document.body.appendChild(back);
      (field || no).focus();
    });
  }
  function confirmBox(message, okText) { return dialog(message, okText); }  // → true·false
  function promptBox(message, initial) { return dialog(message, "확인", initial === undefined ? "" : initial); }  // → 글·null

  window.OhbubaUI = { confirm: confirmBox, prompt: promptBox, node: node, chip: chip, tag: tag, optionCard: optionCard, pageHead: pageHead, matches: matches };
})();
