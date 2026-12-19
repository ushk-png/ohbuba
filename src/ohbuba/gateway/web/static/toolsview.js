"use strict";
// 사이드바 "연결된 도구" 보기(읽기 전용, 2F-10B): 내장 도구, 사용자 도구, 스킬, 외부 앱을 /api/connected-tools 한 번으로 받아 보인다.
// 누르는 단추가 없고 서버로 아무것도 보내지 않는다. 켜기·끄기·삭제는 설정의 '스킬과 도구'에서 한다.
// 이름과 설명은 모델이나 외부가 쓴 글일 수 있어 공용 부품(textContent)으로만 넣고, 마크다운이나 링크로 해석하지 않는다.
(function () {
  var UI = window.OhbubaUI;
  var DESC_MAX = 200;
  var SECTIONS = [  // 목록마다 제목, 기능이 꺼졌을 때와 비었을 때의 글
    { key: "tools", title: "사용자 도구", off: "사용자 도구 기능이 꺼져 있습니다.", empty: "만든 도구 없음" },
    { key: "skills", title: "스킬", off: "스킬 기능이 꺼져 있습니다.",
      empty: "스킬 없음. 필요하면 대화에서 만들거나 나중에 기본 스킬을 추가합니다." },
    // 외부 앱: 이름은 서버의 이름표(apps.names.LABEL)가 응답의 label로 준다(화면에 이름을 따로 적지 않는다)
    { key: "apps", title: "", off: " 기능이 꺼져 있습니다.", empty: "설치한 것이 없습니다.", labelled: true }
  ];

  function cut(text) {
    text = String(text === undefined || text === null ? "" : text);
    return text.length > DESC_MAX ? text.slice(0, DESC_MAX - 1) + "…" : text;
  }

  function countTitle(title, section) {
    return title + (section && typeof section.count === "number" ? " (" + section.count + ")" : "");
  }

  // 한 줄: 이름, 상태, 읽기 전용/쓰기, 위험·분류, 출처. 승인한 내용과 달라 꺼진 것은 ⚠로 표시. 설명은 아래에 글자로
  function line(row, builtin) {
    var li = UI.node("li", "tv-row");
    li.appendChild(UI.node("span", "tv-name", row.name + (row.version !== undefined && row.version !== null ? " v" + row.version : "")));
    if (!builtin && row.state) {
      var warn = row.mismatch || row.state === "꺼짐" || row.state === "승인 내용과 다름";
      li.appendChild(UI.tag((row.mismatch ? "⚠ " : "") + row.state, warn ? "warn" : ""));
    }
    if (row.access) li.appendChild(UI.tag(row.access));
    if (row.risk) li.appendChild(UI.tag((builtin ? "" : "위험 ") + row.risk));
    if (row.origin) li.appendChild(UI.tag(row.origin));
    if (row.description) li.appendChild(UI.node("div", "hint", cut(row.description)));
    return li;
  }

  function builtin(box, b) {
    box.appendChild(UI.node("h3", "tv-title", countTitle("내장 도구", b)));
    if (b.over_limit) { box.appendChild(UI.node("p", "hint", "내장 도구가 많아 개수만 보입니다.")); return; }
    var groups = b.groups || [];
    if (!groups.length) { box.appendChild(UI.node("p", "hint", "내장 도구 없음")); return; }
    groups.forEach(function (g) {
      var tools = g.tools || [];
      box.appendChild(UI.node("h4", "tv-kind", String(g.kind || "") + " (" + tools.length + ")"));
      var ul = UI.node("ul", "tv-list");
      tools.forEach(function (t) { ul.appendChild(line(t, true)); });
      box.appendChild(ul);
    });
  }

  // data: /api/connected-tools 응답. 아직이면 null, 실패면 { error }
  function render(box, data) {
    box.textContent = "";
    if (data === null || data === undefined) { box.appendChild(UI.node("p", "hint", "불러오는 중…")); return; }
    if (data.error) { box.appendChild(UI.node("p", "hint", "목록을 불러오지 못했습니다: " + data.error)); return; }
    builtin(box, data.builtin || { count: 0, groups: [] });
    SECTIONS.forEach(function (s) {
      var r = data[s.key] || { count: 0, items: [] };
      if (s.labelled && (r === null || r === undefined)) return;  // 외부 앱 칸이 없으면 그리지 않는다
      var label = s.labelled ? String(r.label || "") : "";
      if (s.labelled && !label) return;
      box.appendChild(UI.node("h3", "tv-title", countTitle(s.labelled ? label : s.title, r)));
      if (r.enabled === false) box.appendChild(UI.node("p", "hint", label + s.off));
      if (r.over_limit) { box.appendChild(UI.node("p", "hint", "목록이 많아 개수만 보입니다.")); return; }
      var rows = r.items || [];
      if (!rows.length) { box.appendChild(UI.node("p", "hint", s.empty)); return; }
      var ul = UI.node("ul", "tv-list");
      rows.forEach(function (row) { ul.appendChild(line(row, false)); });
      box.appendChild(ul);
    });
  }

  window.OhbubaTools = { SECTIONS: SECTIONS, render: render };
})();
