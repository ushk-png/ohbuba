// 작업카드 화면의 순수 계산(작업카드 단계 2, Rev 2.57). DOM을 쓰지 않아 브라우저와 시험(node)에서 같이 쓴다.
// 브리핑·지금 할 일·정렬·필터를 코드가 카드 필드에서 조립한다(모델 호출 없음).
(function (root) {
  "use strict";
  var NOW_MAX = 7;  // "지금 할 일" 줄 수 상한
  var DONE_FOLD = 8;  // 끝낸 일이 이보다 많으면 상세에 [접기/펴기]를 둔다
  var SIMILAR_MIN = 3;  // "비슷한 카드" 칩을 붙이는 최소 점수(제목 낱말 하나가 겹치면 3점)
  var COUNT_LABELS = [["done", "한 일"], ["todo", "할 일"], ["blocked", "막힘"], ["suggested", "완료로 보임"], ["next", "다음 한 걸음"]];

  function active(t) { return !t.trashed_at && t.status !== "done"; }
  function items(t) { return Array.isArray(t.checklist) ? t.checklist : []; }
  function isDone(c) { return c.state ? c.state === "done" : !!c.checked; }

  function progress(t) {
    var xs = items(t), done = xs.filter(isDone).length;
    return { done: done, total: xs.length, text: xs.length ? done + "/" + xs.length : "" };
  }
  function shownItems(t, folded) {  // 상세의 할 일 줄: 저장 순서 그대로의 번호(인덱스). 접으면 끝낸 일만 뺀다
    var xs = items(t), fold = folded && progress(t).done > DONE_FOLD;
    return xs.map(function (c, i) { return i; }).filter(function (i) { return !(fold && isDone(xs[i])); });
  }
  function allChecked(t) { var p = progress(t); return p.total > 0 && p.done === p.total; }
  function nextIndex(t) {  // 지정된 항목이 열려 있으면 그것, 아니면 첫 미완료 항목(서버 next_step_index와 같다)
    var xs = items(t), n = t.next_step;
    if (typeof n === "number" && n >= 0 && n < xs.length && !isDone(xs[n])) return n;
    for (var i = 0; i < xs.length; i++) if (!isDone(xs[i])) return i;
    return null;
  }
  function isBlocked(t) { return active(t) && Array.isArray(t.blocked) && t.blocked.length > 0; }
  function statusKey(t) {  // 화면의 상태: 완료 > 막힘 > 기다림·진행 중·할 일
    if (t.status === "done") return "done";
    if (isBlocked(t)) return "blocked";
    return t.status || "todo";
  }
  function rank(t) { return isBlocked(t) ? 0 : t.status === "waiting" ? 1 : 2; }
  function sortCards(list) {  // 막힘·기다림 먼저, 그다음 최근 갱신
    return list.slice().sort(function (a, b) {
      return rank(a) - rank(b) || (b.updated_at || 0) - (a.updated_at || 0);
    });
  }
  function matches(t, q) {
    if (!q) return true;
    q = q.toLowerCase();
    var hay = [t.title, t.topic, t.summary].concat(items(t).map(function (c) { return c.text; })).join(" ").toLowerCase();
    return hay.indexOf(q) !== -1;
  }
  function filterCards(tasks, opts) {  // opts: {status: ""|doing|blocked|waiting|todo|done, query, trash}
    opts = opts || {};
    return sortCards(tasks.filter(function (t) {
      if (!!t.trashed_at !== !!opts.trash) return false;
      if (!opts.trash && opts.status) {
        if (statusKey(t) !== opts.status) return false;  // 화면에 보이는 상태(묶음 제목)와 같은 기준
      } else if (!opts.trash && t.status === "done") return false;  // 기본 목록에서 완료 카드는 보관함(완료 필터)으로
      return matches(t, opts.query || "");
    }));
  }
  function nowList(tasks, max) {  // 진행 중인 모든 카드의 다음 한 걸음(최대 7)
    var out = [];
    sortCards(tasks.filter(active)).forEach(function (t) {
      var i = nextIndex(t);
      if (i !== null) out.push({ id: t.id, title: t.title, index: i, text: items(t)[i].text, external: !!items(t)[i].external });
    });
    return out.slice(0, max || NOW_MAX);
  }
  function doneLines(t) {  // 지금까지 한 일: 한 일 기록과 2단계 AI 메모(외부 표시 유지)를 시간순으로
    var notes = [];
    (t.ai_notes || []).forEach(function (n, i) {  // kind·index는 [채택] 버튼이 서버에 줄을 가리킬 때 쓴다
      if (n && n.text) notes.push({ at: n.at || 0, by: "ai", text: n.text, external_text: !!n.external_text, legacy: true, kind: "ai_notes", index: i });
    });
    var logs = (t.log || []).map(function (e, i) { return Object.assign({}, e, { kind: "log", index: i }); });
    return logs.concat(notes).sort(function (a, b) { return (a.at || 0) - (b.at || 0); });
  }
  function dayStart(sec) { var d = new Date(sec * 1000); d.setHours(0, 0, 0, 0); return d.getTime() / 1000; }
  function dayKey(sec) {
    var d = new Date(sec * 1000);
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
  }
  function todayBriefing(tasks, nowSec) {  // 오늘 브리핑: 어제 한 일, 오늘 이어갈 일, 막힌 것
    var today = dayStart(nowSec), yesterday = today - 86400, out = { yesterday: [], today: [], blocked: [] };
    tasks.filter(function (t) { return !t.trashed_at; }).forEach(function (t) {
      doneLines(t).forEach(function (e) {
        if (e.at >= yesterday && e.at < today) out.yesterday.push({ title: t.title, text: e.text, external: !!e.external_text });
      });
      if (isBlocked(t)) {
        var b = t.blocked[t.blocked.length - 1];
        out.blocked.push({ title: t.title, text: b.text, external: !!b.external_text });
      }
    });
    out.today = nowList(tasks, 3);
    return out;
  }
  function relTime(ts, nowSec) {
    if (!ts) return "";
    var s = Math.max(0, Math.round(nowSec - ts));
    if (s < 60) return "방금";
    if (s < 3600) return Math.floor(s / 60) + "분 전";
    if (s < 86400) return Math.floor(s / 3600) + "시간 전";
    return Math.floor(s / 86400) + "일 전";
  }
  function splitLines(text) {  // 줄바꿈이 있는 글을 여러 항목으로(빈 줄, 앞의 - • * 표시는 버린다)
    return String(text || "").split(/\r?\n/).map(function (s) { return s.trim().replace(/^[-•*]\s*/, "").trim(); })
      .filter(function (s) { return s.length > 0; });
  }
  function linkedCard(tasks, cid) {  // 이 대화에 연결된 카드(여럿이면 가장 최근에 갱신된 것)
    if (!cid) return null;
    var xs = tasks.filter(function (t) {
      return active(t) && ((t.links || {}).conversations || []).some(function (e) { return e.value === cid; });
    });
    return xs.length ? sortByUpdated(xs)[0] : null;
  }
  function sortByUpdated(xs) { return xs.slice().sort(function (a, b) { return (b.updated_at || 0) - (a.updated_at || 0); }); }
  function words(text) {  // 두 글자 이상 낱말(서버 _tokens_of와 같은 규칙)
    var out = {};
    (String(text || "").toLowerCase().match(/[0-9a-z가-힣_]+/g) || []).forEach(function (w) { if (w.length >= 2) out[w] = true; });
    return out;
  }
  function overlap(a, b) { return Object.keys(a).filter(function (w) { return b[w]; }).length; }
  function similarCard(tasks, card) {  // 붙여 넣기로 만든 카드와 비슷한 진행 중 카드(제목 낱말 3점, 그 밖 1점). 없으면 null
    if (!card || card.source !== "external" || !active(card)) return null;
    var mineTitle = words(card.title), mineAll = words([card.title, card.summary].concat(items(card).map(function (c) { return c.text; })).join(" "));
    var best = null;
    tasks.forEach(function (t) {
      if (t.id === card.id || !active(t)) return;
      var other = words([t.topic, t.summary].concat(items(t).map(function (c) { return c.text; })).join(" "));
      var score = overlap(mineTitle, words(t.title)) * 3 + overlap(mineAll, other);
      if (score >= SIMILAR_MIN && (!best || score > best.score || score === best.score && (t.updated_at || 0) > (best.updated_at || 0))) {
        best = { id: t.id, title: t.title, score: score, updated_at: t.updated_at || 0 };
      }
    });
    return best;
  }
  function changeText(change, title) {
    if (change.kind === "create") return "작업카드를 만들었어요: " + title;
    if (change.kind === "merge") return "카드를 합쳤어요: " + (change.from_title || "");
    var c = change.counts || {};
    var parts = COUNT_LABELS.filter(function (p) { return c[p[0]]; }).map(function (p) { return p[1] + " " + c[p[0]]; });
    return "카드 갱신: " + (parts.join(", ") || title);
  }
  function groupDone(lines) {  // 같은 때(한 번의 기록)에 AI가 적은 줄은 한 줄로 묶는다. 외부 글은 [채택]이 줄마다라 그대로 둔다
    var out = [];
    lines.forEach(function (e) {
      var last = out[out.length - 1];
      if (last && e.by === "ai" && last.by === "ai" && e.at && e.at === last.at && e.kind === last.kind
          && !e.external_text && !last.external_text) last.text += " · " + e.text;
      else out.push(Object.assign({}, e));
    });
    return out;
  }
  var CHANGE_TEXT = 30;
  function cut(text) { text = String(text || ""); return text.length > CHANGE_TEXT ? text.slice(0, CHANGE_TEXT - 1) + "…" : text; }
  function findLine(task, key, id) { return (task[key] || []).filter(function (x) { return x.id === id; })[0]; }
  // "AI가 바꾼 것"에 보이는 종류: 끝낸 일·새 할 일·막힘·완료로 보임(과 합치기). 만든 일과 다음 한 걸음만 옮긴 묶음은 숨긴다(저장은 그대로)
  var SUMMARY = [["todo", "할 일 ", "개 추가"], ["done", "", "개 끝냄"], ["blocked", "막힘 ", "개"], ["suggested", "", "개 완료로 보임"]];
  function shownChanges(task) {
    return (task.changes || []).filter(function (c) {
      return c.kind === "merge" || (c.kind !== "create" && SUMMARY.some(function (p) { return (c.counts || {})[p[0]]; }));
    });
  }
  function changeSummary(change) {  // 한 번의 기록을 한 줄로
    if (change.kind === "merge") return "카드를 합침 “" + cut(change.from_title) + "”";
    var c = change.counts || {};
    return SUMMARY.filter(function (p) { return c[p[0]]; }).map(function (p) { return p[1] + c[p[0]] + p[2]; }).join(" · ");
  }
  function changeDetail(change, task) {  // 펼치면 보이는 줄: 변경 묶음이 가진 줄 번호로 지금 카드의 글을 찾는다(저장 형식 그대로)
    var out = [], added = change.added || {};
    function push(label, e) { out.push(label + " “" + cut(e.text) + "”" + (e.external || e.external_text ? " (외부)" : "")); }
    [["checklist", "할 일 추가"], ["log", "한 일 추가"], ["blocked", "막힘 추가"]].forEach(function (p) {
      (added[p[0]] || []).forEach(function (id) { var e = findLine(task, p[0], id); if (e) push(p[1], e); });
    });
    (change.suggested || []).forEach(function (s) { var e = findLine(task, "checklist", s.id); if (e) push("완료로 보임", e); });
    return out;
  }
  function undoPreview(change, task) {  // 되돌리면 사라지는 것 한 줄. 규칙은 서버 _undo와 같다(체크했거나 고친 할 일은 남는다)
    if (change.kind === "merge") return "되돌리면 합쳐 온 줄이 지워지고 “" + cut(change.from_title) + "” 카드가 다시 나와요";
    var added = change.added || {}, gone = [], kept = 0;
    ["checklist", "log", "blocked"].forEach(function (key) {
      (added[key] || []).forEach(function (id) {
        var e = findLine(task, key, id);
        if (!e) return;
        if (key === "checklist" && (isDone(e) || e.by === "user")) kept += 1; else gone.push(e);
      });
    });
    var marks = (change.suggested || []).map(function (s) { return findLine(task, "checklist", s.id); })
      .filter(function (e) { return e && e.state === "suggested_done"; });
    function names(xs) { return "‘" + cut(xs[0].text) + "’" + (xs.length > 1 ? " 외 " + (xs.length - 1) + "줄" : " 줄"); }
    var parts = [];
    if (gone.length) parts.push(names(gone) + "이 지워" + (marks.length ? "지고" : "져요"));
    if (marks.length) parts.push(names(marks) + "의 완료로 보임 표시가 없어져요");
    var text = parts.length ? "되돌리면 " + parts.join(", ") : "되돌려도 지워지는 줄이 없어요";
    return kept ? text + " (체크했거나 고친 할 일은 남아요)" : text;
  }
  function newChanges(tasks, seenAt) {  // 아직 알리지 않은 AI 변경 묶음(되돌린 것·사용자의 합치기는 빼고 시간순)
    var out = [];
    tasks.forEach(function (t) {
      (t.changes || []).forEach(function (c) {
        if ((c.at || 0) > seenAt && !c.undone_at && c.by !== "user") out.push({ taskId: t.id, title: t.title, change: c, text: changeText(c, t.title) });
      });
    });
    return out.sort(function (a, b) { return (a.change.at || 0) - (b.change.at || 0); });
  }
  function latestChangeAt(tasks) {
    var m = 0;
    tasks.forEach(function (t) { (t.changes || []).forEach(function (c) { if ((c.at || 0) > m) m = c.at; }); });
    return m;
  }

  // 목록 묶음(작업창 개선): 저장 형식은 그대로 두고 지금 필드에서 계산한다. 완료 > 막힘 > 진행 중 > 나머지(할 일·기다림)
  var GROUPS = [["attention", "내 확인 필요"], ["doing", "진행 중"], ["later", "나중에"], ["done", "끝남"]];
  function groupKey(t) {
    if (t.status === "done") return "done";
    if (isBlocked(t)) return "attention";  // 기다림·할 일이어도 막힌 것이 있으면 내가 봐야 한다
    return t.status === "doing" ? "doing" : "later";
  }
  function groupCards(tasks) {  // 휴지통 카드는 뺀다. 묶음 안은 최근 갱신 순
    var out = { attention: [], doing: [], later: [], done: [] };
    sortByUpdated(tasks.filter(function (t) { return !t.trashed_at; })).forEach(function (t) { out[groupKey(t)].push(t); });
    return out;
  }
  function cardLine(t) {  // 목록 카드의 한 줄 설명. 끝난 카드는 빈 글(화면이 "끝남 · 언제"를 쓴다)
    var key = statusKey(t), i = nextIndex(t);
    if (key === "done") return "";
    if (key === "blocked") return "막힘 · " + t.blocked[t.blocked.length - 1].text;
    if (key === "doing") return i === null ? "진행 중" : "다음 · " + items(t)[i].text;
    if (key === "waiting") return "기다리는 중" + (t.waiting_for ? " · " + t.waiting_for : "");
    return "할 일" + (t.topic ? " · " + t.topic : "");
  }

  var L = {
    NOW_MAX: NOW_MAX, DONE_FOLD: DONE_FOLD, shownItems: shownItems, active: active, progress: progress, allChecked: allChecked, nextIndex: nextIndex,
    isBlocked: isBlocked, statusKey: statusKey, sortCards: sortCards, filterCards: filterCards, nowList: nowList,
    doneLines: doneLines, groupDone: groupDone, shownChanges: shownChanges, changeSummary: changeSummary, changeDetail: changeDetail, undoPreview: undoPreview, dayKey: dayKey, todayBriefing: todayBriefing, relTime: relTime, splitLines: splitLines,
    linkedCard: linkedCard, changeText: changeText, newChanges: newChanges, latestChangeAt: latestChangeAt,
    similarCard: similarCard, SIMILAR_MIN: SIMILAR_MIN,
    GROUPS: GROUPS, groupKey: groupKey, groupCards: groupCards, cardLine: cardLine,
  };
  if (typeof module !== "undefined" && module.exports) module.exports = L;
  else root.WorkcardLogic = L;
})(this);
