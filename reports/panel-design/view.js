// 기억·예약작업 화면 디자인 미리보기 전용(제품 코드가 아님). 연결된 도구 화면(2F-47)의 모양(tv-*)과 ui.js를 쓴다.
// 가짜 자료만 그리고, 단추는 아무 일도 하지 않는다. textContent로만 글을 넣는다.
(function () {
  var UI = window.OhbubaUI;
  var NS = "http://www.w3.org/2000/svg";
  var ICONS = {
    search: ["M4 11a7 7 0 1 0 14 0a7 7 0 1 0-14 0", "M20 20l-3.5-3.5"],
    x: ["M6 6l12 12M18 6L6 18"], chevron: ["M6 9l6 6 6-6"],
    book: ["M5 4.5h11a3 3 0 0 1 3 3v12H8a3 3 0 0 1-3-3z", "M5 16.5a3 3 0 0 1 3-3h11"],
    folder: ["M3 6h6l2 2h10v11H3z"], clock: ["M3.5 12a8.5 8.5 0 1 0 17 0a8.5 8.5 0 1 0-17 0", "M12 7.5V12l3 2"],
    alert: ["M12 4l9 16H3z", "M12 10v4M12 17v.5"], pause: ["M8 6v12M16 6v12"]
  };
  function icon(name, size) {
    var s = document.createElementNS(NS, "svg");
    [["viewBox", "0 0 24 24"], ["width", size || 16], ["height", size || 16], ["fill", "none"], ["stroke", "currentColor"],
      ["stroke-width", "1.8"], ["stroke-linecap", "round"], ["stroke-linejoin", "round"], ["aria-hidden", "true"]].forEach(function (a) { s.setAttribute(a[0], a[1]); });
    ICONS[name].forEach(function (d) { var p = document.createElementNS(NS, "path"); p.setAttribute("d", d); s.appendChild(p); });
    return s;
  }
  function button(text, cls, fn) { var b = UI.node("button", cls, text); b.type = "button"; b.onclick = fn; return b; }
  var toastBox;
  function toast(text) { toastBox.textContent = "미리보기라 동작하지 않습니다: " + text; }
  function actions(names, cls) {
    var row = UI.node("div", cls);
    names.forEach(function (n) { row.appendChild(button(n, "small", function () { toast(n); })); });
    return row;
  }
  function pill(p) {
    var e = UI.node("span", "tv-pill tv-st-" + p[0]);
    e.appendChild(UI.node("span", "tv-dot")); e.appendChild(UI.node("span", "tv-pill-text", p[1]));
    return e;
  }

  // cfg: { box, items, chipsLabel, chips:[[key,이름,색]], groups:[[key,이름,색,아이콘]], placeholder, empty, top(상단 줄), bottom }
  function mount(cfg) {
    var st = { q: "", chip: "", open: null, closed: {} };
    var root = UI.node("div", "tv");
    cfg.box.appendChild(root);
    if (cfg.top) root.appendChild(cfg.top);
    var search = UI.node("div", "tv-search");
    var ic = UI.node("span", "tv-search-ic"); ic.appendChild(icon("search", 18));
    var input = UI.node("input", "tv-input"); input.type = "search";
    input.setAttribute("placeholder", cfg.placeholder); input.setAttribute("aria-label", cfg.placeholder);
    search.appendChild(ic); search.appendChild(input); root.appendChild(search);
    var chips = UI.node("div", "tv-chips"), chipEls = {};
    chips.appendChild(UI.node("span", "tv-chips-label", cfg.chipsLabel));
    cfg.chips.forEach(function (c) {
      var b = button("", "tv-chip tv-st-" + c[2], function () { st.chip = st.chip === c[0] ? "" : c[0]; draw(); });
      b.appendChild(UI.node("span", "tv-dot")); b.appendChild(UI.node("span", "", c[1]));
      var n = UI.node("span", "tv-chip-count", "0"); b.appendChild(n);
      chipEls[c[0]] = { b: b, n: n, tone: c[2] }; chips.appendChild(b);
    });
    root.appendChild(chips);
    var result = UI.node("div", "tv-result"), count = UI.node("span");
    var reset = button("필터 초기화", "tv-reset", function () { st.q = st.chip = ""; input.value = ""; draw(); });
    result.appendChild(count); result.appendChild(reset); root.appendChild(result);
    var list = UI.node("div", "tv-groups"); root.appendChild(list);
    var none = UI.node("p", "tv-empty", cfg.empty); root.appendChild(none);
    toastBox = UI.node("p", "hint"); toastBox.setAttribute("role", "status"); root.appendChild(toastBox);
    if (cfg.bottom) root.appendChild(cfg.bottom);
    var detail = UI.node("div"); root.appendChild(detail);

    function drawDetail() {
      detail.textContent = "";
      var it = st.open; if (!it) return;
      var close = function () { st.open = null; draw(); };
      var scrim = UI.node("div", "tv-scrim"); scrim.onclick = close; detail.appendChild(scrim);
      var panel = UI.node("div", "tv-detail"); panel.setAttribute("role", "dialog");
      var head = UI.node("div", "tv-dhead");
      head.appendChild(UI.node("h3", "tv-dtitle", it.title));
      var x = button("", "tv-dclose", close); x.setAttribute("aria-label", "닫기"); x.appendChild(icon("x", 16)); head.appendChild(x);
      panel.appendChild(head);
      var dl = UI.node("dl", "tv-dl");
      it.rows.forEach(function (r) { dl.appendChild(UI.node("dt", "", r[0])); dl.appendChild(UI.node("dd", "", r[1])); });
      dl.appendChild(UI.node("dt", "", it.pillLabel || "상태")); var dd = UI.node("dd"); dd.appendChild(pill(it.pill)); dl.appendChild(dd);
      panel.appendChild(dl);
      panel.appendChild(actions(it.allActions, "row pv-dacts"));
      detail.appendChild(panel);
    }
    function row(it, group) {
      var li = UI.node("li", "tv-li pv-li");
      var b = button("", "tv-item", function () { st.open = it; draw(); });
      var i = UI.node("span", "tv-ic tv-c-" + group[2]); i.appendChild(icon(group[3], 18)); b.appendChild(i);
      var main = UI.node("span", "tv-main");
      main.appendChild(UI.node("span", "tv-name", it.title));
      main.appendChild(UI.node("span", "tv-desc", it.desc));
      if (it.note) main.appendChild(UI.node("span", "tv-desc pv-warn", it.note));
      b.appendChild(main);
      var side = UI.node("span", "tv-side"); side.appendChild(pill(it.pill));
      if (it.tag) side.appendChild(UI.node("span", "tv-risk", it.tag));
      b.appendChild(side); li.appendChild(b);
      li.appendChild(actions(it.actions, "pv-acts"));
      return li;
    }
    function draw() {
      var found = cfg.items.filter(function (it) { return UI.matches(st.q, [it.title, it.desc]); });
      cfg.chips.forEach(function (c) {
        var e = chipEls[c[0]];
        e.n.textContent = String(found.filter(function (it) { return it.chip === c[0]; }).length);
        e.b.className = "tv-chip tv-st-" + e.tone + (st.chip === c[0] ? " on" : "");
        e.b.setAttribute("aria-pressed", String(st.chip === c[0]));
      });
      var shown = found.filter(function (it) { return !st.chip || it.chip === st.chip; });
      count.textContent = shown.length + "개 표시 중";
      reset.hidden = !(st.q || st.chip);
      none.hidden = !!shown.length;
      list.textContent = "";
      cfg.groups.forEach(function (g) {
        var rows = shown.filter(function (it) { return it.group === g[0]; });
        if (!rows.length) return;
        var open = !st.closed[g[0]];
        var sec = UI.node("section", "tv-group");
        var head = button("", "tv-ghead", function () { st.closed[g[0]] = open; draw(); });
        head.setAttribute("aria-expanded", String(open));
        var gi = UI.node("span", "tv-gic tv-c-" + g[2]); gi.appendChild(icon(g[3], 16)); head.appendChild(gi);
        head.appendChild(UI.node("span", "tv-gname", g[1]));
        head.appendChild(UI.node("span", "tv-gcount", rows.length + "개"));
        var ch = UI.node("span", "tv-chev" + (open ? " open" : "")); ch.appendChild(icon("chevron", 16)); head.appendChild(ch);
        sec.appendChild(head);
        if (open) { var ul = UI.node("ul", "tv-list"); rows.forEach(function (it) { ul.appendChild(row(it, g)); }); sec.appendChild(ul); }
        list.appendChild(sec);
      });
      drawDetail();
    }
    input.oninput = function () { st.q = input.value; draw(); };
    draw();
    if (location.hash === "#detail" || window.PV_DETAIL) { st.open = cfg.items[0]; draw(); }
  }

  function memory(box) {
    function mem(group, kind, id, date, text) {
      var meta = date + " · #" + id;
      return { group: group, chip: kind, title: text, desc: meta, pillLabel: "종류", pill: kind === "확인됨" ? ["on", "확인됨"] : ["warn", "미확인"],
        actions: ["삭제", "수정"], allActions: ["삭제", "수정"],
        rows: [["내용", text], ["범위", group === "user" ? "사용자" : "프로젝트"], ["날짜", date], ["번호", "#" + id]] };
    }
    var bottom = UI.node("div", "row pv-mode");
    var label = UI.node("label", "", "저장 방식 "), sel = UI.node("select");
    ["저장한 뒤 알림", "저장하기 전에 확인", "저장하지 않음"].forEach(function (t) { sel.appendChild(UI.node("option", "", t)); });
    label.appendChild(sel); bottom.appendChild(label);
    bottom.appendChild(button("마지막 변경 되돌리기", "", function () { toast("마지막 변경 되돌리기"); }));
    mount({ box: box, top: bottom, placeholder: "검색", chipsLabel: "종류", empty: "저장된 기억이 없습니다.",
      chips: [["확인됨", "확인됨", "on"], ["관찰, 미확인", "관찰, 미확인", "warn"]],
      groups: [["user", "사용자 기억", "blue", "book"], ["project", "프로젝트 기억", "teal", "folder"]],
      items: [mem("user", "확인됨", "m-0a1b2c", "2026-12-20", "답변은 존댓말로 짧게 해 달라고 했다(가짜 자료)"),
        mem("user", "확인됨", "m-1d2e3f", "2026-12-18", "표는 한 화면에 들어오게 만든다"),
        mem("user", "관찰, 미확인", "m-4a5b6c", "2026-12-15", "아침에는 요약부터 읽는 편인 것 같다"),
        mem("project", "확인됨", "m-7d8e9f", "2026-12-22", "이 프로젝트의 시험은 pytest -q -n auto로 돌린다"),
        mem("project", "관찰, 미확인", "m-a1b2c3", "2026-12-21", "배포 설정 파일은 아주 긴 이름을 가진 폴더 안에 있고 설명도 길어서 한 줄에 다 들어가지 않는 경우를 확인하기 위한 가짜 문장이다")] });
  }

  function schedule(box) {
    function sch(state, name, when, next, last, extra) {
      extra = extra || {};
      var on = state !== "off";
      var row = ["지금 실행", on ? "끄기" : "켜기", "기록"];
      var all = ["지금 실행", on ? "끄기" : "켜기", "수정", "기록", "삭제"];
      if (extra.confirm) { row.push("파일 확인"); all.push("파일 확인"); }
      return { group: state, chip: state, title: name, desc: when + " · 다음: " + next, note: extra.note,
        pill: state === "warn" ? ["warn", "주의"] : state === "off" ? ["off", "꺼짐"] : ["on", "켜짐"],
        tag: extra.unread ? "읽지 않은 결과 " + extra.unread : "", actions: row, allActions: all,
        rows: [["일정", when + " · Asia/Seoul"], ["다음", next], ["마지막", last], ["상한", "10분 · $0.5 · 30단계"], ["범위", "읽기"]]
          .concat(extra.note ? [["확인할 것", extra.note]] : []) };
    }
    var top = UI.node("div", "row");
    top.appendChild(button("새 예약", "primary", function () { toast("새 예약(입력 폼은 지금과 같음)"); }));
    top.appendChild(button("새로 고침", "", function () { toast("새로 고침"); }));
    mount({ box: box, top: top, placeholder: "이름이나 일정으로 찾기", chipsLabel: "상태", empty: "찾는 예약이 없습니다.",
      chips: [["on", "켜짐", "on"], ["off", "꺼짐", "off"], ["warn", "주의", "warn"]],
      groups: [["warn", "확인이 필요한 예약", "coral", "alert"], ["on", "켜진 예약", "teal", "clock"], ["off", "꺼진 예약", "gray", "pause"]],
      items: [sch("warn", "주간 저장소 점검", "매주 월 10:00", "12-28 10:00", "✗ 실패 · 12-21 10:00 · 시간 상한에 닿음", { note: "연속 실패 2회" }),
        sch("on", "아침 뉴스 요약", "평일 09:00", "12-28 09:00", "✓ 완료 · 12-25 09:00 · 요약 5건", { unread: 2 }),
        sch("on", "디스크 여유 확인", "2시간마다", "12-25 12:00", "✓ 완료 · 12-25 10:00 · 이상 없음"),
        sch("off", "월말 정리", "매주 금 18:00", "없음", "아직 없음")] });
  }
  window.PV = { memory: memory, schedule: schedule };
})();
