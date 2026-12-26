// 설정 "스킬과 도구"의 외부 앱 구역. 목록은 /api/apps, 바꾸기는 같은 경로의 op(서버가 /외부앱 명령 한 줄로 바꾼다).
// 글은 textContent로만 그린다.
(function (root) {
  "use strict";
  var DELETE_TEXT = "지워지는 것: 전용 가상환경, 설치 기록, 이 앱 도구의 허용 규칙, 이 앱의 xAI 키, 이 앱의 설치 초안, 그날 사용량 기록.\n"
    + "앱이 따로 만든 파일은 어부바가 알 수 없어 남을 수 있습니다. 휴지통 없이 지웁니다. 계속할까요?";
  var QUIET_TEXT = "샌드박스가 없어 외부 앱은 사용자 계정 권한으로 파일을 읽고 쓰고 네트워크로 보낼 수 있습니다. 켜면 이 앱의 도구는 묻지 않고 실행됩니다. 계속할까요?";
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }
  function stateOf(a) {
    if (a.mismatch) return "승인과 다름";
    if (!a.approved) return "도구 검토 전";
    return a.enabled ? "켜짐" : "꺼짐";
  }
  function button(text, disabled, onClick) {
    var b = el("button", "small", text); b.type = "button"; b.disabled = !!disabled; b.onclick = onClick;
    return b;
  }
  function row(a, r, h) {
    var item = el("div", "skill-row");
    if (!r.local) { item.appendChild(el("div", "set-name", a.name + " · " + a.state)); return item; }
    item.appendChild(el("div", "set-name", a.name + " v" + a.version + " · " + (a.mismatch ? "⚠ " : "") + stateOf(a) + (a.quiet_all ? " · 묻지 않기 켜짐" : "")));
    item.appendChild(el("div", "hint", "켜진 도구: " + ((a.tools || []).join(", ") || "없음")));
    item.appendChild(el("div", "hint", "사용 " + a.use_count + "회(그중 실패 " + a.fail_count + "회)" + (a.last_used ? " · 마지막 " + a.last_used : "")));
    var off = !r.enabled;  // 기능이 꺼져 있으면 켜기·검토는 명령이 거절한다
    var why = a.mismatch ? "승인 때와 달라 켤 수 없어요. 다시 설치해 주세요" + (a.mismatch_reason ? "(" + a.mismatch_reason + ")" : "") + "."
      : !a.approved ? "도구 검토를 받아야 켤 수 있어요." : "";
    if (why) item.appendChild(el("div", "hint", why));
    var high = a.risk === "high";
    if (high) item.appendChild(el("div", "hint", "고위험 앱이라 묻지 않기를 켤 수 없어요."));
    var acts = el("div", "row"), on = a.enabled && !a.mismatch;
    acts.appendChild(button(on ? "끄기" : "켜기", on ? false : off || a.mismatch || !a.approved,
      function () { h.act({ op: on ? "off" : "on", name: a.name }); }));
    acts.appendChild(button("도구 다시 검토", off || a.mismatch, function () { h.act({ op: "review", name: a.name }); }));
    acts.appendChild(a.quiet_all
      ? button("묻지 않기 끄기", false, function () { h.act({ op: "quiet_off", name: a.name }); })
      : button("묻지 않기 켜기", high || off || a.mismatch || !a.approved, function () {
        h.confirm("외부 앱 " + a.name + "의 묻지 않기를 켭니다.\n" + QUIET_TEXT).then(function (ok) { if (ok) h.act({ op: "quiet_on", name: a.name, confirm: true }); });
      }));
    acts.appendChild(button("삭제", false, function () {
      h.confirm("외부 앱 " + a.name + "을(를) 지웁니다.\n" + DELETE_TEXT).then(function (ok) { if (ok) h.act({ op: "delete", name: a.name, confirm: true }); });
    }));
    item.appendChild(acts);
    return item;
  }
  function render(box, r, h) {
    box.textContent = "";
    if (r.error) { box.appendChild(el("div", "blocked", r.error)); return; }
    if (!r.enabled) box.appendChild(el("div", "blocked", "외부 앱 기능이 꺼져 있습니다(apps.enabled)."));
    var rows = r.apps || [];
    if (!rows.length) box.appendChild(el("div", "", r.local ? "설치한 외부 앱이 없습니다." : "켜진 외부 앱이 없습니다."));
    rows.forEach(function (a) { box.appendChild(row(a, r, h)); });
    if (!r.local) return;
    var add = el("div", "row"); add.appendChild(button("외부 앱 추가", !r.enabled, h.add)); box.appendChild(add);
    box.appendChild(el("div", "hint", "추가는 입력창에 요청을 채워 줍니다. 업데이트는 대화에서 /외부앱 업데이트 <app.yaml 경로>를 입력하세요."));
  }
  var api = { render: render, stateOf: stateOf };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  root.OhbubaApps = api;
})(typeof window !== "undefined" ? window : this);
