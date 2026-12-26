// 작업카드 단계 2 화면 시험용 아주 작은 가짜 DOM(시험 전용, 제품 코드 아님).
// index.html의 id 요소를 만들고 workbench.js를 그대로 돌려 실행 오류와 누름 → 서버 요청을 확인한다.
// 실제 그리기(배치·색)는 보지 못한다. 그것은 사람이 브라우저에서 확인한다.
"use strict";
const fs = require("fs");
const path = require("path");

function boot(staticDir, opts) {
  const ids = {};
  const posts = [];
  const store = {};
  let poll = null;
  const doc = { activeElement: null, hidden: false, listeners: {} };

  function match(el, sel) {
    return sel.split(/,(?=(?:[^']*'[^']*')*[^']*$)/).some(function (part) {
      part = part.trim();
      let m;
      if ((m = part.match(/^\[data-([\w-]+)\]$/))) return m[1] in el.dataset;
      if ((m = part.match(/^\[data-([\w-]+)='([^']*)'\]$/))) return el.dataset[m[1]] === m[2];
      if ((m = part.match(/^#([\w-]+)$/))) return el.attrs.id === m[1];
      if ((m = part.match(/^\.([\w-]+)$/))) return el.classList.contains(m[1]);
      if ((m = part.match(/^([a-z]+)\.([\w-]+)$/i))) return el.tagName === m[1].toUpperCase() && el.classList.contains(m[2]);
      if ((m = part.match(/^([a-z]+)$/i))) return el.tagName === m[1].toUpperCase();
      throw new Error("가짜 DOM이 모르는 선택자: " + part);
    });
  }

  class El {
    constructor(tag) {
      this.tagName = tag.toUpperCase(); this.children = []; this.attrs = {}; this.listeners = {};
      this.style = { setProperty(k, v) { this[k] = v; }, removeProperty(k) { delete this[k]; } };
      this.hidden = false; this._text = ""; this.value = ""; this.dataset = {}; this.parentNode = null;
      this.disabled = false; this.checked = false; this.open = false;
      const cls = new Set();
      this.classList = {
        add: (...c) => c.forEach((x) => cls.add(x)), remove: (...c) => c.forEach((x) => cls.delete(x)),
        toggle: (c, on) => { if (on === undefined) on = !cls.has(c); if (on) cls.add(c); else cls.delete(c); return on; },
        contains: (c) => cls.has(c),
      };
      Object.defineProperty(this, "className", {
        get: () => [...cls].join(" "),
        set: (v) => { cls.clear(); String(v).split(/\s+/).filter(Boolean).forEach((x) => cls.add(x)); },
      });
    }
    appendChild(c) { if (c.parentNode) c.parentNode.removeChild(c); this.children.push(c); c.parentNode = this; return c; }
    append(...cs) { cs.forEach((c) => this.appendChild(typeof c === "string" ? doc.createTextNode(c) : c)); }
    replaceWith(c) {
      const p = this.parentNode; if (!p) return;
      p.children[p.children.indexOf(this)] = c; c.parentNode = p; this.parentNode = null;
    }
    insertBefore(c) { return this.appendChild(c); }
    removeChild(c) { this.children = this.children.filter((x) => x !== c); c.parentNode = null; return c; }
    remove() { if (this.parentNode) this.parentNode.removeChild(this); }
    replaceChildren(...cs) { this.children.forEach((c) => { c.parentNode = null; }); this.children = []; this.append(...cs); }
    setAttribute(k, v) {
      this.attrs[k] = String(v);
      if (k === "id") ids[v] = this;
      if (k.startsWith("data-")) this.dataset[k.slice(5)] = String(v);
    }
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
    removeAttribute(k) { delete this.attrs[k]; }
    hasAttribute(k) { return k in this.attrs; }
    addEventListener(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); }
    removeEventListener() {}
    fire(ev, extra) {
      const e = Object.assign({ preventDefault() {}, stopPropagation() {}, target: this, key: "" }, extra || {});
      (this.listeners[ev] || []).forEach((fn) => fn(e));
    }
    focus() { doc.activeElement = this; }
    blur() { if (doc.activeElement === this) doc.activeElement = null; }
    select() {}
    click() { this.fire("click"); }
    querySelectorAll(s) { const out = []; const walk = (n) => n.children.forEach((c) => { if (match(c, s)) out.push(c); walk(c); }); walk(this); return out; }
    querySelector(s) { return this.querySelectorAll(s)[0] || null; }
    closest(s) { let n = this; while (n && n.tagName) { if (match(n, s)) return n; n = n.parentNode; } return null; }
    contains(n) { while (n) { if (n === this) return true; n = n.parentNode; } return false; }
    scrollIntoView() {}
    setSelectionRange() {}
    getBoundingClientRect() { return { top: 0, left: 0, width: 100, height: 100 }; }
    get textContent() { return this._text + this.children.map((c) => c.textContent).join(""); }
    set textContent(v) { this._text = String(v); this.children = []; }
    get childNodes() { return this.children; }
    get firstChild() { return this.children[0] || null; }
    get lastChild() { return this.children[this.children.length - 1] || null; }
    set innerHTML(v) { throw new Error("innerHTML을 쓰면 안 됩니다"); }
  }

  doc.createElement = (t) => new El(t);
  doc.createElementNS = (ns, t) => new El(t);
  doc.createTextNode = (t) => { const e = new El("#text"); e._text = String(t); return e; };
  doc.getElementById = (id) => ids[id] || null;
  doc.addEventListener = (ev, fn) => { (doc.listeners[ev] = doc.listeners[ev] || []).push(fn); };
  doc.body = new El("body");
  doc.querySelectorAll = (s) => doc.body.querySelectorAll(s);
  doc.querySelector = (s) => doc.body.querySelector(s);

  const html = fs.readFileSync(path.join(staticDir, "index.html"), "utf8");
  for (const m of html.matchAll(/<(\w+)([^>]*?)\sid="([\w-]+)"([^>]*)>/g)) {
    const e = new El(m[1]);
    e.setAttribute("id", m[3]);
    if (/\shidden\b/.test(m[2] + m[4])) e.hidden = true;
    doc.body.appendChild(e);
  }
  for (const m of html.matchAll(/<button[^>]*data-f="(\w*)"[^>]*>/g)) {
    const b = new El("button"); b.dataset.f = m[1]; ids["wc-filter"].appendChild(b);
  }

  const state = opts.state;
  const win = {
    matchMedia: () => ({ matches: !!opts.narrow, addEventListener() {}, addListener() {} }),
    addEventListener: (ev, fn) => doc.addEventListener(ev, fn),
    WorkcardLogic: require(path.join(staticDir, "workcard_logic.js")),
  };
  const fetchFn = (url, o) => {
    if (o && o.method === "POST") posts.push(JSON.parse(o.body));
    let body = url === "/api/connections" ? { csrf: "csrf-1" } : JSON.parse(JSON.stringify(state));
    if (url.indexOf("/api/conversations") === 0) body = { items: state.__chats || [] };  // 사이드바 기록 목록
    if (o && o.method === "POST" && state.__reject) body = { error: state.__reject };  // 서버가 거절한 쓰기
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
  };
  const ls = { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); } };
  const src = fs.readFileSync(path.join(staticDir, "workbench.js"), "utf8");
  const run = new Function("window", "document", "localStorage", "fetch", "navigator", "setInterval", "clearInterval", src);
  run(win, doc, ls, fetchFn, { platform: "Linux" }, (fn) => { poll = fn; return 1; }, () => {});

  function find(root, pred, out) {
    out = out || [];
    root.children.forEach((c) => { if (pred(c)) out.push(c); find(c, pred, out); });
    return out;
  }
  return {
    ids, doc, posts, store, state, win,
    poll: () => poll && poll(),
    find: (pred, root) => find(root || doc.body, pred),
    byClass: (c, root) => find(root || doc.body, (n) => n.classList.contains(c)),
    buttons: (text, root) => find(root || doc.body, (n) => n.tagName === "BUTTON" && n.textContent.trim() === text),
    key: (key, extra) => (doc.listeners.keydown || []).forEach((fn) => fn(Object.assign({ key: key, preventDefault() {}, target: doc.body }, extra || {}))),
    tick: () => new Promise((r) => setTimeout(r, 30)),
  };
}

module.exports = { boot };
