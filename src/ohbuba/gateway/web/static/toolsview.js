"use strict";
// 사이드바 "연결된 도구" 보기(읽기 전용): 사용자가 승인해 붙인 사용자 도구와 스킬을 이미 있는 /api/tools, /api/skills 목록으로 보인다.
// 누르는 단추가 없고 서버로 아무것도 보내지 않는다. 켜기·끄기·삭제는 설정의 '스킬과 도구'에서 한다. 글은 공용 부품(textContent)으로만 넣는다.
// 어부바에 들어 있는 기본 도구(파일·셸·웹 등)는 사용자가 붙인 것이 아니어서 넣지 않는다.
(function () {
  var UI = window.OhbubaUI;
  var SECTIONS = [  // 목록마다 제목, 응답의 행 이름, 기능이 꺼졌을 때와 비었을 때의 글
    { key: "tools", title: "사용자 도구", off: "사용자 도구 기능이 꺼져 있습니다.", empty: "승인한 사용자 도구가 없습니다." },
    { key: "skills", title: "스킬", off: "스킬 기능이 꺼져 있습니다.", empty: "승인한 스킬이 없습니다." },
    // 외부 앱: 이름은 서버의 이름표(apps.names.LABEL)가 응답의 label로 준다(화면에 이름을 따로 적지 않는다)
    { key: "apps", title: "", off: " 기능이 꺼져 있습니다.", empty: "설치한 것이 없습니다.", labelled: true }
  ];

  // 한 줄: 이름과 v버전(원격 목록에는 없음), 상태, 위험(도구만). 승인한 내용과 달라 꺼진 것은 ⚠로 표시
  function line(row) {
    var li = UI.node("li", "tv-row");
    li.appendChild(UI.node("span", "tv-name", row.name + (row.version !== undefined && row.version !== null ? " v" + row.version : "")));
    li.appendChild(UI.tag((row.mismatch ? "⚠ " : "") + (row.state || ""), row.mismatch || row.enabled === false ? "warn" : ""));
    if (row.risk) li.appendChild(UI.tag("위험 " + row.risk));
    if (row.description) li.appendChild(UI.node("div", "hint", row.description));
    return li;
  }

  // data: { tools: /api/tools 응답, skills: /api/skills 응답, apps: /api/apps 응답. 아직이면 null }
  function render(box, data) {
    box.textContent = "";
    SECTIONS.forEach(function (s) {
      var r = data[s.key];
      if (s.labelled && (r === null || r === undefined)) return;  // 외부 앱 목록을 못 받으면(아직·없는 서버) 칸을 그리지 않는다
      var label = s.labelled ? String(r.label || "") : "";
      box.appendChild(UI.node("h3", "tv-title", s.labelled ? label : s.title));
      if (r === null || r === undefined) { box.appendChild(UI.node("p", "hint", "불러오는 중…")); return; }
      if (r.error) { box.appendChild(UI.node("p", "hint", "목록을 불러오지 못했습니다: " + r.error)); return; }
      if (r.enabled === false) box.appendChild(UI.node("p", "hint", label + s.off));
      var rows = r[s.key] || [];
      var waiting = (r.drafts || []).length;
      if (waiting) box.appendChild(UI.node("p", "hint", "검토를 기다리는 초안 " + waiting + "개(아직 연결되지 않음)"));
      if (!rows.length) { box.appendChild(UI.node("p", "hint", s.empty)); return; }
      var ul = UI.node("ul", "tv-list");
      rows.forEach(function (row) {
        if (s.labelled) row = { name: row.name, version: row.version, state: row.state, mismatch: row.mismatch, enabled: row.enabled,
                                description: row.tools ? (row.package ? row.package + " · " : "") + "도구: " + (row.tools.join(", ") || "없음") : "" };
        ul.appendChild(line(row));
      });
      box.appendChild(ul);
    });
  }

  window.OhbubaTools = { SECTIONS: SECTIONS, render: render };
})();
