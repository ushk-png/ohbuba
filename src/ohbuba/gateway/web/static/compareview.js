// 설정 "승인과 안전"의 방법 비교: 시험 문제 담기 → 방법표 한 줄 제안 → [비교 실행] → [적용]·[원래대로]. 글은 textContent로만 그린다.
(function (root) {
  "use strict";
  var KINDS = [
    ["answer_has", "답에 이 글이 있다", ["any"]], ["answer_lacks", "답에 이 글이 없다", ["text"]],
    ["file_exists", "파일이 있다", ["path"]], ["file_has", "파일에 이 글이 있다", ["path", "text"]],
    ["file_lacks", "파일에 이 글이 없다", ["path", "text"]], ["only_changed", "이 파일만 바뀌었다", ["paths"]],
    ["unchanged", "아무것도 안 바뀌었다", []], ["pytest", "시험(pytest)이 통과한다", []],
    ["sources_opened", "답의 주소가 실제로 연 페이지다", []]];
  var HINTS = { any: "여러 개면 | 로 나눠 적기(하나라도)", text: "글", path: "파일 경로", paths: "파일 경로(쉼표로 여러 개)" };
  var STATES = { running: "도는 중", done: "끝남", held: "비교 보류", stopped: "중지됨" };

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
  function field(tag, value, label) {
    var f = el(tag, "cmp-input"); f.value = value || ""; f.setAttribute("aria-label", label); f.placeholder = label;
    if (tag === "textarea") f.rows = 3;
    return f;
  }
  function typeSelect(types, value) {
    var s = el("select", "cmp-input"); s.setAttribute("aria-label", "유형");
    var none = el("option", "", "유형 고르기"); none.value = "0"; s.appendChild(none);
    types.forEach(function (t) { var o = el("option", "", t.name); o.value = String(t.type_id); s.appendChild(o); });
    s.value = String(value || 0);
    return s;
  }
  function checkValue(check, key) {
    if (key === "any") return (check.any || []).join("|");
    if (key === "paths") return (check.paths || []).join(", ");
    return check[key] || "";
  }
  // 검사 목록 편집기. read()가 서버에 보낼 모양을 만든다.
  function checkEditor(checks) {
    var box = el("div", "cmp-checks"), rows = [];
    var list = el("div", ""); box.appendChild(el("div", "hint", "통과 판정 기준(모두 통과해야 통과)")); box.appendChild(list);
    function add(check) {
      var row = el("div", "cmp-check"), inputs = {};
      var kind = el("select", "cmp-input"); kind.setAttribute("aria-label", "검사 종류");
      KINDS.forEach(function (k) { var o = el("option", "", k[1]); o.value = k[0]; kind.appendChild(o); });
      kind.value = check.kind;
      var values = el("div", "");
      function draw(source) {
        values.textContent = ""; inputs = {};
        KINDS.filter(function (k) { return k[0] === kind.value; })[0][2].forEach(function (key) {
          inputs[key] = field("input", checkValue(source, key), HINTS[key]); values.appendChild(inputs[key]);
        });
      }
      kind.onchange = function () { draw({}); };
      draw(check);
      var entry = { read: function () {
        var out = { kind: kind.value };
        Object.keys(inputs).forEach(function (key) {
          var v = inputs[key].value;
          if (key === "any") out.any = v.split("|").map(function (x) { return x.trim(); }).filter(Boolean);
          else if (key === "paths") out.paths = v.split(",").map(function (x) { return x.trim(); }).filter(Boolean);
          else out[key] = v;
        });
        return out;
      } };
      row.appendChild(kind); row.appendChild(values);
      row.appendChild(button("검사 빼기", function () { rows.splice(rows.indexOf(entry), 1); row.remove(); }));
      rows.push(entry); list.appendChild(row);
    }
    checks.forEach(add);
    box.appendChild(button("검사 더하기", function () { add({ kind: "answer_has", any: [] }); }));
    return { node: box, read: function () { return rows.map(function (r) { return r.read(); }); } };
  }

  function draftForm(draft, types, h) {
    var form = el("div", "skill-row");
    var title = field("input", draft.title, "문제 이름"), type = typeSelect(types, draft.type_id);
    var text = field("textarea", draft.text, "문제 글");
    form.appendChild(title); form.appendChild(type); form.appendChild(text);
    var picks = [];
    if (draft.files.length) form.appendChild(el("div", "hint", "담을 파일(작업 직전 내용)"));
    draft.files.forEach(function (f) {
      var label = el("label", "cmp-file"), box = el("input"); box.type = "checkbox";
      box.checked = f.ok; box.disabled = !f.ok;
      label.appendChild(box);
      label.appendChild(el("span", "", f.path + (f.ok ? (f.changed ? " · 고친 파일" : "") : " · 담지 않음: " + f.why)));
      form.appendChild(label);
      if (f.ok) picks.push({ box: box, path: f.path });
    });
    var more = field("input", "", "더 담을 파일 경로(쉼표로 여러 개)"); form.appendChild(more);
    var checks = checkEditor(draft.checks); form.appendChild(checks.node);
    form.appendChild(button("문제로 담기", function () {
      var files = picks.filter(function (p) { return p.box.checked; }).map(function (p) { return p.path; })
        .concat(more.value.split(",").map(function (x) { return x.trim(); }).filter(Boolean));
      h.act({ op: "add", run_id: draft.run_id, title: title.value, type_id: Number(type.value), text: text.value,
        files: files, checks: checks.read() });
    }));
    form.appendChild(button("닫기", function () { form.remove(); }));
    return form;
  }

  function previewCard(p, h) {
    var card = el("div", "skill-row");
    card.appendChild(el("div", "set-name", p.type + " 비교를 실행할까요?"));
    card.appendChild(el("div", "hint", "문제 " + p.problems + "개를 전후 " + p.trials + "번씩, 나아졌을 때만 다른 방법 " +
      p.others + "개를 더 돌려요(다른 방법은 고른 뒤 바꾸기 전도 새로 3번 돌려요). 모두 최대 " + p.max_runs + "번이에요."));
    card.appendChild(el("div", "hint", p.notice));
    card.appendChild(el("div", "hint", "비용 상한: 이번 $" + p.run_limit_usd + ", 이번 달 $" + p.month_limit_usd +
      "(지금까지 $" + p.month_spent_usd + "). 하루 예산도 함께 적용돼요."));
    card.appendChild(el("div", "hint", "임시 복사본의 파일은 묻지 않고 고칩니다. 그 밖의 승인이 필요한 일은 모두 거절해요."));
    card.appendChild(el("div", "hint", "임시 폴더와 잠근 실행 환경에서 돌지만 완전한 샌드박스는 아니에요. 문제 코드와 모델이 쓴 시험 코드가 이 컴퓨터에서 실행돼요."));
    if (p.blocked) card.appendChild(el("div", "blocked", p.blocked));
    var go = button("이대로 실행", function () { h.act({ op: "run", kind: p.kind, ref: p.ref }); });
    go.disabled = !!p.blocked;
    card.appendChild(go);
    card.appendChild(button("취소", function () { card.remove(); }));
    return card;
  }

  function runCard(run) {
    var card = el("div", "skill-row"), v = run.verdict;
    var state = run.state === "done" && v ? v.result : (STATES[run.state] || run.state);
    card.appendChild(el("div", "set-name", "#" + run.id + " " + run.type + " · " + state + " · $" + Number(run.cost_usd).toFixed(2)));
    card.appendChild(el("div", "hint", run.date + " · " + run.model + (run.note ? " · " + run.note : "")));
    if (v && run.state !== "running") card.appendChild(el("div", "hint", run.notice));
    if (v && run.state !== "running") card.appendChild(el("div", "hint", "새로 실패 " + v.new_failed.length + " · 해결 " +
      v.fixed.length + " · 계속 실패 " + v.still_failing.length + " · 비용 상한으로 멈춘 것 " + v.cost_stopped));
    [["바꾼 방법", run.problems], ["다른 방법", run.others]].forEach(function (group) {
      group[1].forEach(function (p) {
        var line = group[0] + " · " + p.title + ": 전 " + p.before + "/" + p.before_n + (p.reused ? "(다시 씀)" : "") +
          (p.skipped ? " · 바꾸기 전에 통과하지 못해 뺌" : " → 후 " + p.after + "/" + p.after_n);
        card.appendChild(el("div", "hint", line));
        p.notes.forEach(function (n) { card.appendChild(el("div", "hint cmp-note", n)); });
      });
    });
    return card;
  }

  function section(list, name, open) {
    var box = el("details", "cmp-section"); box.open = !!open; box.dataset.name = name;
    box.appendChild(el("summary", "set-name", name)); list.appendChild(box);
    return box;
  }

  function render(list, r, h) {
    var opened = {};
    Array.prototype.forEach.call(list.querySelectorAll("details.cmp-section"), function (d) { opened[d.dataset.name.split(" (")[0]] = d.open; });
    list.textContent = "";
    if (r.error) { list.textContent = r.error; return; }
    if (!r.enabled) { list.textContent = "설정의 작업 방식에서 '방법 비교'를 켜면 쓸 수 있어요."; return; }
    var limits = r.limits;
    list.appendChild(el("div", "hint", "이번 달 비교 비용 $" + limits.month_spent_usd + " / 상한 $" + limits.month_usd + " (한 번 $" + limits.run_usd + ")"));
    if (r.blocked) list.appendChild(el("div", "blocked", r.blocked));
    var pending = el("div", ""); list.appendChild(pending);
    if (r.running) list.appendChild(button("비교 중지", function () { h.act({ op: "stop" }); }));
    function compare(kind, ref) {
      var b = button("비교 실행", function () {
        h.ask({ op: "preview", kind: kind, ref: ref }, function (x) { pending.textContent = ""; pending.appendChild(previewCard(x.preview, h)); pending.scrollIntoView({ block: "nearest" }); });
      });
      b.disabled = !!(r.blocked || r.running);
      return b;
    }

    var candidates = section(list, "담을 후보 (" + r.candidates.length + ")", opened["담을 후보"]);
    if (!r.candidates.length) candidates.appendChild(el("div", "hint", "\"아쉬워요\"를 준 작업, 막혔다가 풀린 작업, 유형을 바로잡았거나 확인된 작업이 여기 올라와요."));
    r.candidates.forEach(function (c) {
      var line = el("div", "row"); line.appendChild(el("span", "", c.why + " · " + c.title));
      var slot = el("div", "");
      line.appendChild(button("담기", function () {
        h.ask({ op: "draft", run_id: c.run_id }, function (x) { slot.textContent = ""; slot.appendChild(draftForm(x.draft, r.types, h)); });
      }));
      candidates.appendChild(line); candidates.appendChild(slot);
    });

    var problems = section(list, "시험 문제 (" + r.problems.length + "/40)", opened["시험 문제"]);
    r.problems.forEach(function (p) {
      var box = el("details", "skill-row");
      var type = r.types[p.type_id - 1];
      box.appendChild(el("summary", "", type.name + " · " + p.title + " · " + p.edition + "판"));
      var title = field("input", p.title, "문제 이름"), kind = typeSelect(r.types, p.type_id), text = field("textarea", p.text, "문제 글");
      var checks = checkEditor(p.checks);
      box.appendChild(title); box.appendChild(kind); box.appendChild(text);
      box.appendChild(el("div", "hint", "파일 " + p.files.length + "개: " + p.files.join(", ")));
      box.appendChild(checks.node);
      box.appendChild(button("고쳐 저장", function () {
        h.act({ op: "edit", id: p.id, title: title.value, type_id: Number(kind.value), text: text.value, checks: checks.read() });
      }));
      box.appendChild(button("문제 지우기", function () { h.act({ op: "delete", id: p.id }); }));
      problems.appendChild(box);
    });

    var table = section(list, "방법표 한 줄 고치기", opened["방법표 한 줄 고치기"]);
    r.versions.forEach(function (v) {
      var type = r.types[v.type_id - 1], card = el("div", "skill-row");
      card.appendChild(el("div", "set-name", type.name + " · " + (v.state === "applied" ? "적용 중" : "제안")));
      v.cells.forEach(function (c, i) { card.appendChild(el("div", "hint", r.columns[i] + ": " + c)); });
      if (v.state === "proposed") {
        card.appendChild(el("div", "hint", type.name + " 시험 문제 " + type.problems + "개(비교에는 5개)"));
        card.appendChild(compare("method", v.id));
        card.appendChild(button("적용", function () { h.act({ op: "apply", id: v.id }); }));
        card.appendChild(button("버리기", function () { h.act({ op: "reject", id: v.id }); }));
      } else {
        r.watching.filter(function (w) { return w.id === v.id; }).forEach(function (w) {
          card.appendChild(el("div", "hint", (w.runs < w.need ? "지켜보는 중 " : "작업 10건이 모였어요 ") + w.runs + "/" + w.need +
            " · 좋았어요 " + w.good + " · 확인됨 " + w.verified + " · 아쉬워요 " + w.bad + " · 유형 바꿈 " + w.type_changed +
            " · 다시 시킴 " + w.redo + " · 거절 " + w.denied));
        });
        card.appendChild(button("원래대로", function () { h.act({ op: "revert", id: v.id }); }));
      }
      table.appendChild(card);
    });
    var pick = typeSelect(r.types, 0), cells = el("div", "");
    pick.onchange = function () {
      cells.textContent = "";
      var type = r.types[Number(pick.value) - 1];
      if (!type) return;
      var inputs = type.cells.map(function (c, i) {
        cells.appendChild(el("div", "hint", r.columns[i]));
        var input = field("textarea", c, r.columns[i]); cells.appendChild(input); return input;
      });
      cells.appendChild(button("제안으로 올리기", function () {
        h.act({ op: "propose", type_id: type.type_id, cells: inputs.map(function (n) { return n.value; }) });
      }));
    };
    table.appendChild(pick); table.appendChild(cells);

    if (r.suspects.length) {
      var suspects = section(list, "의심 노하우 (" + r.suspects.length + ")", opened["의심 노하우"]);
      suspects.appendChild(el("div", "hint", "넣고 뺀 비교를 해 볼 수 있어요. 자동으로 끄지 않아요."));
      r.suspects.forEach(function (s) {
        var line = el("div", "row"); line.appendChild(el("span", "", s.text)); line.appendChild(compare("knowhow", s.ref));
        suspects.appendChild(line);
      });
    }

    var runs = section(list, "비교 기록 (" + r.runs.length + ")", r.running || opened["비교 기록"]);
    r.runs.forEach(function (run) { runs.appendChild(runCard(run)); });
  }
  root.OhbubaCompare = { render: render };
})(typeof window === "undefined" ? globalThis : window);
