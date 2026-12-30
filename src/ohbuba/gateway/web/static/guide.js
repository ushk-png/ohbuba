"use strict";
// 첫 실행 안내(2F-5 E1): 1 / 3 모델 연결, 2 / 3 Telegram 연결(선택), 3 / 3 승인 방식, 그리고 완료 화면.
// 이 화면은 토큰·키·인증 값을 묻거나 보이지 않는다. 누름은 hooks로만 넘기고(보내기는 app.js가 기존 경로로 한다),
// 글은 공용 부품(textContent)으로만 넣는다. 어느 단계까지 봤는지는 app.js가 브라우저에 한 값으로만 둔다.
(function () {
  var UI = window.OhbubaUI;
  var MODES = [
    ["high_only", "고위험만 확인", "대부분 알림만 하고, 꼭 필요한 일만 묻습니다."],
    ["medium_up", "중위험까지 확인", "되돌릴 수 없거나 밖으로 나가는 일은 묻습니다."],
    ["auto", "자동 모드", "승인 카드 없이 실행합니다. 켤 때 경고 화면을 거치고, 이 세션에서만 켜집니다."]
  ];
  var NAMES = { model: "모델 연결", telegram: "Telegram 연결", approval: "승인 방식" };

  function state(on) { return UI.tag(on ? "설정됨" : "선택 안 됨", on ? "on" : "off"); }

  function button(text, cls, fn) {
    var b = UI.node("button", cls || "", text); b.type = "button"; b.onclick = fn; return b;
  }

  function actions(box, items) {
    var row = UI.node("div", "row guide-actions");
    items.forEach(function (b) { row.appendChild(b); });
    box.appendChild(row);
  }

  function render(box, step, st, hooks) {
    box.textContent = "";
    var steps = (st && st.steps) || {};
    if (step === 1) {
      box.appendChild(UI.pageHead({ step: "1 / 3", title: "모델 연결", hint: "기본은 Grok(xAI) 구독 로그인입니다. Claude Pro 구독도 쓸 수 있습니다." }));
      box.appendChild(state(steps.model));
      box.appendChild(UI.optionCard({ title: "Grok 로그인(기본)", selected: true,
        desc: "[브라우저에서 로그인]을 누르면 xAI 로그인 창이 열립니다. 로그인하면 이 화면이 알아서 넘어갑니다. 이 화면은 토큰이나 키를 묻지 않습니다." }));
      var note = UI.node("p", "hint", "로그인하기 전에는 질문에 답할 수 없습니다. 나중에 해도 됩니다.");
      box.appendChild(note);
      var loginBtn = button("브라우저에서 로그인", "primary", function () { hooks.login(note, loginBtn); });
      actions(box, [loginBtn, button("다시 확인", "", hooks.recheck), button("건너뛰기", "", function () { hooks.go(2); }),
                    button("다음", "", function () { hooks.go(2); })]);
      var claudeNote = UI.node("p", "hint", "");
      box.appendChild(UI.optionCard({ title: "Claude 로그인(Pro 구독)",
        desc: "[브라우저에서 로그인]을 누르면 Claude 로그인 창이 열립니다. 웹 검색은 설정이 켜져 있으면 되고, 이미지 입력은 아직 안 됩니다. 브라우저가 코드를 보여 주면 이 화면에 넣지 말고 터미널에서 ohbuba login claude를 실행하세요." }));
      box.appendChild(claudeNote);
      var claudeBtn = button("브라우저에서 로그인", "", function () { hooks.login(claudeNote, claudeBtn, "claude-cli"); });
      actions(box, [claudeBtn]);
      if (hooks.providerStatus) hooks.providerStatus({ "xai": note, "claude-cli": claudeNote });
      box.appendChild(UI.node("p", "hint", "버튼이 안 되면 터미널(맥에서 ⌘+스페이스를 누르고 ‘터미널’ 입력)에서 ohbuba login을 실행해도 같습니다. 그 뒤 [다시 확인]을 누르세요. ‘ohbuba를 찾을 수 없다’고 나오면 어부바를 설치한 폴더에서 source .venv/bin/activate 를 먼저 실행하세요."));
    } else if (step === 2) {
      box.appendChild(UI.pageHead({ step: "2 / 3", title: "Telegram 연결(선택)", hint: "폰에서 쓰려면 연결합니다. 나중에 해도 됩니다." }));
      box.appendChild(state(steps.telegram));
      box.appendChild(UI.node("p", "hint", "설정 > 연결의 3단계(봇 토큰 입력, 봇 확인, 폰과 페어링)로 연결합니다. 토큰은 그 화면에서만 받고 다시 보여 주지 않습니다."));
      actions(box, [button("Telegram 연결 화면 열기", "", hooks.openTelegram), button("건너뛰기", "", function () { hooks.go(3); }),
                    button("다음", "primary", function () { hooks.go(3); })]);
    } else if (step === 3) {
      box.appendChild(UI.pageHead({ step: "3 / 3", title: "승인 방식", hint: "언제 묻고 실행할지 고릅니다. 입력창 옆에서 언제든 바꿀 수 있습니다." }));
      box.appendChild(state(steps.approval));
      var list = UI.node("div", "guide-modes");
      list.setAttribute("role", "radiogroup");
      MODES.forEach(function (m) {
        list.appendChild(UI.optionCard({ title: m[1], desc: m[2], badge: m[0] === "high_only" ? "기본값" : "",
          selected: m[0] === (st.mode || "high_only"), onPick: function () { hooks.pickMode(m[0]); } }));
      });
      box.appendChild(list);
      box.appendChild(UI.node("p", "hint", "아무것도 고르지 않아도 됩니다. 기본값(고위험만 확인)으로 안전하게 쓸 수 있습니다."));
      actions(box, [button("건너뛰기", "", function () { hooks.go(4); }), button("다음", "primary", function () { hooks.go(4); })]);
    } else {
      var ready = !!steps.model;
      box.appendChild(UI.pageHead({ title: ready ? "준비됐습니다" : "모델 연결이 아직 안 됐습니다",
        hint: ready ? "설정 > 자주 쓰는 설정에서 이 안내를 다시 열 수 있습니다."
                    : "연결하기 전에는 질문에 답할 수 없습니다. 1단계의 안내대로 로그인한 뒤 [다시 확인]을 누르세요. 이 안내는 설정 > 자주 쓰는 설정에서 다시 열 수 있습니다." }));
      var sum = UI.node("div", "guide-summary");
      ["model", "telegram", "approval"].forEach(function (k) {
        var line = UI.node("div", "row"); line.appendChild(UI.node("span", "set-name", NAMES[k])); line.appendChild(state(steps[k]));
        sum.appendChild(line);
      });
      box.appendChild(sum);
      actions(box, [button("시작하기", "primary", hooks.finish)]);
    }
  }

  // 안내를 어느 단계부터 보일지(0이면 보이지 않음). stored: 브라우저에 둔 값("done" 또는 "open:N"), fresh: 새 설치인가
  function startStep(stored, fresh) {
    if (stored === "done") return 0;
    var m = /^open:([1-4])$/.exec(String(stored || ""));
    if (m) return fresh ? Number(m[1]) : 0;  // 이미 설정·로그인이 있는 설치(재부팅 뒤 등)에서는 끝내지 않은 안내를 다시 띄우지 않는다
    return stored === null || stored === undefined ? (fresh ? 1 : 0) : 0;
  }

  window.OhbubaGuide = { render: render, startStep: startStep };
})();
