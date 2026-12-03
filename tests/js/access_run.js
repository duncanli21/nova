// argv: live folder, then {search, stored, session (this tab's storage), open, accepts, down, steps}. Runs the page's own access.js against
// a recording DOM built from the ids of the real index.html. The fake server says `open` (no key needed) to an
// empty key, and 200 only to the key in `accepts` (429 for a key in `wait`); `down` makes every request fail.
// steps: {submit: text, remember: bool} | {cancel: true} | {forget: true} | {ask: true}.
// Prints what the page kept, asked and changed.
const fs = require("fs"), vm = require("vm");
const [live, raw] = process.argv.slice(1), opt = JSON.parse(raw);
const saved = opt.stored ? { "assistant.access_key": opt.stored } : {}, session = { ...(opt.session || {}) }, replaced = [], fetches = [];
let shown = 0;

class Node {
  constructor(id) { Object.assign(this, { id, value: "", checked: false, textContent: "", open: false, listeners: {} }); }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  fire(type, ev) { return Promise.all((this.listeners[type] || []).map((fn) => fn(ev || {}))); }
  showModal() { this.open = true; shown += 1; }
  close() { if (this.open) { this.open = false; this.fire("close"); } }
}
const ids = new Map();
for (const m of fs.readFileSync(live + "/index.html", "utf8").matchAll(/\bid="([^"]+)"/g)) ids.set(m[1], new Node(m[1]));
ids.get("keyRemember").checked = true;   // as the markup ships it

const box = { console, URL, JSON, Promise, location: { href: "http://x/live/" + (opt.search || "") },
  history: { replaceState: (_s, _t, url) => replaced.push(url) },
  localStorage: { getItem: (k) => (k in saved ? saved[k] : null), setItem: (k, v) => { saved[k] = String(v); }, removeItem: (k) => { delete saved[k]; } },
  sessionStorage: { getItem: (k) => (k in session ? session[k] : null), setItem: (k, v) => { session[k] = String(v); }, removeItem: (k) => { delete session[k]; } },
  fetch: async (url, init) => {
    const given = JSON.parse(init.body).key;
    fetches.push({ url, given });
    if (opt.down) throw new Error("offline");
    const status = given === "" ? (opt.open ? 200 : 401) : given === opt.wait ? 429 : (given === opt.accepts ? 200 : 401);
    return { status };
  } };
box.document = { getElementById: (id) => ids.get(id) };
box.window = box;
vm.createContext(box);
vm.runInContext(fs.readFileSync(live + "/access.js", "utf8"), box);

const flush = async () => { for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r)); };
(async () => {
  let ready = false;
  box.NOVA_KEY.ready.then(() => { ready = true; });
  let changes = 0;
  box.NOVA_KEY.onChange(() => { changes += 1; });
  await flush();
  const dialog = ids.get("keyDialog"), after = [];
  for (const s of opt.steps || []) {
    if ("submit" in s) {
      ids.get("keyInput").value = s.submit; ids.get("keyRemember").checked = s.remember !== false;
      await ids.get("keyForm").fire("submit", { preventDefault() {} });
    } else if (s.cancel) await ids.get("keyCancel").fire("click");
    else if (s.forget) box.NOVA_KEY.forget();
    else if (s.ask) box.NOVA_KEY.ask();
    await flush();
    after.push({ error: ids.get("keyError").textContent, dialogOpen: dialog.open });
  }
  console.log(JSON.stringify({ key: box.NOVA_KEY.get(), has: box.NOVA_KEY.has(), needed: box.NOVA_KEY.needed(), ready, changes,
    dialogOpen: dialog.open, error: ids.get("keyError").textContent, inputValue: ids.get("keyInput").value,
    storage: saved, session, shown, replaced, fetches, after }));
})();
