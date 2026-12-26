// 설정 "승인과 안전"의 감독관 개선: 후보 → [진단] → 제안 [적용]·[거절]·[보류] → 장부 [원래대로]. 글은 textContent로만 그린다.
(function (root) {
  "use strict";
  var MEANS = { memo: "경험 메모", skill: "스킬 초안", config: "설정값", code: "코드 변경" };
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function button(text, onClick) {
    var b = el("button", "small", text); b.type = "button"; b.onclick = onClick;
    return b;
  }
  function candidateLine(c) {
    var why = c.source === "user" ? "사용자 신호" : "코드 신호";
    var real = c.real_cases ? " · 실제 문제 " + c.real_cases + "건" : "";
    return c.name + " · " + why + " · 실행 " + c.runs.length + "건" + real + " · 마지막 " + c.last_date;
  }
  function change(p) {
    if (p.means === "memo") return "메모: " + p.payload.text;
    if (p.means === "config") return p.payload.key + " " + p.payload.old + " → " + p.payload.value;
    if (p.means === "skill") return "스킬 이름: " + p.payload.name + "(승인은 스킬 검토에서)";
    return "바꿀 것: " + p.payload.task;
  }
  function proposalCard(p, h) {
    var card = el("div", "skill-row");
    card.appendChild(el("div", "set-name", p.kind_name + " · " + (MEANS[p.means] || p.means) + (p.state === "held" ? " · 보류" : "")));
    card.appendChild(el("div", "hint", "원인 가설: " + p.hypothesis));
    card.appendChild(el("div", "hint", change(p)));
    card.appendChild(el("div", "hint", "얻는 것: " + p.gain));
    card.appendChild(el("div", "hint", "나빠질 수 있는 것: " + p.risk));
    if (p.test) card.appendChild(el("div", "hint", "시험: " + p.test));
    else if (p.means !== "code") card.appendChild(el("div", "hint", "시험: 글 점검만 했어요. 실제 동작은 적용 뒤 실행 3번으로 확인합니다."));
    (p.checks || []).forEach(function (c) { card.appendChild(el("div", "blocked", c)); });
    var blocked = (p.checks || []).length > 0;
    if (!blocked && p.means !== "code") card.appendChild(button("적용", function () { h.act({ op: "apply", id: p.id }); }));
    if (p.note) card.appendChild(button("전달말 복사", function () { root.navigator.clipboard.writeText(p.note); }));
    card.appendChild(button("거절", function () { h.act({ op: "reject", id: p.id }); }));
    if (p.state !== "held") card.appendChild(button("보류", function () { h.act({ op: "hold", id: p.id }); }));
    return card;
  }
  function render(list, r, h) {
    list.textContent = "";
    if (r.error) { list.textContent = r.error; return; }
    var candidates = r.candidates || [], proposals = r.proposals || [], ledger = r.ledger || [];
    if (!candidates.length) list.appendChild(el("div", "", "아직 후보가 없습니다. 같은 신호가 실행 3건에서 반복되거나, 직접 거절·중지한 기록이 생기면 올라옵니다."));
    candidates.forEach(function (c) {
      var line = el("div", "row"); line.appendChild(el("span", "", candidateLine(c)));
      if (!proposals.some(function (p) { return p.kind === c.kind; }))
        line.appendChild(button("진단(모델 1회, 비용 발생)", function () { h.act({ op: "diagnose", kind: c.kind }); }));
      list.appendChild(line);
    });
    proposals.forEach(function (p) { list.appendChild(proposalCard(p, h)); });
    ledger.forEach(function (e) {
      var line = el("div", "row");
      var state = e.ref === "reverted" ? "되돌림" : (e.verdict || "효과 확인 중");
      line.appendChild(el("span", "", "#" + e.number + " " + e.kind_name + " · " + (MEANS[e.means] || e.means) + " · " + e.approved + " · " + state));
      if (e.ref !== "reverted" && (e.means === "memo" || e.means === "config"))
        line.appendChild(button("원래대로", function () { h.act({ op: "revert", id: e.number }); }));
      list.appendChild(line);
    });
  }
  root.OhbubaImprove = { render: render };
})(typeof window === "undefined" ? globalThis : window);
