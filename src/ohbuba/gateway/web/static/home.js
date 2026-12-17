"use strict";
// 홈 화면(2F-5 E3): 대화가 비어 있을 때 보인다. 예시 문장은 눌러도 보내지 않고 입력창에 채우기만 한다.
// 알약은 연결된 모델, 켜진 도구 수, 스킬 수를 보이고 누르면 그 설정으로 간다. 글은 공용 부품(textContent)으로만 넣는다.
(function () {
  var UI = window.OhbubaUI;
  var EXAMPLES = ["이 폴더의 구조를 설명해 줘", "README를 읽고 할 일을 정리해 줘", "최근에 바뀐 파일을 알려 줘",
                  "/예약 만들기 평일 09:00 어제 커밋 요약"];
  var TITLES = ["폴더 살펴보기", "할 일 뽑기", "바뀐 것 확인", "예약 만들기"];  // 카드 제목(채우는 글은 EXAMPLES)

  // 쓸 수 있는 수: 켜져 있고 승인한 내용과 같은 것. 원격 목록은 이미 그런 것만 이름으로 온다. 기능이 꺼져 있으면 0
  function count(rows, featureOn) {
    if (featureOn === false) return 0;
    return (rows || []).filter(function (r) { return r.enabled !== false && !r.mismatch; }).length;
  }

  function render(box, state, hooks) {
    box.textContent = "";
    box.appendChild(UI.pageHead({ title: "무엇을 도와드릴까요?", hint: "예시를 누르면 입력창에 채워집니다. 보내기는 직접 누릅니다." }));
    var pills = UI.node("div", "home-pills");
    function pill(text, what) { pills.appendChild(UI.chip(text, { cls: "pill", onClick: function () { hooks.open(what); } })); }
    pill(state.model ? "모델: " + state.model : "모델: 확인 중", "model");
    pill(state.tools === null || state.tools === undefined ? "도구: 확인 중" : "도구 " + state.tools + "개 켜짐", "tools");
    pill(state.skills === null || state.skills === undefined ? "스킬: 확인 중" : "스킬 " + state.skills + "개 켜짐", "skills");
    box.appendChild(pills);
    var ex = UI.node("div", "home-examples");
    var icons = document.getElementById && document.getElementById("home-icons");  // 그림은 index.html의 틀에서 복사한다
    EXAMPLES.forEach(function (text, i) {
      var card = UI.chip(text, { cls: "example", title: "입력창에 채웁니다(보내지 않음)", onClick: function () { hooks.fill(text); } });
      card.dataset.title = TITLES[i];
      if (icons) card.appendChild(icons.content.children[i].cloneNode(true));
      ex.appendChild(card);
    });
    box.appendChild(ex);
  }

  window.OhbubaHome = { EXAMPLES: EXAMPLES, count: count, render: render };
})();
