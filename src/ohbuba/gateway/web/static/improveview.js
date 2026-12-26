// 설정 "승인과 안전"의 감독관 개선 후보와 장부(읽기 전용). 목록은 /api/improvements. 글은 textContent로만 그린다.
(function (root) {
  "use strict";
  var MEANS = { memo: "경험 메모", skill: "스킬", config: "설정값", code: "코드 변경" };
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function candidateLine(c) {
    var why = c.source === "user" ? "사용자 신호" : "코드 신호";
    var real = c.real_cases ? " · 실제 문제 " + c.real_cases + "건" : "";
    return c.name + " · " + why + " · 실행 " + c.runs.length + "건" + real + " · 마지막 " + c.last_date;
  }
  function render(list, r) {
    list.textContent = "";
    if (r.error) { list.textContent = r.error; return; }
    var candidates = r.candidates || [], ledger = r.ledger || [];
    if (!candidates.length) list.appendChild(el("div", "", "아직 후보가 없습니다. 같은 신호가 실행 3건에서 반복되거나, 직접 거절·중지한 기록이 생기면 올라옵니다."));
    candidates.forEach(function (c) { list.appendChild(el("div", "", candidateLine(c))); });
    ledger.forEach(function (e) {
      list.appendChild(el("div", "", "#" + e.number + " " + e.kind_name + " · " + (MEANS[e.means] || e.means) + " · " + e.approved + " · " + (e.verdict || "효과 확인 중")));
    });
  }
  root.OhbubaImprove = { render: render };
})(typeof window === "undefined" ? globalThis : window);
