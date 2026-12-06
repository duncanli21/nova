// argv: live folder, then {routes, keyed, stored, saved, steps, show}. Runs the page's own name.js,
// access.js, live.js and drawer.js on a recording DOM whose elements are the ids (and tags) of the
// real index.html, with a fake server: `routes` maps "METHOD path" (or "path" for GET) to
// {status, body}; access.js's key check follows `keyed` (the server's key, none: an open server).
// Steps: {dismiss} (the key dialog's "Not now"), {open}, {click: id}, {change: id, value | checked}, {key: code}, {msg}, {start}, {js},
// {route: {...}} (the server answers differently from now on), {release: n} (a route with `gate` holds its answer until then;
// n counts the held requests), {wait}. Prints every request (url,
// method, body, the X-Access-Key header), what went over the voice websocket, and a view of the
// ids in `show`.
const fs = require("fs"), vm = require("vm");
const [live, raw] = process.argv.slice(1), opt = JSON.parse(raw);
const routes = { ...(opt.routes || {}) };
const requests = [], wsSent = [], wsUrls = [], confirms = [], gates = [], timers = [];
const store = { ...(opt.saved || {}), ...(opt.stored ? { "assistant.access_key": opt.stored } : {}) };
const docListeners = {};

const stand = () => new Proxy(function () {}, {
  get: (t, k) => (k === Symbol.toPrimitive ? () => "" : k === "then" ? undefined : stand()),
  apply: () => stand(), construct: () => stand(), set: () => true,
});

class Node {
  constructor(tag, id) {
    Object.assign(this, { tag, id: id || "", children: [], className: "", attrs: {}, style: { setProperty() {} },
      dataset: {}, hidden: false, disabled: false, indeterminate: false, checked: false, open: false,
      listeners: {}, _text: null, _value: null, nodeType: 1, type: "", title: "" });
    const cls = new Set();
    this.classList = { toggle: (c, on) => ((on === undefined ? !cls.has(c) : on) ? cls.add(c) : cls.delete(c)),
      add: (c) => cls.add(c), remove: (c) => cls.delete(c), contains: (c) => cls.has(c), list: cls };
  }
  set textContent(v) { this._text = String(v); this.children = []; }
  get textContent() { return this._text !== null ? this._text : this.children.map((c) => c.textContent).join(""); }
  set innerHTML(v) { throw new Error("innerHTML written on " + (this.id || this.tag)); }
  get innerHTML() { return ""; }
  get value() {
    if (this.tag === "option") return this._value === null ? this.textContent : this._value;   // as a browser's option
    if (this.tag !== "select") return this._value || "";
    const o = this.children.find((c) => c.selected) || this.children[0];
    return o ? o.value : "";
  }
  set value(v) {
    if (this.tag !== "select") { this._value = String(v); return; }
    this.children.forEach((c) => { c.selected = c.value === String(v); });
  }
  get options() { return this.children; }
  get firstChild() { return this.children[0] || null; }
  appendChild(c) { this._text = null; c.parent = this; this.children.push(c); return c; }
  append(...cs) { cs.forEach((c) => this.appendChild(typeof c === "string" ? textNode(c) : c)); }
  prepend(c) { this.appendChild(c); this.children.unshift(this.children.pop()); }
  replaceChildren(...cs) { this._text = null; this.children = []; cs.forEach((c) => this.appendChild(c)); }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  dispatch(type, ev) { const e = { target: this, preventDefault() {}, stopPropagation() {}, ...ev };
    if (this["on" + type]) this["on" + type](e); (this.listeners[type] || []).forEach((f) => f(e)); }
  contains(n) { while (n) { if (n === this) return true; n = n.parent; } return false; }
  querySelectorAll(sel) {
    const out = [], want = sel.replace(/^.*\s/, "");
    const hit = (n) => (want === "details" ? n.tag === "details" : want.startsWith(".") ? n.className.split(" ").includes(want.slice(1)) : n.tag === want);
    const walk = (n) => n.children.forEach((c) => { if (c.nodeType === 1) { if (hit(c)) out.push(c); walk(c); } });
    walk(this); return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  getBoundingClientRect() { return { bottom: 60, top: 0, height: 60 }; }
  get offsetHeight() { return 60; }
  showModal() { this.open = true; }
  close() { this.open = false; (this.listeners.close || []).forEach((f) => f()); }
  focus() {}
  getContext() { return stand(); }
  get clientWidth() { return 800; }
  get clientHeight() { return 600; }
}
const textNode = (data) => ({ nodeType: 3, data, get textContent() { return this.data; } });

// the ids of the real markup, with their tags and the attributes the page starts from
const html = fs.readFileSync(live + "/index.html", "utf8"), ids = new Map();
for (const m of html.matchAll(/<(\w+)([^>]*?)\bid="([^"]+)"([^>]*)>/g)) {
  const n = new Node(m[1], m[3]), attrs = m[2] + m[4];
  n.hidden = /\shidden(\s|$|>|=)/.test(attrs + " ");
  n.disabled = /\sdisabled(\s|$|=)/.test(attrs + " ");
  n.checked = /\schecked(\s|$|=)/.test(attrs + " ");
  n.open = /\sopen(\s|$|=)/.test(attrs + " ");
  const type = attrs.match(/type="([^"]+)"/); if (type) n.type = type[1];
  if (m[1] === "select") {   // its options, as written
    const body = html.slice(m.index + m[0].length, html.indexOf("</select>", m.index));
    for (const o of body.matchAll(/<option value="([^"]*)"([^>]*)>([^<]*)<\/option>/g)) {
      const c = new Node("option"); c.value = o[1]; c.textContent = o[3]; c.selected = /selected/.test(o[2]); n.appendChild(c);
    }
  }
  ids.set(m[3], n);
}
const body = new Node("body");
for (const n of ids.values()) if (!n.parent) body.appendChild(n);
// what lies inside the drawer (for its querySelectorAll of controls and sections)
const drawerStart = html.indexOf('id="drawer"'), drawerEnd = html.indexOf("</aside>");
for (const m of html.matchAll(/\bid="([^"]+)"/g)) {
  if (m.index > drawerStart && m.index < drawerEnd && ids.get(m[1]) !== ids.get("drawer")) {
    const n = ids.get(m[1]); if (!n.parent || n.parent === body) { n.remove(); ids.get("drawer").appendChild(n); }
  }
}

function answer(method, url) {
  const path = url.split("?")[0];
  const r = routes[method + " " + path] || (method === "GET" ? routes[path] : undefined);
  return r || { status: 404, body: { error: "not here" } };
}
const box = { console, URLSearchParams, JSON, Math, Date, Promise, Object, String, Array, Set, Map, Number, Intl,
  Int16Array, Float32Array, Uint8Array, Error,
  URL: Object.assign(class extends URL {}, { createObjectURL: () => "blob:x" }),
  setTimeout: (f, ms) => { if (ms === 0 || ms === undefined) setImmediate(f); else timers.push(f); return 1; }, clearTimeout() {},
  setInterval: () => 0, requestAnimationFrame() {}, ResizeObserver: class { observe() {} disconnect() {} }, devicePixelRatio: 1, innerWidth: 1280, innerHeight: 800,
  Event: function (t) { this.type = t; }, dispatchEvent() {}, addEventListener() {},
  confirm: (message) => { confirms.push(String(message)); return opt.confirm !== false; },
  history: { replaceState() {} },
  location: { search: "", protocol: "http:", href: "http://x/" },
  localStorage: { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); }, removeItem: (k) => { delete store[k]; } },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: stand(), Blob: function () {}, matchMedia: () => ({ matches: false, addEventListener() {} }),
  AudioContext: function () { Object.assign(this, { currentTime: 0, sampleRate: 24000, state: "running", resume: async () => {}, createAnalyser: stand, createGain: stand,
    createMediaStreamSource: stand, createBuffer: stand, createBufferSource: stand, close() {}, destination: stand(), audioWorklet: { addModule: async () => {} } }); },
  AudioWorkletNode: function () { this.port = {}; this.connect = () => {}; },
  WebSocket: function (url) {
    wsUrls.push(String(url)); this.readyState = 1; this.send = (d) => wsSent.push(typeof d === "string" ? JSON.parse(d) : "audio"); this.close = () => {};
    Object.defineProperty(this, "onopen", { set: (f) => setImmediate(f) });
  },
  fetch: async (url, init) => {
    url = String(url); const method = (init && init.method) || "GET";
    if (url.startsWith("api/access/")) {
      const given = JSON.parse(init.body).key;
      return { status: given === "" ? (opt.keyed ? 401 : 200) : given === opt.keyed ? 200 : 401 };
    }
    const headers = (init && init.headers) || {};
    requests.push({ url, method, body: init && init.body ? JSON.parse(init.body) : null, key: headers["X-Access-Key"] || null });
    const r = answer(method, url);
    if (r.down) throw new Error("down");
    if (r.gate) await new Promise((release) => gates.push(release));   // answers late, when a {release: n} step says
    return { ok: r.status >= 200 && r.status < 300, status: r.status, json: async () => r.body };
  } };
const inBody = (id) => { let hit = null; const walk = (x) => { if (x.nodeType === 1 && x.id === id) hit = hit || x; x.children.forEach(walk); }; walk(body); return hit; };
box.document = { title: "", hidden: false, body, documentElement: new Node("html"), head: new Node("head"), activeElement: body,
  getElementById: (id) => ids.get(id) || inBody(id),
  createElement: (tag) => new Node(tag), createElementNS: (ns, tag) => new Node(tag), createTextNode: textNode,
  querySelector: (sel) => (sel === "header.top" || sel === ".top" ? ids.get("drawerBtn").parent || new Node("header") : null),
  querySelectorAll: () => [],
  addEventListener: (type, fn) => { (docListeners[type] = docListeners[type] || []).push(fn); } };
box.window = box;
vm.createContext(box);
for (const f of ["name.js", "access.js", "live.js", "drawer.js"]) vm.runInContext(fs.readFileSync(live + "/" + f, "utf8"), box);

const flush = async () => { for (let i = 0; i < 30; i++) await new Promise((r) => setImmediate(r)); };
function view(id) {
  const n = ids.get(id) || inBody(id); if (!n) return null;
  const kids = (x) => x.children.filter((c) => c.nodeType === 1);
  const tree = (x) => ({ tag: x.tag, cls: x.className, text: x.textContent, title: x.title || x.attrs.title || "", hidden: x.hidden, disabled: x.disabled,
    checked: x.checked, open: x.open, style: { ...x.style }, attrs: x.attrs, data: x.dataset, kids: kids(x).map(tree) });
  return { tag: n.tag, text: n.textContent, value: n.value, checked: n.checked, indeterminate: n.indeterminate, disabled: n.disabled,
    hidden: n.hidden, open: n.open, style: { ...n.style }, title: n.title || n.attrs.title || "", attrs: n.attrs,
    options: n.tag === "select" ? n.children.map((o) => ({ value: o.value, text: o.textContent, selected: !!o.selected, disabled: !!o.disabled })) : undefined,
    kids: kids(n).map(tree) };
}
(async () => {
  await flush();
  for (const st of opt.steps || []) {
    if (st.dismiss) ids.get("keyCancel").dispatch("click");   // "Not now" on the key dialog
    else if (st.open) ids.get("drawerBtn").dispatch("click");
    else if ("click" in st) {
      let n = ids.get(st.click);
      if (!n) { const walk = (x) => { if (x.dataset && x.dataset.voice === st.click) n = x; x.children.forEach((c) => c.nodeType === 1 && walk(c)); }; walk(body); }
      if (!n) throw new Error("no element " + st.click);
      n.dispatch("click");
    } else if (st.change) {
      const n = ids.get(st.change);
      if ("value" in st) n.value = st.value; if ("checked" in st) n.checked = st.checked;
      n.dispatch("input"); n.dispatch("change");
    } else if ("gtoggle" in st) {   // unfold the nth card, as a click on its summary does
      const card = box.document.getElementById("dGpus").querySelectorAll("details")[st.gtoggle];
      card.open = st.open !== false; card.dispatch("toggle");
    }
    else if (st.key) (docListeners.keydown || []).forEach((f) => f({ code: st.key, key: st.key, preventDefault() {} }));
    else if (st.msg) vm.runInContext("onMessage({data: " + JSON.stringify(JSON.stringify(st.msg)) + "})", box);
    else if (st.start) vm.runInContext("start()", box);
    else if (st.js) vm.runInContext(st.js, box);
    else if (st.route) Object.assign(routes, st.route);
    else if (st.timers) timers.splice(0).forEach((f) => f());   // a debounced save, as when the finger rests
    else if ("release" in st) gates[st.release]();
    else if (st.refresh) await box.novaDrawer.refresh();
    await flush();
  }
  const out = { requests, confirms, wsSent, wsUrls, saved: store, views: {} };
  for (const id of opt.show || []) out.views[id] = view(id);
  console.log(JSON.stringify(out));
  done = true;
})().catch((e) => { console.error(e.stack); process.exit(1); });
let done = false;
process.on("beforeExit", () => { if (!done) { console.error("the page is still waiting (a key dialog nobody answered?)"); process.exit(1); } });
