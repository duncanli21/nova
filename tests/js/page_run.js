const fs = require("fs"), vm = require("vm");
const [live, raw] = process.argv.slice(1), opt = JSON.parse(raw);
const els = new Map(), wsUrls = [];
let closed = 0;
const timers = [];
const stand = () => {
  const own = {};
  return new Proxy(function () {}, {
    get(t, k) {
      if (k in own) return own[k];
      if (k === Symbol.toPrimitive) return () => "";
      if (k === "then") return undefined;
      if (k === "contains") return () => false;
      return (own[k] = stand());
    },
    set(t, k, v) { own[k] = v; return true; },
    apply() { return stand(); },
    construct() { return stand(); },
  });
};
const PageURL = Object.assign(class extends URL {}, { createObjectURL: () => "blob:stand-in" });   // for start()'s audio worklet
const box = { console, URLSearchParams, URL: PageURL, JSON, Math, Date, Promise, Object, String, Array, Set, Map,
  Int16Array, Float32Array, Uint8Array, setTimeout: (f) => { timers.push(f); return timers.length; }, clearTimeout() {}, setInterval: () => 0,
  requestAnimationFrame() {}, ResizeObserver: class { observe() {} disconnect() {} }, addEventListener() {}, devicePixelRatio: 1, innerWidth: 800, innerHeight: 600,
  // opt.access: {open, stored, accepts}: what the key check says and what this device has saved
  fetch: async (url, init) => {
    const a = opt.access;
    let status = 200;
    if (a && String(url).startsWith("api/access/")) {
      const given = JSON.parse(init.body).key;
      status = given === "" ? (a.open ? 200 : 401) : (given === a.accepts ? 200 : 401);
    }
    return { ok: status === 200, status, json: async () => opt.state };
  },
  location: { search: "", protocol: "http:", href: "http://x/" },
  localStorage: { getItem: () => (opt.access && opt.access.stored) || null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  Option: function (l, v) { this.value = v; },
  matchMedia: () => ({ matches: false, addEventListener() {} }), navigator: stand(), Blob: function () {},
  AudioContext: function () {
    const node = () => stand();
    Object.assign(this, { currentTime: 0, resume: async () => {}, createAnalyser: node, createGain: node, createMediaStreamSource: node, close() {}, audioWorklet: { addModule: async () => {} } });
  },
  // opt.live: the socket opens at once, like a server that answers, and the mic worklet exists
  WebSocket: function (url) {
    wsUrls.push(String(url));
    this.readyState = opt.live ? 1 : 0; this.send = () => {}; this.close = () => { closed += 1; };
    Object.defineProperty(this, "onopen", { set: (f) => { if (opt.live) setImmediate(f); } });
  },
  AudioWorkletNode: function () { this.port = {}; this.connect = () => {}; } };
box.document = { title: "", getElementById: (id) => { if (!els.has(id)) els.set(id, stand()); return els.get(id); },
  querySelector: () => stand(), querySelectorAll: () => [], createElement: () => stand(),
  addEventListener() {}, documentElement: stand(), body: stand(), head: stand(), hidden: false };
box.window = box;
vm.createContext(box);
for (const f of ["styles.js", "name.js", "access.js", "live.js", "drawer.js"]) {
  vm.runInContext(fs.readFileSync(live + "/" + f, "utf8"), box);
}
// A spy in place of the page's ring: no audio context here, so the real one would return at once.
let rings = 0;
vm.runInContext("ring = function () { rang(); }", Object.assign(box, { rang: () => { rings += 1; } }));
(async () => {
  for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r));   // the drawer's start-up refresh
  for (const m of opt.messages) vm.runInContext("onMessage({data: " + JSON.stringify(JSON.stringify(m)) + "})", box);
  if (opt.start) {   // the user taps start: the voice websocket is opened (and never answers here)
    vm.runInContext("start()", box);
    for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r));
  }
  // opt.steps: {start} | {forget} | {msg} | {js: code run in the page} | {tick: run the pending timers}
  for (const st of opt.steps || []) {
    if (st.start) vm.runInContext("start()", box);
    else if (st.forget) box.NOVA_KEY.forget();
    else if (st.msg) vm.runInContext("onMessage({data: " + JSON.stringify(JSON.stringify(st.msg)) + "})", box);
    else if (st.js) vm.runInContext(st.js, box);
    else if (st.tick) for (const f of timers.splice(0)) f();
    for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r));
  }
  if (opt.change) {   // the user enters or forgets a key while the session runs
    for (const m of opt.change.before || []) vm.runInContext("onMessage({data: " + JSON.stringify(JSON.stringify(m)) + "})", box);
    box.NOVA_KEY.forget();
    for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r));
    for (const m of opt.change.after || []) vm.runInContext("onMessage({data: " + JSON.stringify(JSON.stringify(m)) + "})", box);
    for (let i = 0; i < 20; i++) await new Promise((r) => setImmediate(r));
  }
  console.log(JSON.stringify({ wsUrls, closed, queuedAudioStopped: Number(vm.runInContext("typeof stopped === 'number' ? stopped : 0", box)), name: box.NOVA_NAME.get(), pill: String(box.document.getElementById("wake").textContent),
    hint: String(box.document.getElementById("dWakeName").textContent),
    bot: String(box.document.getElementById("bot").textContent),
    botMarkup: String(box.document.getElementById("bot").innerHTML), rings }));
})();
