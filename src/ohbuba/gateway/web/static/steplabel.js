// 작업 줄 문구: 진행 중 문구("파일 읽는 중: a.py")를 끝난 문구("파일 읽음: a.py")로 바꾼다.
// 진행 중 문구는 서버(kernel/loop.py의 _tool_step)가 만들고, 끝난 문구는 화면이 이 함수로 만든다. DOM을 쓰지 않아 시험(node)에서도 쓴다.
// 모르는 종류가 나와도 어색한 글자가 나오지 않게 마지막에는 "끝남"으로 닫는다.
(function (root) {
  "use strict";
  var PAST = { "읽는": "읽음", "고치는": "고침", "지우는": "지움", "찾는": "찾음", "여는": "엶", "보내는": "보냄", "다루는": "다룸",
               "찾기": "찾음", "만들기": "만듦", "옮기기": "옮김", "세기": "셈" };
  var NOUN_END = /(확인|설치|실행|복사|정리|출력|컴파일)$/;
  var REPEAT = / \(\d+번째\)$/;

  function pastHead(head) {  // "파일 읽는" → "파일 읽음", "프로그램 설치" → "프로그램 설치함", 모르는 끝맺음은 "끝남"
    var more = / 외$/.test(head) ? " 외" : "";  // "A 확인 · B 찾기 외"처럼 줄임 표시가 붙은 경우
    if (more) head = head.slice(0, -2);
    var i = head.lastIndexOf(" "), last = head.slice(i + 1), front = head.slice(0, i + 1);
    if (Object.prototype.hasOwnProperty.call(PAST, last)) return front + PAST[last] + more;
    if (NOUN_END.test(last)) return head + "함" + more;
    return "끝남";
  }

  function done(text) {
    text = String(text);
    var rep = REPEAT.exec(text), tail = rep ? rep[0] : "";
    if (rep) text = text.slice(0, rep.index);
    var m = /^(.*?) 중(?:: (.*))?$/.exec(text);
    if (!m) return text + tail;  // "…하는 중"이 아니면 이미 끝난 문구이거나 알 수 없는 줄이라 그대로 둔다
    var detail = m[2] === undefined ? "" : ": " + m[2], head = m[1], inner = "";
    var c = head.indexOf(": ");  // "파이썬 프로그램 실행: a.py"처럼 문구 안에 이미 덧붙임이 있는 경우
    if (c >= 0) { inner = head.slice(c); head = head.slice(0, c); }
    return pastHead(head) + inner + detail + tail;
  }

  var S = { done: done };
  if (typeof module !== "undefined" && module.exports) module.exports = S;
  else root.StepLabel = S;
})(this);
