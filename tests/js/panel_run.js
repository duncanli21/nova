// argv: live folder, then {state, confirm, click, toggle, box}. Runs the page's own name.js and drawer.js
// against a small recording DOM whose elements are the ids found in the real index.html, so a
// section the markup lacks is missing here too. Prints the drawer's panel container as a tree, every
// innerHTML write, every request the page made and every confirm it asked.
const fs = require("fs"), vm = require("vm");
const [live, raw] = process.argv.slice(1), opt = JSON.parse(raw);
let restarted = false, polls = 0;
const heads = [];
const writes = [], fetches = [], confirms = [], saved = opt.stored ? { "assistant.access_key": opt.stored } : {};
const textOf = (n) => (n.nodeType === 3 ? n.data : n.textContent);

class Node {
  constructor(tag, id) {
    Object.assign(this, { tag, id: id || "", children: [], className: "", attrs: {}, style: {}, dataset: {},
      hidden: false, listeners: {}, value: "", checked: false, open: true, _text: null, nodeType: 1 });
    this.classList = { toggle() {}, add() {}, remove() {}, contains: () => false };
  }
  set textContent(v) { this._text = String(v); this.children = []; }
  get textContent() { return this._text !== null ? this._text : this.children.map(textOf).join(""); }
  set innerHTML(v) { writes.push({ tag: this.tag, html: String(v) }); this._text = String(v); this.children = []; }
  get innerHTML() { return ""; }
  get firstChild() { return this.children[0] || null; }
  appendChild(c) { this._text = null; c.parent = this; this.children.push(c); return c; }
  replaceChildren(...cs) { this._text = null; this.children = []; cs.forEach((c) => this.appendChild(c)); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  removeAttribute(k) { delete this.attrs[k]; }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  contains() { return false; }
  showModal() { this.open = true; }   // the key dialog
  close() { this.open = false; (this.listeners.close || []).forEach((f) => f()); }
  querySelectorAll() { return []; }
}

const ids = new Map();
for (const m of fs.readFileSync(live + "/index.html", "utf8").matchAll(/\bid="([^"]+)"/g)) ids.set(m[1], new Node("x", m[1]));
const tree = (n) => (n.nodeType === 3 ? { text: n.data } : { tag: n.tag, cls: n.className, open: n.open, text: n._text, kids: n.children.map(tree) });
const walk = (n, fn) => { fn(n); (n.children || []).forEach((c) => walk(c, fn)); };

const box = { console, URLSearchParams, URL, setTimeout: (f, ms) => { if (opt.restart && (ms === 2000 || ms === 1800)) f(); return 0; },
  clearTimeout() {},   // the restart poll runs at once; the 3 s refresh does not loop
  Event: function () {},
  localStorage: { getItem: (k) => (k in saved ? saved[k] : null), setItem: (k, v) => { saved[k] = String(v); }, removeItem: (k) => { delete saved[k]; } }, location: { search: "", href: "http://x/" },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  confirm: (text) => { confirms.push(text); return opt.confirm !== false; },
  fetch: async (url, init) => {
    // access.js asks the server about the key once on load: not a request of the drawer under test.
    // opt.keyed: the key the server wants (none when unset); opt.stored: what the device has saved.
    if (url.startsWith("api/access/")) {
      const given = JSON.parse(init.body).key;
      return { status: given === "" ? (opt.keyed ? 401 : 200) : (given === opt.keyed ? 200 : 401) };
    }
    if (opt.restart && url === "api/state" && restarted && (polls += 1) === 1) throw new Error("down");   // the poll finds it down, then back
    if (url === "api/session/restart") restarted = true;
    heads.push({ url, key: ((init && init.headers) || {})["X-Access-Key"] });   // what the key travels in, kept apart from `fetches`
    fetches.push({ url, method: (init && init.method) || "GET", body: init && init.body ? JSON.parse(init.body) : null });
    const get = !init || init.method === "GET";
    return { ok: get || opt.postOk !== false, status: 200, json: async () => (get ? opt.state : opt.reply || {}) };
  },
  dispatchEvent() {}, addEventListener() {} };
box.document = { title: "", hidden: false, getElementById: (id) => ids.get(id) || new Node("x", id),
  createElement: (tag) => new Node(tag), createTextNode: (data) => ({ nodeType: 3, data }),
  querySelectorAll: () => [], querySelector: () => new Node("x"), addEventListener() {},
  body: new Node("body"), documentElement: new Node("html") };
box.window = box;
vm.createContext(box);
for (const f of ["name.js", "access.js", "drawer.js"]) vm.runInContext(fs.readFileSync(live + "/" + f, "utf8"), box);

const flush = async () => { for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r)); };
(async () => {
  await flush();
  if (opt.dismiss) { (ids.get("keyCancel").listeners.click || []).forEach((f) => f()); await flush(); }   // "Not now" on the key dialog
  const panels = ids.get(opt.box || "dPanels");   // or another drawer list, by its id
  if (opt.toggle) {                       // the user folds a panel, then the 3 s poll redraws
    walk(panels, (n) => { if (n.tag === "details" && n.children[0] && textOf(n.children[0]) === opt.toggle) { n.open = false; (n.listeners.toggle || []).forEach((f) => f()); } });
    await box.novaDrawer.refresh();
    await flush();
  }
  if (opt.click) {
    let target = null;
    walk(panels, (n) => {
      if (n.nodeType === 1 && n.className.includes("d-item") && textOf(n.children[0]).startsWith(opt.click.row)) {
        walk(n, (b) => { if (b.tag === "button" && textOf(b) === opt.click.label) target = b; });
      }
    });
    if (!target) throw new Error("no such button");
    await target.onclick();
    await flush();
  }
  if (opt.restart) { await ids.get("dRestart").onclick(); await flush(); }
  const note = ids.get("dNote");
  const keyBtn = ids.get("dKey");
  console.log(JSON.stringify({ panels: tree(panels), writes, fetches, heads, confirms, note: note.hidden ? "" : note.textContent,
    keyButton: { hidden: keyBtn.hidden, text: keyBtn.textContent }, saved }));
})();
